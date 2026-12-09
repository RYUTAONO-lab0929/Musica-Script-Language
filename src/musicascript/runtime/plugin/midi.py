"""Hz-based IR notes -> MIDI messages, used only as the internal transport to instruments.

The IR stores frequencies. Each note is mapped to the nearest 12-EDO key (A4 = 440 Hz).

Channel policy (works with single-channel and omni/mono-timbral instruments first):
- Notes within ±`TOLERANCE_CENTS` of 12-EDO go to channel 1 (index 0), never bent.
- Microtonal notes that overlap other notes get their own channel (indices 1..15, skipping
  index 9, the General MIDI drum channel), each with its own pitch bend. This needs an
  instrument that listens on several channels (multi-timbral or MPE-capable); the report
  counts such notes as `overlapping_bent_notes`.
- A microtonal note that overlaps no other note:
  - in a single-channel plan (no overlapping microtonal notes at all) it goes to channel 1
    with a pitch bend, which is reset before the next note there. Nothing sounds on any
    other channel, so the bend cannot detune another note;
  - in a multi-channel plan it goes to a member channel like an overlapping one (#193).
    Channel 1 is then never bent: in MPE (lower zone) it is the zone master channel, whose
    pitch bend applies to every note in the zone, so a bend left there would detune the
    member-channel notes that sound later. Multi-timbral instruments are unaffected: they
    play the note on its own channel at the same pitch.
- Before the first bend on a channel, RPN 0 (pitch-bend sensitivity) is sent with
  `BEND_RANGE_SEMITONES`. Instruments that ignore RPN 0 keep their own range; the report
  says which range was assumed. No MPE configuration message (RPN 6) is sent.
- Velocity 0 notes are skipped (they would be note-offs in MIDI).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from musicascript.tuning import log2_ratio

from .base import MidiMessage, PluginParamError

TOLERANCE_CENTS = 1.0
BEND_RANGE_SEMITONES = 2
BASE_CHANNEL = 0
EXTRA_CHANNELS = tuple(c for c in range(1, 16) if c != 9)


@dataclass(frozen=True)
class NoteSpec:
    start: float
    dur: float
    freq: float
    velocity: float


@dataclass
class MidiPlan:
    messages: list[MidiMessage]
    microtonal_notes: int = 0
    overlapping_bent_notes: int = 0
    stolen_voices: int = 0
    retriggered_notes: int = 0
    skipped_silent_notes: int = 0
    channels_used: list[int] = field(default_factory=list)  # 1-based, as musicians count


def freq_to_key(freq: float) -> tuple[int, float]:
    """Nearest MIDI key and the remaining deviation in cents."""
    exact = 69.0 + 12.0 * log2_ratio(freq, 440.0)  # denormal-safe (#159)
    key = int(round(exact))
    return key, (exact - key) * 100.0


def _bend_value(cents: float) -> int:
    v = 8192 + int(round(cents / (BEND_RANGE_SEMITONES * 100.0) * 8192))
    return max(0, min(16383, v))


def _rpn_bend_range(ch: int) -> list[bytes]:
    cc = 0xB0 | ch
    return [
        bytes([cc, 101, 0]),
        bytes([cc, 100, 0]),
        bytes([cc, 6, BEND_RANGE_SEMITONES]),
        bytes([cc, 38, 0]),
        bytes([cc, 101, 127]),  # RPN null: later data entry cannot change the range
        bytes([cc, 100, 127]),
    ]


@dataclass
class _Note:
    on: int
    off: int
    key: int
    cents: float
    vel: int
    overlaps: bool = False


def _notes(notes: list[NoteSpec], sr: int, n: int) -> tuple[list[_Note], int]:
    out, silent = [], 0
    for nt in notes:
        on = int(nt.start * sr)
        if on >= n:
            continue
        vel = int(round(nt.velocity * 127))
        if vel <= 0:
            silent += 1
            continue
        key, cents = freq_to_key(nt.freq)
        if not 0 <= key <= 127:
            raise PluginParamError(
                f"note {nt.freq:g} Hz is outside the MIDI key range a plugin instrument can play"
            )
        off = min(n, max(on + 1, int((nt.start + nt.dur) * sr)))
        out.append(_Note(on, off, key, cents, min(127, vel)))
    out.sort(key=lambda x: (x.on, x.key))
    # overlap: an earlier note still sounds at `on`, or the next note starts before `off`
    max_off = -1
    for i, x in enumerate(out):
        nxt = out[i + 1].on if i + 1 < len(out) else None
        x.overlaps = max_off > x.on or (nxt is not None and nxt < x.off)
        max_off = max(max_off, x.off)
    return out, silent


def plan_midi(notes: list[NoteSpec], sr: int, n: int) -> MidiPlan:
    ns, silent = _notes(notes, sr, n)
    plan = MidiPlan([], skipped_silent_notes=silent)
    # any overlapping microtonal note needs member channels; then channel 1 is never bent
    multichannel = any(abs(x.cents) > TOLERANCE_CENTS and x.overlaps for x in ns)
    events: list[tuple[int, int, bytes]] = []  # (frame, order, data): offs, setup, ons
    bend = dict.fromkeys((BASE_CHANNEL, *EXTRA_CHANNELS), 8192)
    rpn_sent: set[int] = set()
    pending: dict[tuple[int, int], tuple[int, int, bytes]] = {}  # (ch, key) -> off event
    free_at = dict.fromkeys(EXTRA_CHANNELS, -1)
    used: set[int] = set()

    def emit_off(ch: int, key: int, frame: int) -> None:
        ev = (frame, 0, bytes([0x80 | ch, key, 0]))
        pending[(ch, key)] = ev
        events.append(ev)

    for x in ns:
        micro = abs(x.cents) > TOLERANCE_CENTS
        plan.microtonal_notes += micro
        if micro and (x.overlaps or multichannel):
            plan.overlapping_bent_notes += x.overlaps
            free = [c for c in EXTRA_CHANNELS if free_at[c] <= x.on]
            ch = min(free or EXTRA_CHANNELS, key=lambda c: (free_at[c], c))
            for k in [k for k in pending if k[0] == ch]:
                if pending[k][0] > x.on:  # still sounding: steal it (end it now)
                    events.remove(pending.pop(k))
                    events.append((x.on, 0, bytes([0x80 | ch, k[1], 0])))
                    plan.stolen_voices += 1
                else:  # already ended: its note-off stays where it is
                    pending.pop(k)
            free_at[ch] = x.off
        else:
            ch = BASE_CHANNEL
        want = _bend_value(x.cents) if micro else 8192
        if want != bend[ch]:
            if ch not in rpn_sent:
                events.extend((x.on, 1, m) for m in _rpn_bend_range(ch))
                rpn_sent.add(ch)
            events.append((x.on, 2, bytes([0xE0 | ch, want & 0x7F, want >> 7])))
            bend[ch] = want
        if (ch, x.key) in pending and pending[(ch, x.key)][0] > x.on:
            # same key still sounding on this channel: end it now, not at its old off time
            events.remove(pending.pop((ch, x.key)))
            events.append((x.on, 0, bytes([0x80 | ch, x.key, 0])))
            plan.retriggered_notes += 1
        events.append((x.on, 3, bytes([0x90 | ch, x.key, x.vel])))
        emit_off(ch, x.key, x.off)
        used.add(ch)
    events.sort(key=lambda e: (e[0], e[1]))
    plan.messages = [MidiMessage(f, d) for f, _, d in events if f < n]
    plan.channels_used = sorted(c + 1 for c in used)
    return plan

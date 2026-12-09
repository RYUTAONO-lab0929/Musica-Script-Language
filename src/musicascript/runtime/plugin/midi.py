"""Hz-based IR notes -> MIDI messages, used only as the internal transport to instruments.

The IR stores frequencies. Each note is mapped to the nearest 12-EDO key (A4 = 440 Hz).

Channel policy (works with single-channel and omni/mono-timbral instruments first):
- Single-channel plan (no microtonal note overlaps another note): every note goes to
  channel 1 (index 0). Notes within ±`TOLERANCE_CENTS` of 12-EDO are never bent; a lone
  microtonal note is bent there and the bend is reset before the next note. Nothing sounds
  on any other channel, so the bend cannot detune another note.
- Multi-channel plan (some microtonal note overlaps another note): every note goes to a
  member channel (indices 1..15, skipping index 9, the General MIDI drum channel), 12-EDO
  notes at bend 8192 included, so channel 1 carries no notes and no bend (#193, #205). In
  MPE (lower zone) channel 1 is the zone master channel, whose pitch bend and notes apply to
  the whole zone. This needs an instrument that listens on several channels (multi-timbral
  or MPE-capable); the report counts overlapping microtonal notes as
  `overlapping_bent_notes`. Multi-timbral instruments play every note at the same pitch.
- Member channel choice: a free channel (least recently used first) or a sounding channel
  that is already bent to the same value (it then plays more than one note). Microtonal
  notes take a free channel first. A 12-EDO note (bend 8192) takes a free channel while
  more are free than the reserve, and shares a sounding 8192 channel only under pressure
  (#212). The reserve is the number of distinct bends among microtonal notes that are
  still to be placed and start before this note ends: the notes that could need a free
  channel while this one holds it. A 12-EDO note that shares picks the sounding channel
  that ends last. The reserve is a heuristic, so the plan is also made the pre-#212 way
  (12-EDO notes share first) and that plan is used instead whenever the spread one would
  steal, drop or share more notes. A shared channel plays several notes, which MPE synths
  that play member channels monophonically cut short (`shared_notes`). Else a voice is
  stolen (`stolen_voices`): its notes end when the new one starts. Only voices that started
  on an earlier frame are stolen: a note-off on the frame of its own note-on would sort
  before the note-on and leave the note hanging (#205). If every busy channel started on
  this frame with another bend, the new note is dropped (`dropped_notes`).
- A note that repeats a note already starting on the same frame and channel with the same
  key and bend is merged into it (one note-on, the later note-off) and counted in
  `dropped_notes`: two note-ons of one key before its note-off would leave one hanging.
- A note whose key is still sounding on its channel ends that note first
  (`retriggered_notes`). Every note-on has a note-off before frame `n`, except for notes
  that still sound at the end of the render (their note-off would fall on frame `n`).
- Before the first bend on a channel, RPN 0 (pitch-bend sensitivity) is sent with
  `BEND_RANGE_SEMITONES`. Instruments that ignore RPN 0 keep their own range; the report
  says which range was assumed. No MPE configuration message (RPN 6) is sent.
- Velocity 0 notes are skipped (they would be note-offs in MIDI).
"""

from __future__ import annotations

from bisect import bisect_right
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
    dropped_notes: int = 0  # not sent: no voice left, or merged into an identical note
    retriggered_notes: int = 0
    # multi-channel plans: notes sent on a member channel where another note still sounds
    # (same bend); MPE synths that play member channels monophonically cut them (#212)
    shared_notes: int = 0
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


@dataclass
class _Voice:
    """A note sounding on a channel; `ev` indexes its note-off in the event list."""

    on: int
    off: int
    key: int
    ev: int


def plan_midi(notes: list[NoteSpec], sr: int, n: int) -> MidiPlan:
    ns, silent = _notes(notes, sr, n)
    # any overlapping microtonal note needs member channels; then channel 1 carries no notes
    multichannel = any(abs(x.cents) > TOLERANCE_CENTS and x.overlaps for x in ns)
    packed = _plan(ns, silent, n, multichannel, spread=False)
    if not multichannel:
        return packed
    # #212: spreading 12-EDO notes over free channels avoids most sharing, but a heuristic
    # reserve cannot foresee every later demand. The spread plan is used only when it
    # steals, drops and shares no more than the packed plan (12-EDO notes share first, the
    # policy before #212), so no plan cuts or loses more notes than before.
    spread = _plan(ns, silent, n, multichannel, spread=True)
    worse = (
        spread.stolen_voices > packed.stolen_voices
        or spread.dropped_notes > packed.dropped_notes
        or spread.shared_notes > packed.shared_notes
    )
    return packed if worse else spread


def _shared_notes(messages: list[MidiMessage]) -> int:
    """Note-ons sent while another note sounds on the same channel (after the frame's
    note-offs, which sort first)."""
    sounding: dict[int, set[int]] = {}
    count = 0
    for m in messages:
        status, ch = m.data[0] & 0xF0, m.data[0] & 0x0F
        if status == 0x90:
            count += bool(sounding.get(ch))
            sounding.setdefault(ch, set()).add(m.data[1])
        elif status == 0x80:
            sounding.get(ch, set()).discard(m.data[1])
    return count


def _plan(ns: list[_Note], silent: int, n: int, multichannel: bool, spread: bool) -> MidiPlan:
    """Place `ns` on channels. `spread`: 12-EDO notes on member channels avoid sharing while
    channels are free (#212); else they share first (packed)."""
    plan = MidiPlan([], skipped_silent_notes=silent)
    events: list[tuple[int, int, bytes] | None] = []  # (frame, order, data); None: removed
    bend = dict.fromkeys((BASE_CHANNEL, *EXTRA_CHANNELS), 8192)
    rpn_sent: set[int] = set()
    voices: dict[int, list[_Voice]] = {c: [] for c in (BASE_CHANNEL, *EXTRA_CHANNELS)}
    last_off = dict.fromkeys(EXTRA_CHANNELS, -1)  # latest note-off frame given to a channel
    used: set[int] = set()

    def note_off(ch: int, key: int, frame: int) -> int:
        events.append((frame, 0, bytes([0x80 | ch, key, 0])))
        return len(events) - 1

    def end(ch: int, v: _Voice, frame: int) -> None:
        """Move a sounding voice's note-off earlier, to `frame`."""
        events[v.ev] = None
        v.off, v.ev = frame, note_off(ch, v.key, frame)

    def merge(ch: int, v: _Voice, x: _Note) -> None:
        """`x` repeats `v` (same channel, key, bend and start frame): one note, longest end."""
        plan.dropped_notes += 1
        if x.off > v.off:
            events[v.ev] = None
            v.off, v.ev = x.off, note_off(ch, v.key, x.off)
            if ch != BASE_CHANNEL:
                last_off[ch] = max(last_off[ch], x.off)

    def same_start(ch: int, x: _Note) -> _Voice | None:
        return next((v for v in voices[ch] if v.key == x.key and v.on == x.on), None)

    # positions (in `ns`) and bends of the microtonal notes, for the 12-EDO reserve (#212)
    micro_at = [i for i, x in enumerate(ns) if abs(x.cents) > TOLERANCE_CENTS]
    micro_bend = {i: _bend_value(ns[i].cents) for i in micro_at}

    def reserve(i: int, x: _Note, limit: int) -> int:
        """Distinct bends of microtonal notes after position `i` that start before `x` ends.

        These are the only notes that could need a free channel while `x` holds one (notes
        that start after `x.off` find its channel free again). Counting stops at `limit`,
        the number of free channels: more cannot change the decision."""
        seen: set[int] = set()
        for j in micro_at[bisect_right(micro_at, i) :]:
            if ns[j].on >= x.off or len(seen) >= limit:
                break
            seen.add(micro_bend[j])
        return len(seen)

    def member_channel(i: int, x: _Note, want: int) -> int | None:
        """A member channel for `x`, ending (stealing) voices if needed; None: no voice."""
        # a channel already bent to the same value can be shared: no note is cut short
        share = [c for c in EXTRA_CHANNELS if bend[c] == want and not same_start(c, x)]
        share = [c for c in share if voices[c]]
        free = [c for c in EXTRA_CHANNELS if last_off[c] <= x.on]
        # Microtonal notes take a free channel first. A 12-EDO note needs no bend of its
        # own, so it could always share; packed, it shares first and leaves free channels
        # to microtonal notes. But sharing makes MPE synths that play member channels
        # monophonically cut the shared note (#212). Spread, it takes a free channel while
        # more are free than the upcoming microtonal notes could need (`reserve`), and
        # shares only under that pressure. The reserve counts each bend once, because
        # microtonal notes with one bend can share a channel with each other.
        order = [share, free] if want == 8192 else [free, share]
        if spread and want == 8192:
            if share and len(free) <= reserve(i, x, len(free)):
                # share the channel that sounds longest: the shared note then keeps a
                # channel busy past the reserve's window as rarely as possible
                return min(
                    share,
                    key=lambda c: (any(v.key == x.key for v in voices[c]), -last_off[c], c),
                )
            order = [free, share]
        for cands in order:
            if cands:
                return min(
                    cands,
                    key=lambda c: (any(v.key == x.key for v in voices[c]), last_off[c], c),
                )
        for c in EXTRA_CHANNELS:
            dup = same_start(c, x) if bend[c] == want else None
            if dup is not None:
                merge(c, dup, x)
                return None
        # steal only voices that started earlier: a note-off on the frame of its own
        # note-on would sort before it and leave the note hanging (#205)
        older = [c for c in EXTRA_CHANNELS if all(v.on < x.on for v in voices[c])]
        if not older:
            plan.dropped_notes += 1
            return None
        ch = min(older, key=lambda c: (last_off[c], c))
        for v in voices[ch]:
            end(ch, v, x.on)
            plan.stolen_voices += 1
        voices[ch] = []
        return ch

    for i, x in enumerate(ns):
        micro = abs(x.cents) > TOLERANCE_CENTS
        plan.microtonal_notes += micro
        want = _bend_value(x.cents) if micro else 8192
        for c, vs in voices.items():
            voices[c] = [v for v in vs if v.off > x.on]
        if multichannel:
            plan.overlapping_bent_notes += micro and x.overlaps
            found = member_channel(i, x, want)
            if found is None:
                continue
            ch = found
            last_off[ch] = max(last_off[ch], x.off)
        else:
            ch = BASE_CHANNEL
            dup = same_start(ch, x)
            if dup is not None:  # only 12-EDO notes overlap here, so the bend is the same
                merge(ch, dup, x)
                continue
        if want != bend[ch]:
            if ch not in rpn_sent:
                events.extend((x.on, 1, m) for m in _rpn_bend_range(ch))
                rpn_sent.add(ch)
            events.append((x.on, 2, bytes([0xE0 | ch, want & 0x7F, want >> 7])))
            bend[ch] = want
        for v in [v for v in voices[ch] if v.key == x.key]:
            # same key still sounding on this channel: end it now, not at its old off time
            end(ch, v, x.on)
            voices[ch].remove(v)
            plan.retriggered_notes += 1
        events.append((x.on, 3, bytes([0x90 | ch, x.key, x.vel])))
        voices[ch].append(_Voice(x.on, x.off, x.key, note_off(ch, x.key, x.off)))
        used.add(ch)
    kept = sorted((e for e in events if e is not None), key=lambda e: (e[0], e[1]))
    plan.messages = [MidiMessage(f, d) for f, _, d in kept if f < n]
    if multichannel:
        plan.shared_notes = _shared_notes(plan.messages)
    plan.channels_used = sorted(c + 1 for c in used)
    return plan

"""Standard MIDI File (SMF format 1) export of IR note events.

MIDI is one export among others: only `note` events are written. `synth` / `audio` events and
control curves have no faithful MIDI equivalent here and are listed in the report as skipped.

Timing: event seconds -> beats through the IR tempo map (`timing.TempoReader`), one beat = one
quarter note, 480 ticks per quarter. Constant tempo segments become one Set Tempo event; a
linear tempo ramp becomes a Set Tempo event every 1/8 beat whose value makes each step last
exactly as long as the true ramp does between its boundaries. The report gives the measured
worst-case difference between the SMF onset times and the IR onset times.

Microtonal pitch (documented strategy, "per-note channel rotation"):
- Each note gets the nearest MIDI key (A4 = 69 = 440 Hz) and a 14-bit pitch bend for the
  remaining deviation. Bend range is set to +/-2 semitones with RPN 0 on every used channel,
  so one bend step is 200/8192 = 0.0244 cents; the residual is reported.
- Pitch bend is per channel, so notes with different bends must not sound on one channel at
  the same time. Each IR track gets a pool of channels (channel 10, index 9, is avoided
  because General MIDI reserves it for percussion). A note goes to a channel of its track's
  pool that is already sounding the same bend, else to a silent channel (with a bend message
  just before the note-on). Pools are sized from the measured need and share the 15 channels.
- If a pool is exhausted, the note is put on the channel whose bend is closest and the pitch
  error is reported as a warning. Off-grid pitches are never rounded without a warning.
- A bend message on a silent channel can still change the release tail of the note that just
  ended there on synthesizers with long releases.

No program change is written: IR instruments are synthesis devices, not General MIDI patches.

Text meta events (sequence / track names: the IR title and track ids) are UTF-8. A lone
surrogate, which only IR JSON can carry and UTF-8 cannot encode, becomes U+FFFD (as in the XML
formats, #123) and is counted in a warning (#129); any other text is written unchanged.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field
from typing import Any

from musicascript.echo import shorten
from musicascript.ir.models import MusicIR, NoteEvent

from .pitch import GRID_TOLERANCE_CENTS, freq_of_midi, nearest_key
from .result import FormatResult
from .timing import TempoReader

PPQ = 480
BEND_RANGE_SEMITONES = 2
RAMP_STEP_BEATS = 1 / 8
MAX_ONSET_ERROR_S = 1e-3  # above this the onset difference is reported as a warning
PERCUSSION_CHANNEL = 9
CHANNELS = [c for c in range(16) if c != PERCUSSION_CHANNEL]
STRATEGY = (
    "nearest key (A4=69=440 Hz) + per-note 14-bit pitch bend (range +/-2 semitones, RPN 0); "
    "notes with different bends sounding together are rotated over a per-track channel pool "
    "(channel 10 avoided)"
)


@dataclass
class _Note:
    track: int
    start: int  # ticks
    end: int
    key: int
    bend: int  # -8192..8191
    velocity: int
    start_s: float
    channel: int = -1
    error_cents: float = 0.0  # sounding minus IR pitch (bend quantisation, channel conflicts)


@dataclass
class _Chan:
    bend: int = 0
    sounding: list[tuple[int, int]] = field(default_factory=list)  # (end tick, key)
    last_used: int = -1


def _vlq(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


def _bend_of(cents: float) -> int:
    if abs(cents) <= GRID_TOLERANCE_CENTS:
        return 0
    return max(-8192, min(8191, round(cents / 100.0 / BEND_RANGE_SEMITONES * 8192)))


def _bend_cents(bend: int) -> float:
    return bend * BEND_RANGE_SEMITONES * 100.0 / 8192


def _allocate(
    notes: list[_Note], pools: dict[int, list[int]], pack: bool = False
) -> list[tuple[int, int, int]]:
    """Assign `note.channel` in time order. Returns bend messages (tick, channel, bend).

    A silent channel is taken least-recently-used first (keeps a bend change away from a
    release tail), or lowest-numbered first with `pack` (to measure how many are needed).
    Pools may overlap (only when there are more tracks than channels).
    """
    chans: dict[int, _Chan] = {}
    bends: list[tuple[int, int, int]] = []
    for n in sorted(notes, key=lambda n: (n.start, n.track, n.key)):
        pool = pools[n.track]
        for c in pool:
            st = chans.setdefault(c, _Chan())
            st.sounding = [(e, k) for e, k in st.sounding if e > n.start]

        def keys(c: int) -> set[int]:
            return {k for _, k in chans[c].sounding}

        same = [c for c in pool if chans[c].sounding and chans[c].bend == n.bend]
        same = [c for c in same if n.key not in keys(c)]
        free = [c for c in pool if not chans[c].sounding]
        if same:
            ch = same[0]
        elif free:
            match = [c for c in free if chans[c].bend == n.bend]
            if match:
                ch = match[0]
            else:
                ch = min(free, key=lambda c: c if pack else chans[c].last_used)
        else:  # conflict: keep the sounding notes in tune, report this note's error
            cands = [c for c in pool if n.key not in keys(c)] or pool
            ch = min(cands, key=lambda c: abs(chans[c].bend - n.bend))
        st = chans[ch]
        if not st.sounding and st.bend != n.bend:
            st.bend = n.bend
            bends.append((n.start, ch, n.bend))
        n.error_cents += _bend_cents(st.bend) - _bend_cents(n.bend)
        n.channel = ch
        st.sounding.append((n.end, n.key))
        st.last_used = n.start
    return bends


def _pools(notes: list[_Note], track_ids: list[int]) -> tuple[dict[int, list[int]], list[str]]:
    """Size each track's channel pool from its measured need, within the 15 channels."""
    need: dict[int, int] = {}
    for t in track_ids:
        own = [_Note(**{**n.__dict__}) for n in notes if n.track == t]
        _allocate(own, {t: list(range(256))}, pack=True)
        need[t] = max(1, len({n.channel for n in own}))
    warnings: list[str] = []
    if len(track_ids) > len(CHANNELS):
        warnings.append(
            f"{len(track_ids)} note tracks but only {len(CHANNELS)} MIDI channels: "
            "some tracks share a channel"
        )
        return {t: [CHANNELS[i % len(CHANNELS)]] for i, t in enumerate(track_ids)}, warnings
    give = dict.fromkeys(track_ids, 1)
    spare = len(CHANNELS) - len(track_ids)
    for t in track_ids:
        extra = min(spare, need[t] - 1)
        give[t] += extra
        spare -= extra
    short = [t for t in track_ids if give[t] < need[t]]
    if short:
        warnings.append(
            "not enough MIDI channels for every simultaneous pitch-bend value "
            f"(tracks {short}); conflicting notes are reported below"
        )
    pools: dict[int, list[int]] = {}
    nxt = 0
    for t in track_ids:
        pools[t] = CHANNELS[nxt : nxt + give[t]]
        nxt += give[t]
    return pools, warnings


def _tempo_events(tempo: TempoReader) -> list[tuple[int, int]]:
    """(tick, microseconds per quarter) Set Tempo events, one tick per value."""
    ev: dict[int, int] = {}

    def put(beat: float, bpm: float) -> None:
        ev[round(beat * PPQ)] = max(1, min(0xFFFFFF, round(60_000_000 / bpm)))

    for p in tempo.pieces:
        if p.ramp <= 0:
            put(p.start_beat, p.bpm0)
            continue
        end = min(p.ramp, p.span)  # a ramp cut by the next segment stops there
        n = math.ceil(end / RAMP_STEP_BEATS - 1e-9)
        for i in range(n):
            b0 = i * RAMP_STEP_BEATS
            b1 = min((i + 1) * RAMP_STEP_BEATS, end)
            dt = p.seconds_into(b1) - p.seconds_into(b0)
            put(p.start_beat + b0, (b1 - b0) * 60.0 / dt)
        if p.ramp < p.span:
            put(p.start_beat + p.ramp, p.bpm1)
    out = sorted(ev.items())
    if not out or out[0][0] != 0:
        # before the first segment its first bpm holds (MUSIC_IR_SPEC, "Tempo map")
        first = tempo.pieces[0].bpm0
        out.insert(0, (0, max(1, min(0xFFFFFF, round(60_000_000 / first)))))
    return out


def tick_seconds(tick: int, tempos: list[tuple[int, int]], ppq: int = PPQ) -> float:
    """Seconds at `tick` under Set Tempo events `(tick, us_per_quarter)` (sorted)."""
    t = 0.0
    prev_tick, uspq = 0, 500_000
    for et, us in tempos:
        if et >= tick:
            break
        t += (et - prev_tick) * uspq / 1e6 / ppq
        prev_tick, uspq = et, us
    return t + (tick - prev_tick) * uspq / 1e6 / ppq


def _meta(kind: int, data: bytes) -> bytes:
    return bytes([0xFF, kind]) + _vlq(len(data)) + data


_SURROGATES = re.compile("[\ud800-\udfff]")


class _MetaText:
    """UTF-8 bytes for text meta events; lone surrogates become U+FFFD and are counted."""

    def __init__(self) -> None:
        self.replaced = 0
        self.first: str | None = None

    def encode(self, text: str) -> bytes:
        clean, n = _SURROGATES.subn("\ufffd", text)
        if n:
            self.replaced += n
            if self.first is None:
                self.first = text
        return clean.encode()

    def warning(self) -> str | None:
        if self.first is None:
            return None
        return (
            f"{self.replaced} lone surrogate(s) in MIDI text meta events (title, track names) "
            f'replaced with U+FFFD (first in "{shorten(self.first)}")'
        )


def _chunk(events: list[tuple[int, int, bytes]]) -> bytes:
    events.sort(key=lambda e: (e[0], e[1]))
    body = bytearray()
    last = 0
    for tick, _, msg in events:
        body += _vlq(tick - last) + msg
        last = tick
    body += _vlq(0) + _meta(0x2F, b"")
    return b"MTrk" + struct.pack(">I", len(body)) + bytes(body)


def export_midi(ir: MusicIR) -> tuple[bytes | None, FormatResult]:
    """Build the SMF bytes. Returns (None, skipped result) for pieces without note events."""
    res = FormatResult("midi", "written")
    tempo = TempoReader(ir.tempo)
    res.warnings += tempo.warnings
    note_tracks = [(i, t) for i, t in enumerate(ir.tracks) if _notes(t.events)]
    if not note_tracks:
        res.status = "skipped"
        res.reason = "the piece has no note events, so a MIDI file would be empty"
        return None, res

    notes: list[_Note] = []
    out_of_range = 0
    zero_vel = 0
    for i, t in note_tracks:
        for e in _notes(t.events):
            key, cents = nearest_key(e.freq)
            if not 0 <= key <= 127:
                out_of_range += 1
                continue
            b = _bend_of(cents)
            start = round(tempo.beats(e.start) * PPQ)
            end = max(start + 1, round(tempo.beats(e.start + e.dur) * PPQ))
            if e.velocity == 0:
                zero_vel += 1
            vel = max(1, min(127, round(e.velocity * 127)))
            n = _Note(i, start, end, key, b, vel, e.start)
            n.error_cents = _bend_cents(b) - cents  # sounding minus IR pitch
            notes.append(n)
    if out_of_range:
        res.warnings.append(f"{out_of_range} note(s) outside MIDI keys 0..127 were not written")
    if zero_vel:
        res.warnings.append(
            f"{zero_vel} note(s) with velocity 0 written with MIDI velocity 1 "
            "(velocity 0 means note-off in MIDI)"
        )
    if not notes:
        res.status = "skipped"
        res.reason = "no note event is inside the MIDI key range"
        return None, res

    pools, pw = _pools(notes, [i for i, _ in note_tracks])
    res.warnings += pw
    bends = _allocate(notes, pools)
    shortened, dropped = _resolve_same_key_overlaps(notes)
    if shortened:
        res.warnings.append(
            f"{shortened} overlapping note(s) of the same key on one channel were shortened "
            "to end where the next one starts"
        )
    if dropped:
        res.warnings.append(
            f"{dropped} duplicate note(s) (same key, channel and onset as another) were dropped"
        )
    off_grid = [n for n in notes if n.bend != 0]
    bad = [n for n in notes if abs(n.error_cents) > 1.0]
    if bad:
        worst = max(abs(n.error_cents) for n in bad)
        res.warnings.append(
            f"{len(bad)} note(s) sound more than 1 cent off their IR pitch in MIDI "
            f"(channel pitch-bend conflicts; worst {worst:.1f} cents)"
        )

    tempos = _tempo_events(tempo)
    text = _MetaText()
    conductor: list[tuple[int, int, bytes]] = [(0, 0, _meta(0x03, text.encode(ir.title)))]
    if ir.meter is not None:
        num, den = ir.meter
        if den > 0 and den & (den - 1) == 0 and 1 <= num <= 255:
            conductor.append((0, 0, _meta(0x58, bytes([num, den.bit_length() - 1, 24, 8]))))
        else:
            res.warnings.append(f"meter {num}/{den} cannot be a MIDI time signature; omitted")
    conductor += [(tk, 0, _meta(0x51, us.to_bytes(3, "big"))) for tk, us in tempos]
    chunks = [_chunk(conductor)]

    setup_done: set[int] = set()
    for i, t in note_tracks:
        evs: list[tuple[int, int, bytes]] = [(0, 0, _meta(0x03, text.encode(t.id)))]
        mine = [n for n in notes if n.track == i]
        for ch in sorted({n.channel for n in mine} - setup_done):
            setup_done.add(ch)
            for cc, v in ((101, 0), (100, 0), (6, BEND_RANGE_SEMITONES), (38, 0)):
                evs.append((0, 1, bytes([0xB0 | ch, cc, v])))
            evs += [(0, 1, bytes([0xB0 | ch, 101, 127])), (0, 1, bytes([0xB0 | ch, 100, 127]))]
        onsets = {(n.start, n.channel) for n in mine}
        for tick, ch, b in bends:
            if (tick, ch) in onsets:
                v = b + 8192
                evs.append((tick, 3, bytes([0xE0 | ch, v & 0x7F, v >> 7])))
        for n in mine:
            evs.append((n.end, 2, bytes([0x80 | n.channel, n.key, 0])))
            evs.append((n.start, 4, bytes([0x90 | n.channel, n.key, n.velocity])))
        chunks.append(_chunk(evs))

    if (w := text.warning()) is not None:
        res.warnings.append(w)
    header = b"MThd" + struct.pack(">IHHH", 6, 1, len(chunks), PPQ)
    data = header + b"".join(chunks)

    timing_err = max(abs(tick_seconds(n.start, tempos) - n.start_s) for n in notes)
    if timing_err > MAX_ONSET_ERROR_S:
        res.warnings.append(
            f"MIDI onsets differ from the IR by up to {timing_err * 1000:.1f} ms (the IR tempo "
            "map's segment start times do not match its bpm curve, or a tempo change is finer "
            "than the 1/8-beat tempo steps)"
        )
    res.details = {
        "ticks_per_quarter": PPQ,
        "beat_unit": "quarter note",
        "tracks": len(chunks),
        "notes_written": len(notes),
        "notes_with_pitch_bend": len(off_grid),
        "channels_used": sorted({n.channel + 1 for n in notes}),
        "channel_pools": {ir.tracks[i].id: [c + 1 for c in p] for i, p in pools.items()},
        "max_pitch_error_cents": round(max(abs(n.error_cents) for n in notes), 4),
        "max_onset_error_ms": round(timing_err * 1000, 4),
        "tempo_events": len(tempos),
        "microtonal_strategy": STRATEGY,
    }
    return data, res


def _notes(events: list[Any]) -> list[NoteEvent]:
    return [e for e in events if isinstance(e, NoteEvent)]


def _resolve_same_key_overlaps(notes: list[_Note]) -> tuple[int, int]:
    """MIDI cannot hold one key twice on one channel. Shorten the earlier of two overlapping
    notes; drop a later note that starts together with an earlier one (unison duplicate).
    Mutates `notes`; returns (shortened, dropped)."""
    shortened, dropped = 0, 0
    by: dict[tuple[int, int], list[_Note]] = {}
    for n in notes:
        by.setdefault((n.channel, n.key), []).append(n)
    drop: set[int] = set()
    for group in by.values():
        group.sort(key=lambda n: (n.start, -n.end))
        cur = group[0]
        for b in group[1:]:
            if b.start <= cur.start:
                drop.add(id(b))
                dropped += 1
                continue
            if b.start < cur.end:
                cur.end = b.start
                shortened += 1
            cur = b
    notes[:] = [n for n in notes if id(n) not in drop]
    return shortened, dropped


# ---------------------------------------------------------------- reading (verification)
@dataclass(frozen=True)
class DecodedNote:
    track: int
    channel: int
    key: int
    velocity: int
    start: float  # seconds
    end: float
    freq: float  # key + channel bend at note-on


@dataclass
class SMF:
    format: int
    ppq: int
    tracks: list[list[tuple[int, bytes]]]  # (absolute tick, raw event incl. status/meta)


def _read_vlq(buf: bytes, i: int) -> tuple[int, int]:
    v = 0
    while True:
        b = buf[i]
        i += 1
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            return v, i


def read_smf(data: bytes) -> SMF:
    """Parse an SMF (enough of the spec to verify our own and typical files)."""
    if data[:4] != b"MThd":
        raise ValueError("not a Standard MIDI File")
    hlen, fmt, ntrk, div = struct.unpack(">IHHH", data[4:14])
    if div & 0x8000:
        raise ValueError("SMPTE time division is not supported")
    pos = 8 + hlen
    tracks: list[list[tuple[int, bytes]]] = []
    for _ in range(ntrk):
        if data[pos : pos + 4] != b"MTrk":
            raise ValueError("missing MTrk chunk")
        (ln,) = struct.unpack(">I", data[pos + 4 : pos + 8])
        body = data[pos + 8 : pos + 8 + ln]
        pos += 8 + ln
        evs: list[tuple[int, bytes]] = []
        i, tick, running = 0, 0, 0

        while i < len(body):
            d, i = _read_vlq(body, i)
            tick += d
            st = body[i]
            if st == 0xFF:
                kind = body[i + 1]
                n, i = _read_vlq(body, i + 2)
                evs.append((tick, bytes([0xFF, kind]) + body[i : i + n]))
                i += n
                continue
            if st in (0xF0, 0xF7):
                n, i = _read_vlq(body, i + 1)
                i += n
                continue
            if st & 0x80:
                running = st
                i += 1
            size = 1 if running & 0xF0 in (0xC0, 0xD0) else 2
            evs.append((tick, bytes([running]) + body[i : i + size]))
            i += size
        tracks.append(evs)
    return SMF(fmt, div, tracks)


def decode_notes(smf: SMF) -> list[DecodedNote]:
    """Notes with times in seconds (from Set Tempo events) and frequency including bend."""
    tempos = sorted(
        (t, int.from_bytes(ev[2:5], "big"))
        for tr in smf.tracks
        for t, ev in tr
        if ev[:2] == b"\xff\x51"
    )
    ordered = sorted(
        ((t, ti, k, ev) for ti, tr in enumerate(smf.tracks) for k, (t, ev) in enumerate(tr)),
        key=lambda x: (x[0], x[1], x[2]),
    )
    bend = [0] * 16
    rng = [2.0] * 16
    rpn = [(127, 127)] * 16
    on: dict[tuple[int, int], tuple[int, int, int, float]] = {}
    out: list[DecodedNote] = []
    for tick, ti, _, ev in ordered:
        if ev[0] == 0xFF:
            continue
        kind, ch = ev[0] & 0xF0, ev[0] & 0x0F
        if kind == 0xB0:
            cc, v = ev[1], ev[2]
            if cc == 101:
                rpn[ch] = (v, rpn[ch][1])
            elif cc == 100:
                rpn[ch] = (rpn[ch][0], v)
            elif cc == 6 and rpn[ch] == (0, 0):
                rng[ch] = float(v)
        elif kind == 0xE0:
            bend[ch] = (ev[1] | (ev[2] << 7)) - 8192
        elif kind == 0x90 and ev[2] > 0:
            f = freq_of_midi(ev[1] + bend[ch] / 8192 * rng[ch])
            on[(ch, ev[1])] = (tick, ti, ev[2], f)
        elif kind == 0x80 or (kind == 0x90 and ev[2] == 0):
            start = on.pop((ch, ev[1]), None)
            if start is not None:
                t0, tr, vel, f = start
                out.append(
                    DecodedNote(
                        tr,
                        ch,
                        ev[1],
                        vel,
                        tick_seconds(t0, tempos, smf.ppq),
                        tick_seconds(tick, tempos, smf.ppq),
                        f,
                    )
                )
    return sorted(out, key=lambda n: (n.start, n.freq))

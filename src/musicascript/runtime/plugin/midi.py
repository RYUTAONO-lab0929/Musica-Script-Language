"""Hz-based IR notes -> MIDI messages, used only as the internal transport to instruments.

The IR stores frequencies. Each note is mapped to the nearest 12-EDO key (A4 = 440 Hz) and,
when it deviates by more than `TOLERANCE_CENTS`, to a per-channel pitch bend. Every sounding
note gets its own channel so bends never collide (channel 10 is skipped: it is the drum
channel in General MIDI). The bend range is an assumption (`BEND_RANGE_SEMITONES`, the GM
default) — plugins may use another range; the report says so.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .base import MidiMessage, PluginParamError

TOLERANCE_CENTS = 1.0
BEND_RANGE_SEMITONES = 2.0
CHANNELS = tuple(c for c in range(16) if c != 9)


@dataclass(frozen=True)
class NoteSpec:
    start: float
    dur: float
    freq: float
    velocity: float


@dataclass
class MidiPlan:
    messages: list[MidiMessage]
    microtonal_notes: int
    stolen_voices: int


def freq_to_key(freq: float) -> tuple[int, float]:
    """Nearest MIDI key and the remaining deviation in cents."""
    exact = 69.0 + 12.0 * math.log2(freq / 440.0)
    key = int(round(exact))
    return key, (exact - key) * 100.0


def _bend_value(cents: float) -> int:
    v = 8192 + int(round(cents / (BEND_RANGE_SEMITONES * 100.0) * 8192))
    return max(0, min(16383, v))


def plan_midi(notes: list[NoteSpec], sr: int, n: int) -> MidiPlan:
    events: list[tuple[int, int, bytes]] = []  # (frame, order, data); offs before ons
    free_at = dict.fromkeys(CHANNELS, -1)  # channel -> frame when its note ends
    sounding: dict[int, int] = {}  # channel -> key
    pending_off: dict[int, tuple[int, int, bytes]] = {}
    bend = dict.fromkeys(CHANNELS, 8192)
    micro = stolen = 0
    for nt in sorted(notes, key=lambda x: (x.start, x.freq)):
        on = int(nt.start * sr)
        if on >= n:
            continue
        off = min(n, max(on + 1, int((nt.start + nt.dur) * sr)))
        key, cents = freq_to_key(nt.freq)
        if not 0 <= key <= 127:
            raise PluginParamError(
                f"note {nt.freq:g} Hz is outside the MIDI key range a plugin instrument can play"
            )
        free = [c for c in CHANNELS if free_at[c] <= on]
        if free:
            ch = min(free, key=lambda c: (free_at[c], c))
        else:  # steal the voice that ends first
            ch = min(CHANNELS, key=lambda c: (free_at[c], c))
            events.remove(pending_off[ch])
            events.append((on, 0, bytes([0x80 | ch, sounding[ch], 0])))
            stolen += 1
        want = _bend_value(cents) if abs(cents) > TOLERANCE_CENTS else 8192
        if abs(cents) > TOLERANCE_CENTS:
            micro += 1
        if want != bend[ch]:
            events.append((on, 1, bytes([0xE0 | ch, want & 0x7F, want >> 7])))
            bend[ch] = want
        vel = max(1, min(127, int(round(nt.velocity * 127))))
        events.append((on, 2, bytes([0x90 | ch, key, vel])))
        pending_off[ch] = (off, 0, bytes([0x80 | ch, key, 0]))
        events.append(pending_off[ch])
        free_at[ch] = off
        sounding[ch] = key
    events.sort(key=lambda e: (e[0], e[1]))
    msgs = [MidiMessage(f, d) for f, _, d in events if f < n]
    return MidiPlan(msgs, micro, stolen)

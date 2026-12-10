"""Pure mapping Music IR -> LivePlan (ADR-0004 "Minimal adapter interface"). No I/O.

Times: the IR holds absolute seconds; Live clips are placed in beats. Seconds are turned
into beats through the IR tempo map with `export.timing.TempoReader`, the one reader every
beat-based adapter uses (docs/MUSIC_IR_SPEC.md "Tempo map"). One beat = one quarter note,
as in the exporters.

Pitch (ADR-0004 "Microtonal pitch"): per track, if every note lies within +-1 cent of the
12-semitone grid at A4 = 440 Hz (and inside MIDI keys 0..127), the notes become plain MIDI
notes. Otherwise the track's notes are not written and a Degradation records strategy (c),
"render with the standalone runtime and place as an audio clip", which is not implemented
yet. Strategy (b), Live's tuning system, is not implemented either. Nothing is rounded
silently.

Everything the IR asks for that the plan does not do becomes a `Degradation` with its reason.
"""

from __future__ import annotations

import math

from musicascript.export.pitch import nearest_key
from musicascript.export.timing import TempoReader
from musicascript.ir.models import AudioEvent, MusicIR, NoteEvent, SynthEvent, Track

from .types import (
    SENTINEL_TRACK_NAME,
    Capabilities,
    Degradation,
    DeviceSpec,
    LiveNote,
    LivePlan,
    PlannedClip,
    PlannedTrack,
)

MICROTONAL_TOLERANCE_CENTS = 1.0
MIN_LIVE_BPM, MAX_LIVE_BPM = 20.0, 999.0
LIVE_DENOMINATORS = (1, 2, 4, 8, 16)

# Native Live instruments used as a stand-in for built-in MusicaScript instruments. This is an
# approximation of the instrument family only: no parameters are transferred, and the plan
# records a Degradation saying so. Kinds not listed get no instrument.
NATIVE_INSTRUMENT = {
    "synth.sine": "Operator",
    "synth.additive": "Operator",
    "synth.fm": "Operator",
    "synth.subtractive": "Analog",
    "synth.pluck": "Tension",
}


def _velocity(v: float) -> int:
    return max(1, min(127, round(v * 127)))


def _initial_tempo(
    reader: TempoReader, caps: Capabilities, degr: list[Degradation]
) -> float | None:
    first = reader.pieces[0]
    changes = len(reader.pieces) > 1 or first.ramp > 0
    if changes:
        degr.append(
            Degradation(
                "tempo_changes",
                "the IR tempo map changes tempo; only the first tempo is set in Live (tempo "
                "automation is not supported by the bridge). Clip positions still follow the "
                "IR's beats.",
            )
        )
    if not caps.set_tempo:
        degr.append(Degradation("tempo", "the bridge cannot set the tempo"))
        return None
    if not MIN_LIVE_BPM <= first.bpm0 <= MAX_LIVE_BPM:
        degr.append(Degradation("tempo", f"{first.bpm0:g} bpm is outside Live's 20..999 range"))
        return None
    return first.bpm0


def _signature(
    meter: tuple[int, int] | None, caps: Capabilities, degr: list[Degradation]
) -> tuple[int, int] | None:
    if meter is None:
        return None
    num, den = meter
    if not caps.set_signature:
        degr.append(Degradation("meter", "the bridge cannot set the time signature"))
        return None
    if not (1 <= num <= 99 and den in LIVE_DENOMINATORS):
        degr.append(Degradation("meter", f"meter {num}/{den} cannot be set in Live"))
        return None
    return num, den


def _midi_notes(
    notes: list[NoteEvent], reader: TempoReader, track: str, degr: list[Degradation]
) -> list[tuple[int, float, float, int]] | None:
    """(key, start beat, duration in beats, velocity) per note, or None if the track needs
    strategy (c) because a note is off the 12-semitone grid or outside MIDI keys."""
    out: list[tuple[int, float, float, int]] = []
    worst = 0.0
    out_of_range = 0
    for n in notes:
        key, cents = nearest_key(n.freq)
        worst = max(worst, abs(cents))
        if not 0 <= key <= 127:
            out_of_range += 1
            continue
        b0 = reader.beats(n.start)
        b1 = reader.beats(n.start + n.dur)
        out.append((key, b0, b1 - b0, _velocity(n.velocity)))
    if worst > MICROTONAL_TOLERANCE_CENTS or out_of_range:
        why = (
            f"a note is {worst:.1f} cents off the 12-semitone grid (A4 = 440 Hz)"
            if worst > MICROTONAL_TOLERANCE_CENTS
            else f"{out_of_range} note(s) outside MIDI keys 0..127"
        )
        degr.append(
            Degradation(
                "microtonal",
                f"{why}; notes are not written as MIDI. Fallback (c) of ADR-0004 (render this "
                "track with the standalone runtime and place it as an arrangement audio clip) "
                "is not implemented yet, so the track stays empty. Nothing was rounded.",
                track,
            )
        )
        return None
    return out


def _clip(
    notes: list[tuple[int, float, float, int]], track: str, degr: list[Degradation]
) -> PlannedClip | None:
    kept = [n for n in notes if n[1] >= 0]
    if len(kept) < len(notes):
        degr.append(
            Degradation(
                "timing",
                f"{len(notes) - len(kept)} note(s) fall before beat 0 of the tempo map and "
                "were not written",
                track,
            )
        )
    if not kept:
        return None
    start = float(math.floor(min(n[1] for n in kept)))
    end = float(math.ceil(max(n[1] + n[2] for n in kept)))
    length = max(end - start, 1.0)
    live_notes = tuple(
        LiveNote(pitch=k, start_beat=b - start, duration_beats=d, velocity=v)
        for k, b, d, v in sorted(kept, key=lambda n: (n[1], n[0]))
    )
    return PlannedClip(start_beat=start, length_beats=length, notes=live_notes)


def _instrument(
    ir: MusicIR, track: Track, caps: Capabilities, degr: list[Degradation]
) -> DeviceSpec | None:
    kinds = {d.id: d.kind for d in ir.instruments}
    kind = kinds.get(track.instrument, "")
    native = NATIVE_INSTRUMENT.get(kind)
    if native is None:
        what = "plug-in loading" if kind.startswith("plugin.") else "a native equivalent"
        degr.append(
            Degradation(
                "instrument",
                f"instrument kind {kind!r} has no {what} in the bridge; no instrument inserted",
                track.id,
            )
        )
        return None
    if not caps.insert_device:
        degr.append(
            Degradation("instrument", "the bridge cannot insert devices (Live 12.3+)", track.id)
        )
        return None
    degr.append(
        Degradation(
            "instrument",
            f"{kind} approximated by Live's {native}; its parameters are not transferred",
            track.id,
        )
    )
    return DeviceSpec(native)


def _track(
    ir: MusicIR, track: Track, reader: TempoReader, caps: Capabilities, degr: list[Degradation]
) -> PlannedTrack | None:
    notes = [e for e in track.events if isinstance(e, NoteEvent)]
    synths = [e for e in track.events if isinstance(e, SynthEvent)]
    audios = [e for e in track.events if isinstance(e, AudioEvent)]
    kind: str = "audio" if audios and not notes and not synths else "midi"
    name = track.id
    if name == SENTINEL_TRACK_NAME:
        name = track.id + "_track"
        degr.append(Degradation("track_name", f"renamed to {name} (reserved name)", track.id))
    if (kind == "midi" and not caps.create_midi_track) or (
        kind == "audio" and not caps.create_audio_track
    ):
        degr.append(Degradation("track", f"the bridge cannot create {kind} tracks", track.id))
        return None
    if synths:
        degr.append(
            Degradation(
                "synth_events",
                f"{len(synths)} synth gesture(s) have no Live equivalent; render them with the "
                "standalone runtime",
                track.id,
            )
        )
    if audios:
        degr.append(
            Degradation(
                "audio_events",
                f"{len(audios)} audio event(s) not placed: arrangement audio clips are not "
                "supported by the bridge yet",
                track.id,
            )
        )
    if track.controls:
        targets = ", ".join(sorted({c.target for c in track.controls}))
        degr.append(
            Degradation(
                "automation",
                f"control curves ({targets}) not written: automation is not supported by "
                "the bridge",
                track.id,
            )
        )
    if track.bus is not None:
        degr.append(
            Degradation(
                "bus",
                f"bus {track.bus!r} and its effects are not recreated; the track plays to "
                "Live's default output",
                track.id,
            )
        )
    clips: tuple[PlannedClip, ...] = ()
    device = None
    if notes:
        device = _instrument(ir, track, caps, degr)
        if not caps.create_midi_clip:
            degr.append(
                Degradation(
                    "notes",
                    "the bridge cannot create arrangement MIDI clips "
                    "(Track.create_midi_clip unavailable)",
                    track.id,
                )
            )
        else:
            midi = _midi_notes(notes, reader, track.id, degr)
            clip = _clip(midi, track.id, degr) if midi is not None else None
            clips = (clip,) if clip is not None else ()
    return PlannedTrack(
        ir_track=track.id,
        name=name,
        kind="audio" if kind == "audio" else "midi",
        device=device,
        clips=clips,
    )


def plan_from_ir(ir: MusicIR, caps: Capabilities) -> LivePlan:
    degr: list[Degradation] = []
    reader = TempoReader(ir.tempo)
    tempo = _initial_tempo(reader, caps, degr)
    signature = _signature(ir.meter, caps, degr)
    if ir.buses:
        degr.append(
            Degradation(
                "buses",
                f"{len(ir.buses)} bus(es) with effects are not recreated in Live (no return "
                "tracks in bridge v1)",
            )
        )
    if ir.speakers is not None:
        degr.append(Degradation("speakers", "the speaker layout is not mapped to Live"))
    tracks = []
    for t in ir.tracks:
        planned = _track(ir, t, reader, caps, degr)
        if planned is not None:
            tracks.append(planned)
    return LivePlan(
        tempo_bpm=tempo,
        signature=signature,
        tracks=tuple(tracks),
        degradations=tuple(degr),
        warnings=tuple(reader.warnings),
    )

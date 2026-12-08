"""Provenance / analysis report of an export run (JSON + Markdown).

Records where the piece came from (source name and hash, IR version, seed, compiler,
knowledge profile, referenced assets and plugin devices), what it contains, the assumptions
the exporters made, and per format what was written, what was skipped and why, and what could
not be represented exactly. Only names relative to the output directory appear; no absolute
paths.
"""

from __future__ import annotations

import json
from typing import Any

from musicascript.ir.models import AudioEvent, MusicIR, NoteEvent, SynthEvent

from .result import FormatResult

REPORT_VERSION = "1"
GENERATOR = "musicascript-export/0.1.0"
ASSUMPTIONS = [
    "one IR beat is written as one quarter note (the language does not fix a beat's note value)",
    "pitches are referred to the 12-semitone grid with A4 = 440 Hz (MIDI 69); deviations from "
    "it are kept as pitch bend (MIDI) or fractional alteration (MusicXML), never dropped silently",
    "only note events are notated or written as MIDI notes; synth/audio events and control "
    "curves are sound, not notation, and are listed as not exported",
]


def audio_treatments(ir: MusicIR) -> dict[str, int]:
    """How many audio events use each source-material treatment (IR 0.4.0)."""
    audio = [e for t in ir.tracks for e in t.events if isinstance(e, AudioEvent)]
    counts = {
        "slice": sum(e.slice is not None for e in audio),
        "loop": sum(e.loop for e in audio),
        "reverse": sum(e.reverse for e in audio),
        "stretch": sum(e.stretch != 1.0 for e in audio),
        "pitch": sum(e.pitch != 0.0 for e in audio),
        "rate": sum(e.rate != 1.0 for e in audio),
    }
    return {k: v for k, v in counts.items() if v}


def content_summary(ir: MusicIR) -> dict[str, Any]:
    evs = [e for t in ir.tracks for e in t.events]
    return {
        "tracks": len(ir.tracks),
        "note_events": sum(isinstance(e, NoteEvent) for e in evs),
        "synth_events": sum(isinstance(e, SynthEvent) for e in evs),
        "audio_events": sum(isinstance(e, AudioEvent) for e in evs),
        "audio_treatments": audio_treatments(ir),
        "track_control_curves": sum(len(t.controls) for t in ir.tracks),
        "bus_control_curves": sum(len(b.controls) for b in ir.buses),
        "tracks_without_notes": [
            t.id for t in ir.tracks if not any(isinstance(e, NoteEvent) for e in t.events)
        ],
        "duration_s": ir.duration,
        "channels": ir.channels,
        "speakers": ir.speakers.name if ir.speakers else None,
        "meter": f"{ir.meter[0]}/{ir.meter[1]}" if ir.meter else None,
        "tempo_segments": [s.model_dump() for s in ir.tempo],
        "tuning": ir.tuning.model_dump(),
    }


def is_electronic(ir: MusicIR) -> bool:
    """No note events at all: audio / synthesis / control-only content."""
    return not any(isinstance(e, NoteEvent) for t in ir.tracks for e in t.events)


def build_report(
    ir: MusicIR, results: list[FormatResult], source_name: str | None, source_kind: str
) -> dict[str, Any]:
    devices = [*ir.instruments, *(fx for b in ir.buses for fx in b.effects)]
    content = content_summary(ir)
    not_exported = {
        k: content[k]
        for k in (
            "synth_events",
            "audio_events",
            "audio_treatments",
            "track_control_curves",
            "bus_control_curves",
        )
        if content[k]
    }
    return {
        "report_version": REPORT_VERSION,
        "generator": GENERATOR,
        "source": {
            "name": source_name,
            "kind": source_kind,
            "sha256": ir.provenance.source_sha256,
        },
        "ir": {
            "schema_version": ir.schema_version,
            "title": ir.title,
            "seed": ir.seed,
            "compiler": ir.provenance.compiler,
            "provenance_notes": list(ir.provenance.notes),
            "meta": dict(ir.meta),
        },
        "sources_used": {
            "knowledge_profile": ir.provenance.profile,
            "audio_assets": sorted(
                {e.asset for t in ir.tracks for e in t.events if isinstance(e, AudioEvent)}
            ),
            "plugin_devices": sorted({d.kind for d in devices if d.kind.startswith("plugin.")}),
            "devices": sorted({d.kind for d in devices}),
        },
        "content": content,
        "electronic_piece": content["note_events"] == 0,
        "not_in_symbolic_exports": not_exported,
        "assumptions": ASSUMPTIONS,
        "exports": [r.to_dict() for r in results],
    }


def report_markdown(rep: dict[str, Any]) -> str:
    src, ir, used, c = rep["source"], rep["ir"], rep["sources_used"], rep["content"]
    lines = [
        f"# Export report: {ir['title']}",
        "",
        "## Provenance",
        "",
        f"- Source: {src['name'] or '(in memory)'} ({src['kind']}), sha256 `{src['sha256']}`",
        f"- Music IR schema {ir['schema_version']}, compiler `{ir['compiler']}`, seed {ir['seed']}",
        f"- Knowledge profile: {used['knowledge_profile'] or 'none'}",
        f"- Audio assets: {', '.join(used['audio_assets']) or 'none'}",
        f"- Plugin devices: {', '.join(used['plugin_devices']) or 'none'}",
        f"- Devices: {', '.join(used['devices']) or 'none'}",
    ]
    if ir["provenance_notes"]:
        lines.append(f"- Notes: {'; '.join(ir['provenance_notes'])}")
    lines += [
        "",
        "## Content",
        "",
        f"- {c['tracks']} track(s), {c['duration_s']:g} s, {c['channels']} channel(s)"
        + (f", speakers {c['speakers']}" if c["speakers"] else ""),
        f"- Events: {c['note_events']} note, {c['synth_events']} synth, "
        f"{c['audio_events']} audio; control curves: {c['track_control_curves']} track, "
        f"{c['bus_control_curves']} bus",
        f"- Meter: {c['meter'] or 'none'}; tempo segments: {len(c['tempo_segments'])}; "
        f"tuning: {c['tuning']['kind']}",
    ]
    if rep["electronic_piece"]:
        lines.append(
            "- Electronic piece (no note events): score and MIDI exports are skipped on purpose."
        )
    if rep["not_in_symbolic_exports"]:
        skipped = rep["not_in_symbolic_exports"].items()
        items = ", ".join(
            f"{json.dumps(v) if isinstance(v, dict) else v} {k.replace('_', ' ')}"
            for k, v in skipped
        )
        lines.append(f"- Not representable in MIDI/score exports: {items}")
    lines += ["", "## Assumptions", ""] + [f"- {a}" for a in rep["assumptions"]]
    lines += ["", "## Exports", "", "| Format | Status | Files | Reason |", "|---|---|---|---|"]
    for e in rep["exports"]:
        reason = (e["reason"] or "").replace("|", "/")
        lines.append(f"| {e['format']} | {e['status']} | {', '.join(e['files'])} | {reason} |")
    for e in rep["exports"]:
        if e["warnings"] or e["details"]:
            lines += ["", f"### {e['format']}", ""]
            lines += [f"- warning: {w}" for w in e["warnings"]]
            for k, v in e["details"].items():
                lines.append(f"- {k}: {json.dumps(v, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"

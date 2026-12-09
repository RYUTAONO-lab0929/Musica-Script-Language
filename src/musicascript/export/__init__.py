"""Exports from Music IR: MIDI, MusicXML, MEI, PDF score, provenance report.

The exporters consume the IR only (never the language or a runtime). Which formats make sense
depends on the piece: note events can be notated and written as MIDI; electronic pieces
(synth / audio events and control curves only) skip those formats with an explanation instead
of producing empty or misleading files. WAV and stems come from the runtimes (`musica render`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from musicascript.ir.models import MusicIR

from .mei import export_mei
from .midi import export_midi
from .musicxml import export_musicxml
from .pdf import export_pdf
from .report import build_report, content_summary, is_electronic, report_markdown
from .result import ExportError, FormatResult, safe_write
from .score import build_score, has_notes

FORMATS = ("midi", "musicxml", "mei", "pdf", "report")
_LABEL = {"midi": "MIDI", "musicxml": "MusicXML", "mei": "MEI", "pdf": "PDF score"}
_EXT = {"midi": ".mid", "musicxml": ".musicxml", "mei": ".mei", "pdf": ".pdf"}

__all__ = [
    "FORMATS",
    "ExportError",
    "ExportOutcome",
    "FormatResult",
    "export_ir",
    "is_electronic",
    "parse_formats",
]


@dataclass
class ExportOutcome:
    results: list[FormatResult]
    report: dict[str, Any]

    @property
    def ok(self) -> bool:
        return all(r.status != "failed" for r in self.results)


def parse_formats(spec: str) -> list[str]:
    fmts = [f.strip().lower() for f in spec.split(",") if f.strip()]
    unknown = [f for f in fmts if f not in FORMATS]
    if unknown or not fmts:
        raise ExportError(
            f"unknown export format(s) {', '.join(unknown) or '(none)'}; "
            f"choose from {', '.join(FORMATS)}"
        )
    return list(dict.fromkeys(fmts))


def _stem(source_name: str | None, title: str) -> str:
    base = Path(source_name).name if source_name else title
    for suffix in (".json", ".ir", ".msc"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-.") or "piece"


def _electronic_reason(ir: MusicIR, fmt: str) -> str:
    c = content_summary(ir)
    return (
        f"electronic piece: no note events ({c['synth_events']} synth, {c['audio_events']} "
        f"audio events, {c['track_control_curves'] + c['bus_control_curves']} control curves). "
        f"A {_LABEL[fmt]} export would be empty or misleading; render audio with `musica render`"
    )


def _partial_warning(ir: MusicIR) -> str | None:
    """Content of a mixed piece that note-based formats leave out."""
    c = content_summary(ir)
    parts = [
        f"{c[k]} {label}"
        for k, label in (
            ("synth_events", "synth event(s)"),
            ("audio_events", "audio event(s)"),
            ("track_control_curves", "track control curve(s)"),
            ("bus_control_curves", "bus control curve(s)"),
        )
        if c[k]
    ]
    if not parts:
        return None
    msg = "not represented (sound, not notes): " + ", ".join(parts)
    if c["audio_treatments"]:
        msg += (
            " (audio treatments: "
            + ", ".join(f"{k} x{v}" for k, v in c["audio_treatments"].items())
            + ")"
        )
    if c["tracks_without_notes"]:
        msg += "; tracks left out: " + ", ".join(c["tracks_without_notes"])
    return msg


def _prepare_outdir(outdir: Path) -> None:
    # Like the files inside it, the output directory itself is never reached through a link:
    # a symlink there could send the export anywhere the link points.
    if outdir.is_symlink():
        raise ExportError(
            f"output directory {outdir.name!r} is a symbolic link; give the real path"
        )
    if outdir.exists() and not outdir.is_dir():
        raise ExportError(f"output path {outdir.name!r} exists and is not a directory")
    try:
        outdir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ExportError(f"cannot create output directory {outdir.name!r}: {e.strerror}") from e


def export_ir(
    ir: MusicIR,
    outdir: Path,
    formats: list[str] | tuple[str, ...] = FORMATS,
    *,
    source_name: str | None = None,
    source_kind: str = "ir",
) -> ExportOutcome:
    """Write the requested formats into `outdir` and return what happened per format.

    Raises `ExportError` for an invalid request or an unusable output directory (including one
    that is itself a symbolic link; links in its parent path are not checked). A file
    that cannot be written (e.g. the target is a symlink, which is never followed) makes that
    format `failed`; the other formats are still exported.
    """
    fmts = parse_formats(",".join(formats))
    _prepare_outdir(outdir)
    stem = _stem(source_name, ir.title)
    score = build_score(ir) if has_notes(ir) else None
    results: list[FormatResult] = []
    mx: tuple[bytes | None, FormatResult] | None = None
    if score is not None and ("musicxml" in fmts or "pdf" in fmts):
        mx = export_musicxml(ir, score)
    partial = _partial_warning(ir)
    for fmt in fmts:
        if fmt == "report":
            continue
        if score is None:
            results.append(FormatResult(fmt, "skipped", reason=_electronic_reason(ir, fmt)))
            continue
        data: bytes | None
        if fmt == "midi":
            data, res = export_midi(ir)
        elif fmt == "musicxml":
            assert mx is not None
            data, res = mx
        elif fmt == "mei":
            data, res = export_mei(ir, score)
        else:
            assert mx is not None and mx[0] is not None
            data, res = export_pdf(mx[0])
        if data is not None:
            path = outdir / (stem + _EXT[fmt])
            try:
                safe_write(path, data)
            except ExportError as e:
                res.status, res.reason = "failed", str(e)
            else:
                res.files.append(path.name)
                if partial:
                    res.warnings.append(partial)
        results.append(res)

    rep_res = FormatResult("report", "written")
    if "report" in fmts:
        rep_res.files = [f"{stem}.export-report.json", f"{stem}.export-report.md"]
        results.append(rep_res)
    report = build_report(ir, results, Path(source_name).name if source_name else None, source_kind)
    if "report" in fmts:
        try:
            safe_write(
                outdir / rep_res.files[0],
                (json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode(),
            )
            safe_write(outdir / rep_res.files[1], report_markdown(report).encode())
        except ExportError as e:
            rep_res.status, rep_res.reason, rep_res.files = "failed", str(e), []
            report["exports"][-1] = rep_res.to_dict()
    return ExportOutcome(results, report)

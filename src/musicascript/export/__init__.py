"""Exports from Music IR: MIDI, MusicXML, MEI, PDF score, provenance report.

The exporters consume the IR only (never the language or a runtime). Which formats make sense
depends on the piece: note events can be notated and written as MIDI; electronic pieces
(synth / audio events and control curves only) skip those formats with an explanation instead
of producing empty or misleading files. WAV and stems come from the runtimes (`musica render`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from musicascript.echo import shorten
from musicascript.ir.models import MusicIR

from .mei import export_mei
from .midi import export_midi
from .musicxml import export_musicxml
from .pdf import export_pdf
from .report import (
    build_report,
    content_summary,
    is_electronic,
    report_json,
    report_markdown,
)
from .result import ExportError, FormatResult, safe_write
from .score import Score, build_score, has_notes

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


def _unexpected(stage: str, e: Exception) -> str:
    """Why something failed on an unexpected exception (a bug, #129); `stage` names where it
    was raised. The message may echo user text, so it is shortened and its control characters
    escaped."""
    msg = str(e)
    return f"unexpected error in {stage}: {type(e).__name__}" + (f": {shorten(msg)}" if msg else "")


def _crash_reason(fmt: str, e: Exception) -> str:
    """Why a format failed on an unexpected exception raised by its own exporter."""
    return _unexpected(f"the {_LABEL.get(fmt, fmt)} exporter", e)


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
    format `failed`; the other formats are still exported. So does an unexpected exception
    (`Exception` only: `KeyboardInterrupt` and `SystemExit` propagate) raised while one format
    is built: it becomes `failed` with the exception type and a shortened message (#129).

    The shared stages are guarded the same way (#133): an unexpected exception while the
    score is built fails the score-based formats (MusicXML, MEI, PDF) but not MIDI, one while
    the report is built fails the report only, and a MusicXML crash makes PDF fail as "no
    MusicXML to engrave" without running the MusicXML exporter again. The two report files
    are written as a pair: if one cannot be written, neither is left behind.
    """
    fmts = parse_formats(",".join(formats))
    _prepare_outdir(outdir)
    stem = _stem(source_name, ir.title)
    notes = has_notes(ir)
    score: Score | None = None
    score_error = ""  # why the score could not be built (#133)
    if notes:
        try:
            score = build_score(ir)
        except Exception as e:  # fails the score-based formats only; MIDI does not need it
            score_error = _unexpected("the score builder", e)
    results: list[FormatResult] = []
    mx: list[tuple[bytes | None, FormatResult]] = []  # MusicXML, built once for it and PDF

    def musicxml(score: Score) -> tuple[bytes | None, FormatResult]:
        # A crash is cached like any other outcome (#133), so PDF fails because MusicXML did
        # rather than running the MusicXML exporter again and blaming the PDF exporter.
        if not mx:
            try:
                mx.append(export_musicxml(ir, score))
            except Exception as e:
                failed = FormatResult("musicxml", "failed", reason=_crash_reason("musicxml", e))
                mx.append((None, failed))
        return mx[0]

    def build(fmt: str, score: Score | None) -> tuple[bytes | None, FormatResult]:
        if fmt == "midi":
            return export_midi(ir)
        if score is None:
            return None, FormatResult(fmt, "failed", reason=score_error)
        if fmt == "mei":
            return export_mei(ir, score)
        xml, mx_res = musicxml(score)
        if fmt == "musicxml":
            return xml, mx_res
        if xml is None and mx_res.status == "skipped":  # e.g. no note in the octave range
            skipped = FormatResult("pdf", "skipped", reason=mx_res.reason)
            return None, _with_dropped_notes(skipped, score)
        if xml is None:
            reason = "no MusicXML to engrave"
            if mx_res.status == "failed":
                reason += " (the MusicXML exporter failed)"
            return None, FormatResult("pdf", "failed", reason=reason)
        pdf, pdf_res = export_pdf(xml)
        if pdf is not None:  # engraved from the reduced MusicXML: say what it lacks (#147)
            _with_dropped_notes(pdf_res, score)
        return pdf, pdf_res

    partial = _partial_warning(ir)
    for fmt in fmts:
        if fmt == "report":
            continue
        if not notes:
            results.append(FormatResult(fmt, "skipped", reason=_electronic_reason(ir, fmt)))
            continue
        try:
            data, res = build(fmt, score)
        except Exception as e:  # a bug in one exporter must not cost the other formats
            results.append(FormatResult(fmt, "failed", reason=_crash_reason(fmt, e)))
            continue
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
    try:
        report = build_report(
            ir, results, Path(source_name).name if source_name else None, source_kind
        )
    except Exception as e:  # fails the report only; the formats are already on disk (#133)
        rep_res.status, rep_res.reason = "failed", _unexpected("the report builder", e)
        rep_res.files = []
        return ExportOutcome(results, {"exports": [r.to_dict() for r in results]})
    if "report" in fmts:
        _write_report_pair(outdir, report, rep_res)
    return ExportOutcome(results, report)


def _with_dropped_notes(res: FormatResult, score: Score) -> FormatResult:
    """Carry the score's out-of-octave-range drop onto the PDF result (#147): the PDF is
    engraved from the MusicXML, which lacks those notes. Nothing is added when no note was
    dropped, so the PDF entry of every other piece is unchanged."""
    if score.out_of_range_notes:
        res.warnings.append(score.out_of_range_warning)
        res.details["notes_out_of_octave_range"] = score.out_of_range_notes
    return res


def _write_report_pair(outdir: Path, report: dict[str, Any], rep_res: FormatResult) -> None:
    """Write report.json and report.md as a pair (#133). Both contents are built before either
    file is written; if a write fails, the file already written is removed again. So the files
    on disk always match `rep_res` and the report's own entry for it."""

    def fail(reason: str, left: list[str]) -> None:
        rep_res.status, rep_res.reason, rep_res.files = "failed", reason, left
        report["exports"][-1] = rep_res.to_dict()

    try:
        contents = [report_json(report).encode(), report_markdown(report).encode()]
    except Exception as e:  # as for the formats: an unexpected error fails the report only
        fail(_crash_reason("report", e), [])
        return
    written: list[Path] = []
    try:
        for name, data in zip(rep_res.files, contents, strict=True):
            safe_write(outdir / name, data)
            written.append(outdir / name)
    except Exception as e:
        reason = str(e) if isinstance(e, ExportError) else _crash_reason("report", e)
        left: list[str] = []
        for path in written:
            try:
                path.unlink()
            except OSError as ue:  # never claim a file is gone that is still there
                reason += f"; the partial {path.name} could not be removed: {ue.strerror}"
                left.append(path.name)
        fail(reason, left)

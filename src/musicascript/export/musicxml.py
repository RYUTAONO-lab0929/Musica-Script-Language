"""MusicXML 4.0 (score-partwise) writer for the shared score layout (`score.py`).

Microtones are written as fractional `<alter>` values (semitones, 1-cent resolution), which
MusicXML allows; many notation programs display such alterations only approximately, so the
report counts them. No `<accidental>` or `<key>` element is written (the IR has no key).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from musicascript.ir.models import MusicIR

from .pitch import Spelling
from .result import FormatResult
from .score import DIV, Item, Score, build_score, has_notes, no_writable_notes
from .xmltext import clean_tree

DOCTYPE = (
    '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
    '"http://www.musicxml.org/dtds/partwise.dtd">'
)


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrib: str) -> ET.Element:
    el = ET.SubElement(parent, tag, attrib)
    if text is not None:
        el.text = text
    return el


def _fmt(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _note(parent: ET.Element, it: Item, voice: int) -> None:
    pitches: list[Spelling | None] = [*it.pitches] or [None]
    for i, sp in enumerate(pitches):
        n = _sub(parent, "note")
        if i > 0:
            _sub(n, "chord")
        if sp is None:
            r = _sub(n, "rest")
            if it.measure_rest:
                r.set("measure", "yes")
        else:
            p = _sub(n, "pitch")
            _sub(p, "step", sp.step)
            if sp.alter != 0:
                _sub(p, "alter", _fmt(sp.alter))
            _sub(p, "octave", str(sp.octave))
        _sub(n, "duration", str(it.dur))
        if sp is not None:
            if it.tie_stop:
                _sub(n, "tie", type="stop")
            if it.tie_start:
                _sub(n, "tie", type="start")
        _sub(n, "voice", str(voice))
        if it.type:
            _sub(n, "type", it.type)
            for _ in range(it.dots):
                _sub(n, "dot")
        if sp is not None and (it.tie_start or it.tie_stop):
            nt = _sub(n, "notations")
            if it.tie_stop:
                _sub(nt, "tied", type="stop")
            if it.tie_start:
                _sub(nt, "tied", type="start")


def to_musicxml(score: Score, ir: MusicIR, warnings: list[str] | None = None) -> bytes:
    """The MusicXML document; XML-invalid characters in user text are replaced (#123) and
    reported in `warnings`."""
    root = ET.Element("score-partwise", version="4.0")
    work = _sub(root, "work")
    _sub(work, "work-title", score.title)
    ident = _sub(root, "identification")
    enc = _sub(ident, "encoding")
    _sub(enc, "software", "MusicaScript export (musicascript.export)")
    misc = _sub(ident, "miscellaneous")
    _sub(misc, "miscellaneous-field", ir.provenance.source_sha256, name="source-sha256")
    _sub(misc, "miscellaneous-field", ir.schema_version, name="music-ir-version")
    _sub(misc, "miscellaneous-field", str(ir.seed), name="seed")

    plist = _sub(root, "part-list")
    for i, p in enumerate(score.parts):
        sp = _sub(plist, "score-part", id=f"P{i + 1}")
        _sub(sp, "part-name", p.id)

    for i, p in enumerate(score.parts):
        part = _sub(root, "part", id=f"P{i + 1}")
        for m in p.measures:
            me = _sub(part, "measure", number=str(m.number))
            if m.number == 1:
                at = _sub(me, "attributes")
                _sub(at, "divisions", str(DIV))
                tm = _sub(at, "time")
                _sub(tm, "beats", str(score.meter[0]))
                _sub(tm, "beat-type", str(score.meter[1]))
                cl = _sub(at, "clef")
                _sub(cl, "sign", p.clef[0])
                _sub(cl, "line", str(p.clef[1]))
            if i == 0:
                for mark in m.tempo:
                    d = _sub(me, "direction", placement="above")
                    dt = _sub(d, "direction-type")
                    mt = _sub(dt, "metronome")
                    _sub(mt, "beat-unit", "quarter")
                    _sub(mt, "per-minute", _fmt(mark.bpm))
                    if mark.ramp_to is not None:
                        dt2 = _sub(d, "direction-type")
                        _sub(dt2, "words", "accel." if mark.ramp_to > mark.bpm else "rit.")
                    if mark.offset:
                        _sub(d, "offset", str(mark.offset))
                    _sub(d, "sound", tempo=_fmt(mark.bpm))
            first = True
            for vi, items in enumerate(m.voices):
                if not items:
                    continue
                if not first:
                    bk = _sub(me, "backup")
                    _sub(bk, "duration", str(score.measure_units))
                first = False
                for it in items:
                    _note(me, it, vi + 1)
    cleaned = clean_tree(root)
    if cleaned and warnings is not None:
        warnings.append(cleaned)
    ET.indent(root)
    body = ET.tostring(root, encoding="unicode")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + DOCTYPE + "\n" + body + "\n").encode()


def export_musicxml(ir: MusicIR, score: Score | None = None) -> tuple[bytes | None, FormatResult]:
    res = FormatResult("musicxml", "written")
    if not has_notes(ir):
        res.status = "skipped"
        res.reason = "the piece has no note events, so a staff-notation score would be empty"
        return None, res
    score = score or build_score(ir)
    if not score.parts:
        res.status = "skipped"
        res.reason = no_writable_notes(score)
        res.warnings += score.warnings
        res.details = dict(score.details)  # notes: 0, notes_out_of_octave_range: n (#147)
        return None, res
    res.warnings += score.warnings
    if score.microtonal_notes:
        res.warnings.append(
            f"{score.microtonal_notes} note(s) carry a fractional <alter> (microtone, 1-cent "
            "resolution); many notation programs display or play these only approximately"
        )
    res.details = dict(score.details)
    return to_musicxml(score, ir, res.warnings), res

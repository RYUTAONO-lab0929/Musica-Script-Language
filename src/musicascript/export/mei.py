"""MEI 5.0 writer for basic note-based pieces (shared score layout, `score.py`).

"Where appropriate": MEI is written only when every pitch can be spelled with a letter,
octave and an accidental from double flat to double sharp, i.e. the piece's notes are on the
12-semitone grid (A4 = 440 Hz) within 0.5 cent. Microtonal pieces are skipped with a reason
(MusicXML keeps their exact deviations instead). The output is checked to be well-formed XML;
it is not validated against the MEI RelaxNG schema (not bundled).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from musicascript.ir.models import MusicIR

from .result import FormatResult
from .score import Item, Score, build_score, has_notes

MEI_NS = "http://www.music-encoding.org/ns/mei"
_DUR = {"whole": "1", "half": "2", "quarter": "4", "eighth": "8", "16th": "16", "32nd": "32"}
_ACCID = {1: "s", -1: "f", 2: "x", -2: "ff"}


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrib: str) -> ET.Element:
    el = ET.SubElement(parent, tag, {k.replace("_", "."): v for k, v in attrib.items()})
    if text is not None:
        el.text = text
    return el


def _item(layer: ET.Element, it: Item) -> None:
    if it.measure_rest:
        _sub(layer, "mRest")
        return
    attrs = {"dur": _DUR[it.type]}
    if it.dots:
        attrs["dots"] = str(it.dots)
    if it.is_rest:
        _sub(layer, "rest", **attrs)
        return
    tie = None
    if it.tie_start or it.tie_stop:
        tie = "m" if it.tie_start and it.tie_stop else ("i" if it.tie_start else "t")
    holder = _sub(layer, "chord", **attrs) if len(it.pitches) > 1 else layer
    for sp in it.pitches:
        na: dict[str, str] = {"pname": sp.step.lower(), "oct": str(sp.octave)}
        if len(it.pitches) == 1:
            na.update(attrs)
        acc = round(sp.alter)
        if acc:
            # a tied continuation is not re-inflected: the accidental is only gestural
            na["accid.ges" if it.tie_stop else "accid"] = _ACCID[acc]
        if tie:
            na["tie"] = tie
        _sub(holder, "note", **na)


def to_mei(score: Score, ir: MusicIR) -> bytes:
    root = ET.Element("mei", {"xmlns": MEI_NS, "meiversion": "5.0"})
    head = _sub(root, "meiHead")
    fd = _sub(head, "fileDesc")
    ts = _sub(fd, "titleStmt")
    _sub(ts, "title", score.title)
    ps = _sub(fd, "pubStmt")
    _sub(
        ps,
        "annot",
        f"Exported by MusicaScript from Music IR {ir.schema_version}; "
        f"source sha256 {ir.provenance.source_sha256}; seed {ir.seed}",
    )
    sc = _sub(_sub(_sub(_sub(root, "music"), "body"), "mdiv"), "score")
    sd_attrs = {"meter_count": str(score.meter[0]), "meter_unit": str(score.meter[1])}
    first_marks = score.parts[0].measures[0].tempo
    if first_marks:
        sd_attrs["midi_bpm"] = f"{first_marks[0].bpm:g}"
    sd = _sub(sc, "scoreDef", **sd_attrs)
    sg = _sub(sd, "staffGrp")
    for i, p in enumerate(score.parts):
        _sub(
            sg,
            "staffDef",
            n=str(i + 1),
            lines="5",
            clef_shape=p.clef[0],
            clef_line=str(p.clef[1]),
            label=p.id,
        )
    section = _sub(sc, "section")
    unit = score.measure_units / score.meter[0]  # grid units per meter beat
    for k in range(len(score.parts[0].measures)):
        me = _sub(section, "measure", n=str(k + 1))
        for i, p in enumerate(score.parts):
            st = _sub(me, "staff", n=str(i + 1))
            for vi, items in enumerate(p.measures[k].voices):
                if items:
                    layer = _sub(st, "layer", n=str(vi + 1))
                    for it in items:
                        _item(layer, it)
        for mark in score.parts[0].measures[k].tempo:
            _sub(
                me,
                "tempo",
                f"{mark.bpm:g} bpm"
                + (
                    ""
                    if mark.ramp_to is None
                    else (" accel." if mark.ramp_to > mark.bpm else " rit.")
                ),
                staff="1",
                tstamp=f"{mark.offset / unit + 1:g}",
                midi_bpm=f"{mark.bpm:g}",
            )
    ET.indent(root)
    body = ET.tostring(root, "unicode")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n").encode()


def export_mei(ir: MusicIR, score: Score | None = None) -> tuple[bytes | None, FormatResult]:
    res = FormatResult("mei", "written")
    if not has_notes(ir):
        res.status = "skipped"
        res.reason = "the piece has no note events, so MEI notation would be empty"
        return None, res
    score = score or build_score(ir)
    if score.microtonal_notes or score.max_abs_alter > 2:
        res.status = "skipped"
        res.reason = (
            f"{score.microtonal_notes} note(s) lie off the 12-semitone grid (or need more than a "
            "double accidental); this MEI writer spells only 12-name pitches and would have to "
            "round them. Use the MusicXML export, which keeps the exact deviations"
        )
        return None, res
    res.warnings += score.warnings
    res.details = dict(score.details)
    res.details["validation"] = "well-formed XML only (not validated against the MEI schema)"
    return to_mei(score, ir), res

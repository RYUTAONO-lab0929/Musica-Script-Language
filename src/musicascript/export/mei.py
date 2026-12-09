"""MEI 5.0 writer for basic note-based pieces (shared score layout, `score.py`).

"Where appropriate": MEI is written only when every pitch can be spelled with a letter,
octave and an accidental from double flat to double sharp, i.e. the piece's notes are on the
12-semitone grid (A4 = 440 Hz) within 0.5 cent. Microtonal pieces are skipped with a reason
(MusicXML keeps their exact deviations instead). The output is parsed back and checked by
`check_mei`: well-formed XML plus a structural self-check of what this writer emits. Exports are
not validated against the MEI RelaxNG schema at run time; the test suite validates the writer's
output (every demo that exports MEI plus edge cases) against the official MEI 5.0 `mei-all.rng`,
vendored in `third_party/mei-5.0/` (tests/test_mei_schema.py, #107).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from musicascript import safexml
from musicascript.ir.models import MusicIR

from .result import FormatResult
from .score import OCTAVE_RANGE, Item, Score, build_score, has_notes, no_writable_notes
from .xmltext import clean_tree

MEI_NS = "http://www.music-encoding.org/ns/mei"
_DUR = {"whole": "1", "half": "2", "quarter": "4", "eighth": "8", "16th": "16", "32nd": "32"}
_ACCID = {1: "s", -1: "f", 2: "x", -2: "ff"}
VALIDATION = (
    "well-formed XML and a structural self-check (MEI namespace, element nesting, staff and "
    "measure numbering, attribute values); not validated against the MEI RelaxNG schema at "
    "export time (the writer's output is validated against the MEI 5.0 RelaxNG schema in "
    "MusicaScript's test suite)"
)
_PNAMES = frozenset("abcdefg")
_TIES = frozenset("imt")
_OCTS = frozenset(str(o) for o in range(OCTAVE_RANGE[0], OCTAVE_RANGE[1] + 1))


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


def to_mei(score: Score, ir: MusicIR, warnings: list[str] | None = None) -> bytes:
    """The MEI document; XML-invalid characters in user text are replaced (#123) and
    reported in `warnings`."""
    root = ET.Element("mei", {"xmlns": MEI_NS, "meiversion": "5.0"})
    head = _sub(root, "meiHead")
    fd = _sub(head, "fileDesc")
    ts = _sub(fd, "titleStmt")
    _sub(ts, "title", score.title)
    # MEI 5.0 requires <pubStmt> but does not allow <annot> in it; the provenance note
    # belongs in <notesStmt>, which follows <pubStmt> in <fileDesc> (#107).
    _sub(fd, "pubStmt")
    _sub(
        _sub(fd, "notesStmt"),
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
    cleaned = clean_tree(root)
    if cleaned and warnings is not None:
        warnings.append(cleaned)
    ET.indent(root)
    body = ET.tostring(root, "unicode")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n").encode()


def _q(tag: str) -> str:
    return f"{{{MEI_NS}}}{tag}"


def check_mei(data: bytes) -> list[str]:
    """Problems found in MEI bytes written by `to_mei` (empty list = passed).

    Not schema validation: it checks that the document is well-formed and that the subset of
    MEI this writer uses is nested, numbered and attributed the way the writer intends.
    """
    try:
        root = safexml.fromstring(data)
    except safexml.UnsafeXML as e:
        return [str(e)]
    except ET.ParseError as e:
        return [f"not well-formed XML: {e}"]
    errs: list[str] = []
    if root.tag != _q("mei") or root.get("meiversion") != "5.0":
        errs.append("root is not an MEI 5.0 <mei> element")
    if [c.tag for c in root] != [_q("meiHead"), _q("music")]:
        errs.append("<mei> must contain <meiHead> then <music>")
    errs += [
        f"<{el.tag}> is outside the MEI namespace"
        for el in root.iter()
        if not el.tag.startswith(f"{{{MEI_NS}}}")
    ]
    staves = [sd.get("n") for sd in root.iter(_q("staffDef"))]
    if staves != [str(i + 1) for i in range(len(staves))] or not staves:
        errs.append(f"staffDef numbers {staves} are not 1..n")
    for k, me in enumerate(root.iter(_q("measure"))):
        if me.get("n") != str(k + 1):
            errs.append(f"measure {k + 1} is numbered {me.get('n')!r}")
        if [st.get("n") for st in me.findall(_q("staff"))] != staves:
            errs.append(f"measure {k + 1} does not have one <staff> per staffDef")
    durs = set(_DUR.values())
    accids = set(_ACCID.values())
    for parent in root.iter():
        for el in parent:
            tag = el.tag.removeprefix(f"{{{MEI_NS}}}")
            if tag not in ("note", "rest", "chord"):
                continue
            in_chord = parent.tag == _q("chord")
            if (el.get("dur") in durs) == in_chord:  # a chord's notes take the chord's dur
                errs.append(f"<{tag}> has a missing, misplaced or unknown dur {el.get('dur')!r}")
            if el.get("dots") is not None and not el.get("dots", "").isdigit():
                errs.append(f"<{tag}> has dots {el.get('dots')!r}")
            if tag == "chord" and len(el.findall(_q("note"))) < 2:
                errs.append("<chord> has fewer than two notes")
            if tag != "note":
                continue
            # the writer's own octave range (score.OCTAVE_RANGE, #137; notes outside it are
            # left out of the score); MEI 5.0's data.OCTAVE is the same 0..9 (#107)
            if el.get("pname") not in _PNAMES or el.get("oct") not in _OCTS:
                errs.append(f"<note> has pitch {el.get('pname')!r}/{el.get('oct')!r}")
            for a in ("accid", "accid.ges"):
                if el.get(a) is not None and el.get(a) not in accids:
                    errs.append(f"<note> has {a} {el.get(a)!r}")
            if el.get("tie") is not None and el.get("tie") not in _TIES:
                errs.append(f"<note> has tie {el.get('tie')!r}")
    return errs


def export_mei(ir: MusicIR, score: Score | None = None) -> tuple[bytes | None, FormatResult]:
    res = FormatResult("mei", "written")
    if not has_notes(ir):
        res.status = "skipped"
        res.reason = "the piece has no note events, so MEI notation would be empty"
        return None, res
    score = score or build_score(ir)
    if not score.parts:
        res.status = "skipped"
        res.reason = no_writable_notes(score).replace("staff-notation score", "MEI score")
        res.warnings += score.warnings
        res.details = dict(score.details)  # notes: 0, notes_out_of_octave_range: n (#147)
        return None, res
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
    data = to_mei(score, ir, res.warnings)
    problems = check_mei(data)
    if problems:  # a writer bug: do not hand out a document known to be malformed
        res.status = "failed"
        more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
        res.reason = (
            f"MEI self-check failed, {len(problems)} problem(s): " + "; ".join(problems[:5]) + more
        )
        return None, res
    res.details["validation"] = VALIDATION
    return data, res

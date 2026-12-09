"""Standard-library readers for the score and annotation formats found in the corpora.

music21 is only an optional extra used by `scripts/knowledge/` (ADR-0007) and is never imported
from `src/`, so everything here uses `xml.etree`, `zipfile` and plain text parsing:

- MuseScore `.mscx` (XML) and `.mscz` (zip holding an `.mscx`);
- MusicXML `.musicxml` / `.xml` (partwise; timewise gives metadata only) and `.mxl` (zip);
- Humdrum `**kern` (reference records, tandem interpretations, spine splits/merges, `**harm`);
- ABC (one piece per `X:` tune; header fields only);
- RomanText (`.rntxt`, When in Rome `analysis.txt`): composer, title, keys, Roman numerals;
- DCML TSVs (`metadata.tsv`, `harmonies/*.tsv`, `notes/*.tsv`).

MIDI, Sibelius, PDF and audio are not parsed. Each reader returns plain data; errors are raised
as `FormatError` (or any parser exception) and recorded by the indexer without a traceback.
"""

from __future__ import annotations

import csv
import html
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from musicascript import safexml
from musicascript.corpus.normalize import normalize_key, normalize_meter

MAX_FILE_BYTES = 64 * 1024 * 1024  # larger files are recorded as errors, not read
# #192 L4: a zip member (.mxl/.mscz) may inflate to no more XML than a plain .mscx/.musicxml
# file may hold on disk. Both reach ElementTree whole, so one cap bounds the parse of every
# score format (it was 128 MiB, twice the plain-file cap). The cap applies to the member's
# declared size, and zipfile never returns more than that size.
MAX_UNZIPPED_BYTES = MAX_FILE_BYTES
MAX_CONTAINER_BYTES = 1024 * 1024  # META-INF/container.xml of an .mxl

# Format names stored in the index, by file extension.
SCORE_EXTENSIONS: dict[str, str] = {
    ".mscx": "mscx",
    ".mscz": "mscz",
    ".musicxml": "musicxml",
    ".xml": "musicxml",
    ".mxl": "mxl",
    ".krn": "kern",
    ".abc": "abc",
}
# Preferred format when one piece exists in several encodings (cheapest/most complete first).
FORMAT_PREFERENCE: tuple[str, ...] = ("mscx", "musicxml", "mxl", "mscz", "kern", "abc")


class FormatError(ValueError):
    """The file is not in the expected format (recorded as a parse error)."""


class NotAScore(ValueError):
    """The file is valid but holds no score (recorded as `skipped`, not as an error)."""


@dataclass
class PieceInfo:
    """Metadata of one piece, as read from its files."""

    fragment: str = ""  # e.g. the ABC tune number inside a multi-tune file
    composer: str | None = None
    title: str | None = None
    form: str | None = None
    key: str | None = None  # normalised ("F major"), only when the source states the mode
    key_source: str | None = None
    key_signature: int | None = None  # fifths (+ sharps, - flats), first one in the piece
    meters: list[str] = field(default_factory=list)
    instruments: list[str] = field(default_factory=list)
    n_parts: int | None = None
    n_measures: int | None = None
    length_qb: float | None = None  # length in quarter notes
    n_notes: int | None = None
    has_harmony: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Harmony:
    """Roman-numeral labels in order, with cadence labels where the source has them."""

    source: str
    labels: list[str] = field(default_factory=list)
    cadences: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- file access


def read_bytes(path: Path) -> bytes:
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise FormatError(f"file larger than {MAX_FILE_BYTES // (1024 * 1024)} MiB")
    with path.open("rb") as f:
        return f.read()


def read_text(path: Path) -> str:
    data = read_bytes(path)
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError as e:
            raise FormatError("undecodable UTF-16 text") from e
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise FormatError("undecodable text")  # pragma: no cover - latin-1 always decodes


def _zip_member(path: Path, pick: str) -> bytes:
    """Read one member of a zip score: `pick` is "mxl" (container rootfile) or "mscz"."""
    try:
        with zipfile.ZipFile(io.BytesIO(read_bytes(path))) as zf:
            names = zf.namelist()
            name: str | None = None
            if pick == "mxl" and "META-INF/container.xml" in names:
                if zf.getinfo("META-INF/container.xml").file_size > MAX_CONTAINER_BYTES:
                    raise FormatError("mxl container.xml too large")
                root = _xml(zf.read("META-INF/container.xml"))
                for el in root.iter():
                    if el.tag.split("}")[-1] == "rootfile" and el.get("full-path"):
                        name = el.get("full-path")
                        break
            if name is None:
                want = (".mscx",) if pick == "mscz" else (".musicxml", ".xml")
                cands = [n for n in names if n.lower().endswith(want) and "META-INF" not in n]
                name = sorted(cands, key=lambda n: (n.count("/"), n))[0] if cands else None
            if name is None or name not in names:
                raise FormatError(f"no score inside the {pick} archive")
            if zf.getinfo(name).file_size > MAX_UNZIPPED_BYTES:
                raise FormatError("archive member too large")
            return zf.read(name)
    except zipfile.BadZipFile as e:
        raise FormatError(f"bad {pick} archive") from e


def _xml(data: bytes) -> ET.Element:
    try:
        return safexml.fromstring(data)
    except safexml.UnsafeXML as e:
        raise FormatError(str(e)) from e
    except ET.ParseError as e:
        raise FormatError(f"XML parse error: {e}") from e


def _text(el: ET.Element | None) -> str | None:
    if el is None or el.text is None:
        return None
    t = " ".join(el.text.split())
    return t or None


# --------------------------------------------------------------------------- MusicXML

_STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_MAJOR_TONICS = ("Cb", "Gb", "Db", "Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#")
_MINOR_TONICS = ("Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#")


def key_from_fifths(fifths: int, mode: str | None) -> str | None:
    if mode not in ("major", "minor") or not -7 <= fifths <= 7:
        return None
    tonics = _MAJOR_TONICS if mode == "major" else _MINOR_TONICS
    return f"{tonics[fifths + 7]} {mode}"


def _strip_ns(root: ET.Element) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]


def _musicxml_root(data: bytes) -> ET.Element:
    root = _xml(data)
    _strip_ns(root)
    if root.tag not in ("score-partwise", "score-timewise"):
        raise NotAScore(f"XML root <{root.tag}> is not a MusicXML score")
    return root


def _musicxml_info(root: ET.Element) -> PieceInfo:
    info = PieceInfo()
    work = _text(root.find("work/work-title"))
    movement = _text(root.find("movement-title"))
    if work and movement and work != movement:
        info.title = f"{work}: {movement}"
    else:
        info.title = work or movement
    for c in root.findall("identification/creator"):
        if c.get("type") == "composer" and _text(c):
            info.composer = _text(c)
            break
    info.instruments = [
        _text(sp.find("part-name")) or sp.get("id") or ""
        for sp in root.findall("part-list/score-part")
    ]
    info.n_parts = len(info.instruments)
    meters: list[str] = []
    for t in root.iter("time"):
        if t.find("senza-misura") is not None:
            meters.append("senza-misura")
            continue
        m = normalize_meter(f"{_text(t.find('beats'))}/{_text(t.find('beat-type'))}")
        if m:
            meters.append(m)
    info.meters = list(dict.fromkeys(meters))
    for k in root.iter("key"):
        fifths = _text(k.find("fifths"))
        if fifths is None:
            if k.find("key-step") is not None:
                info.extra["non_traditional_key_signature"] = True
            continue
        try:
            info.key_signature = int(fifths)
        except ValueError:
            continue
        mode = _text(k.find("mode"))
        key = key_from_fifths(info.key_signature, mode)
        if key:
            info.key, info.key_source = key, "musicxml-mode"
        break
    info.n_notes = sum(1 for n in root.iter("note") if n.find("rest") is None)
    info.has_harmony = root.find(".//harmony") is not None
    _labelled_words(root, info)
    if root.tag == "score-partwise":
        first = root.find("part")
        if first is not None:
            measures = first.findall("measure")
            info.n_measures = len(measures)
            info.length_qb = _musicxml_length(measures)
    else:
        info.n_measures = len(root.findall("measure"))
    return info


_LABELLED = re.compile(r"\b(Makam|Form|Usul)\s*:\s*([^,;]+)")


def _labelled_words(root: ET.Element, info: PieceInfo) -> None:
    """Read `Makam: ..., Form: ..., Usul: ...` direction text (as written by SymbTr)."""
    for words in list(root.iter("words"))[:20]:
        for label, value in _LABELLED.findall(_text(words) or ""):
            value = value.strip()
            if label == "Form" and not info.form:
                info.form = value
            elif label in ("Makam", "Usul"):
                info.extra.setdefault(label.lower(), value)


def _musicxml_length(measures: list[ET.Element]) -> float | None:
    divisions = 1
    total = Fraction(0)
    for m in measures:
        pos = Fraction(0)
        end = Fraction(0)
        for el in m:
            if el.tag == "attributes":
                d = _text(el.find("divisions"))
                if d and d.isdigit() and int(d) > 0:
                    divisions = int(d)
            elif el.tag in ("note", "backup", "forward"):
                dur_t = _text(el.find("duration"))
                if dur_t is None:
                    continue
                try:
                    dur = Fraction(dur_t) / divisions
                except (ValueError, ZeroDivisionError):
                    continue
                if el.tag == "backup":
                    pos -= dur
                elif el.tag == "note" and el.find("chord") is not None:
                    continue
                else:
                    pos += dur
                end = max(end, pos)
        total += end
    return round(float(total), 4) if total else None


def _musicxml_lines(root: ET.Element) -> dict[str, list[float]]:
    lines: dict[str, list[float]] = {}
    for part in root.findall("part"):
        pid = part.get("id", "?")
        for note in part.iter("note"):
            if note.find("rest") is not None or note.find("chord") is not None:
                continue
            if any(t.get("type") == "stop" for t in note.findall("tie")):
                continue
            pitch = note.find("pitch")
            if pitch is None:
                continue
            step = _text(pitch.find("step"))
            octave = _text(pitch.find("octave"))
            if step not in _STEP or octave is None:
                continue
            alter = float(_text(pitch.find("alter")) or 0)
            value = (int(octave) + 1) * 12 + _STEP[step] + alter
            voice = _text(note.find("voice")) or "1"
            lines.setdefault(f"{pid}/{voice}", []).append(value)
    return lines


# --------------------------------------------------------------------------- MuseScore


def _mscx_root(data: bytes) -> ET.Element:
    root = _xml(data)
    if root.tag != "museScore":
        raise FormatError(f"XML root <{root.tag}> is not a MuseScore file")
    score = root.find("Score")
    if score is None:
        raise FormatError("MuseScore file without <Score>")
    return score


def _mscx_info(score: ET.Element, version: str | None) -> PieceInfo:
    info = PieceInfo()
    tags = {mt.get("name"): _text(mt) for mt in score.findall("metaTag")}
    info.composer = tags.get("composer")
    work, movement = tags.get("workTitle"), tags.get("movementTitle")
    if work and movement and work != movement:
        info.title = f"{work}: {movement}"
    else:
        info.title = work or movement
    if not info.title or not info.composer:
        for t in score.iter("Text"):
            style = _text(t.find("style"))
            text_el = t.find("text")
            value = "".join(text_el.itertext()).strip() if text_el is not None else ""
            if style == "Title" and value and not info.title:
                info.title = " ".join(value.split())
            elif style == "Composer" and value and not info.composer:
                info.composer = " ".join(value.split())
    parts = score.findall("Part")
    info.n_parts = len(parts)
    info.instruments = [_text(p.find("trackName")) or "" for p in parts]
    staves = [s for s in score.findall("Staff") if s.find("Measure") is not None]
    meters: list[str] = []
    for ts in score.iter("TimeSig"):
        m = normalize_meter(f"{_text(ts.find('sigN'))}/{_text(ts.find('sigD'))}")
        if m:
            meters.append(m)
    info.meters = list(dict.fromkeys(meters))
    for ks in score.iter("KeySig"):
        acc = _text(ks.find("accidental")) or _text(ks.find("concertKey"))
        if acc is not None:
            try:
                info.key_signature = int(acc)
            except ValueError:
                pass
            mode = _text(ks.find("mode"))
            key = key_from_fifths(info.key_signature or 0, mode) if mode else None
            if key:
                info.key, info.key_source = key, "mscx-mode"
            break
    if staves:
        info.n_measures, info.length_qb = _mscx_length(staves[0])
    info.n_notes = sum(1 for _ in score.iter("Note"))
    info.has_harmony = score.find(".//Harmony") is not None
    if version:
        info.extra["musescore_version"] = version
    return info


def _mscx_length(staff: ET.Element) -> tuple[int, float | None]:
    measures = staff.findall("Measure")
    sig = Fraction(1)  # whole notes; 4/4 until a TimeSig says otherwise
    total = Fraction(0)
    for m in measures:
        ts = m.find(".//TimeSig")
        if ts is not None:
            n, d = _text(ts.find("sigN")), _text(ts.find("sigD"))
            if n and d and n.isdigit() and d.isdigit() and int(d) > 0:
                sig = Fraction(int(n), int(d))
        length = m.get("len")
        try:
            total += Fraction(length) if length else sig
        except (ValueError, ZeroDivisionError):
            total += sig
    return len(measures), (round(float(total * 4), 4) if measures else None)


def _mscx_lines(score: ET.Element) -> dict[str, list[float]]:
    lines: dict[str, list[float]] = {}
    for staff in score.findall("Staff"):
        sid = staff.get("id", "?")
        tied: dict[str, float | None] = {}
        for measure in staff.findall("Measure"):
            voices = measure.findall("voice") or [measure]
            for vi, voice in enumerate(voices):
                key = f"{sid}/{vi + 1}"
                for chord in voice.findall("Chord"):
                    pitches: list[float] = []
                    continuation = False
                    starts_tie = False
                    for note in chord.findall("Note"):
                        p = _text(note.find("pitch"))
                        if p is None:
                            continue
                        pitches.append(float(p))
                        for sp in note.findall("Spanner"):
                            if sp.get("type") == "Tie" and sp.find("prev") is not None:
                                continuation = True
                            if sp.get("type") == "Tie" and sp.find("next") is not None:
                                starts_tie = True
                        if note.find("Tie") is not None:
                            starts_tie = True
                    if not pitches:
                        continue
                    top = max(pitches)
                    if continuation or tied.get(key) == top:
                        tied[key] = top if starts_tie else None
                        continue
                    lines.setdefault(key, []).append(top)
                    tied[key] = top if starts_tie else None
    return lines


# --------------------------------------------------------------------------- Humdrum kern

_KERN_NOTE = re.compile(r"([a-gA-G])\1*")
_KERN_KEY = re.compile(r"^\*([A-Ga-g][#-]*):([a-z]{3})?$")
_KERN_SIG = re.compile(r"^\*k\[([a-g#\-n]*)\]$")


def _kern_pitch(token: str) -> float | None:
    if "r" in token:
        return None
    m = _KERN_NOTE.search(token)
    if not m:
        return None
    letter = m.group(1)
    reps = len(m.group(0))
    octave = 4 + (reps - 1) if letter.islower() else 3 - (reps - 1)
    rest = token[m.end() :]
    alter = len(rest) - len(rest.lstrip("#")) if rest.startswith("#") else 0
    if rest.startswith("-"):
        alter = -(len(rest) - len(rest.lstrip("-")))
    return float((octave + 1) * 12 + _STEP[letter.upper()] + alter)


@dataclass
class _KernSpine:
    ident: str
    kind: str


def _kern_walk(text: str) -> Iterator[tuple[str, str, str]]:
    """Yield `(record_kind, spine_id_or_"", token)` over a kern file, tracking spine splits.

    record_kind is "ref" (`!!!` record, token = "KEY: value"), "excl" (`**` type), "tandem",
    "data" or "bar". Raises FormatError on spine-count mismatches.
    """
    spines: list[_KernSpine] = []
    counter = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line:
            continue
        if line.startswith("!!"):
            if line.startswith("!!!") and ":" in line:
                yield "ref", "", line[3:]
            continue
        tokens = line.split("\t")
        if line.startswith("**") and not spines:
            spines = [_KernSpine(str(i), t) for i, t in enumerate(tokens)]
            counter = len(spines)
            for t in tokens:
                yield "excl", "", t
            continue
        if not spines:
            continue
        if len(tokens) != len(spines):
            raise FormatError(f"spine count mismatch at line {lineno}")
        if tokens[0].startswith("*"):
            new: list[_KernSpine] = []
            i = 0
            while i < len(tokens):
                tok, sp = tokens[i], spines[i]
                if tok == "*^":
                    # the first sub-spine continues the voice, the second is a new one
                    new += [sp, _KernSpine(f"{sp.ident}.{lineno}", sp.kind)]
                elif tok == "*v":
                    j = i
                    while j < len(tokens) and tokens[j] == "*v":
                        j += 1
                    new.append(sp)
                    i = j
                    continue
                elif tok == "*-":
                    pass
                elif tok == "*+":
                    new += [sp, _KernSpine(str(counter), "?")]
                    counter += 1
                elif tok == "*x" and i + 1 < len(tokens) and tokens[i + 1] == "*x":
                    new += [spines[i + 1], sp]
                    i += 2
                    continue
                elif tok.startswith("**"):
                    new.append(_KernSpine(sp.ident, tok))
                else:
                    new.append(sp)
                    yield "tandem", sp.ident + "\t" + sp.kind, tok
                i += 1
            spines = new
            continue
        if tokens[0].startswith("!"):
            continue
        if tokens[0].startswith("="):
            yield "bar", "", tokens[0]
            continue
        for tok, sp in zip(tokens, spines, strict=True):
            if tok != ".":
                yield "data", sp.ident + "\t" + sp.kind, tok


def _kern_info(text: str) -> PieceInfo:
    excl = next((ln for ln in text.splitlines() if ln.startswith("**")), "")
    if "**kern" not in excl.split("\t"):
        raise NotAScore("no **kern spine")
    info = PieceInfo()
    refs: dict[str, str] = {}
    kern_spines = 0
    meters: list[str] = []
    instruments: list[str] = []
    n_notes = 0
    bars: set[str] = set()
    for kind, spine, tok in _kern_walk(text):
        if kind == "ref":
            k, _, v = tok.partition(":")
            refs.setdefault(k.strip(), html.unescape(v.strip()))
        elif kind == "excl":
            if tok == "**kern":
                kern_spines += 1
            elif tok in ("**harm", "**rhrm"):
                info.has_harmony = True
        elif kind == "tandem":
            if tok.startswith("*M") and tok[2:3].isdigit():
                m = normalize_meter(tok)
                if m:
                    meters.append(m)
            elif tok.startswith('*I"') and spine.endswith("**kern"):
                instruments.append(tok[3:])
            elif info.key is None and (km := _KERN_KEY.match(tok)):
                info.key = normalize_key(km.group(1) + (km.group(2) or ""))
                info.key_source = "kern-tandem"
            elif info.key_signature is None and (ks := _KERN_SIG.match(tok)):
                body = ks.group(1)
                info.key_signature = body.count("#") - body.count("-")
        elif kind == "bar":
            mb = re.match(r"^=+(\d+)", tok)
            if mb:
                bars.add(mb.group(1))
        elif kind == "data" and spine.endswith("**kern"):
            for sub in tok.split(" "):
                if _kern_pitch(sub) is not None and "_" not in sub and "]" not in sub:
                    n_notes += 1
    if kern_spines == 0:
        raise NotAScore("no **kern spine")
    info.composer = refs.get("COM")
    otl = refs.get("OTL") or next((v for k, v in refs.items() if k.startswith("OTL")), None)
    opr = refs.get("OPR")
    info.title = f"{opr}: {otl}" if opr and otl and opr != otl else (otl or opr)
    info.form = refs.get("AGN") or None
    for k in ("SCT", "SCA", "OPS", "ONM", "CDT"):
        if refs.get(k):
            info.extra[k] = refs[k]
    info.meters = list(dict.fromkeys(meters))
    info.instruments = list(dict.fromkeys(instruments))
    info.n_parts = kern_spines
    info.n_measures = len(bars) or None
    info.n_notes = n_notes
    return info


def _kern_lines(text: str) -> dict[str, list[float]]:
    lines: dict[str, list[float]] = {}
    for kind, spine, tok in _kern_walk(text):
        if kind != "data" or not spine.endswith("**kern"):
            continue
        first = tok.split(" ")[0]
        if "_" in first or "]" in first:
            continue
        p = _kern_pitch(first)
        if p is not None:
            lines.setdefault(spine.split("\t")[0], []).append(p)
    return lines


def _kern_harmony(text: str) -> Harmony | None:
    h = Harmony(source="kern-harm")
    found = False
    for kind, spine, tok in _kern_walk(text):
        if kind == "excl" and tok == "**harm":
            found = True
        if kind == "data" and spine.endswith("**harm"):
            label = re.sub(r"^[\d.]+", "", tok).strip()
            if label and label not in (".", "r"):
                h.labels.append(label)
    return h if found else None


# --------------------------------------------------------------------------- ABC


def _abc_infos(text: str) -> list[PieceInfo]:
    tunes: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("X:"):
            current = [line]
            tunes.append(current)
        elif current is not None:
            current.append(line)
    if not tunes:
        tunes = [text.splitlines()]
    out: list[PieceInfo] = []
    seen: dict[str, int] = {}
    for lines in tunes:
        fields: dict[str, list[str]] = {}
        voices: set[str] = set()
        in_header = True
        for line in lines:
            if len(line) >= 2 and line[1] == ":" and line[0].isalpha():
                k, v = line[0], line[2:].split("%")[0].strip()
                if k == "V" and v:
                    voices.add(v.split()[0])
                if in_header:
                    fields.setdefault(k, []).append(v)
                if k == "K":
                    in_header = False
        x = (fields.get("X") or [""])[0] or str(len(out) + 1)
        seen[x] = seen.get(x, 0) + 1
        frag = x if seen[x] == 1 else f"{x}.{seen[x]}"
        info = PieceInfo(fragment=frag)
        info.title = (fields.get("T") or [""])[0] or None
        info.composer = (fields.get("C") or [""])[0] or None
        info.form = (fields.get("R") or [""])[0] or None
        meter = normalize_meter((fields.get("M") or [""])[0])
        info.meters = [meter] if meter else []
        k_field = (fields.get("K") or [""])[0]
        key = normalize_key(k_field.split(" ")[0] if " " in k_field else k_field)
        if key is None and " " in k_field:
            key = normalize_key(k_field.replace(" ", ""))
        if key:
            info.key, info.key_source = key, "abc-K"
        info.n_parts = max(1, len(voices))
        out.append(info)
    return out


# --------------------------------------------------------------------------- RomanText

_RN_MEASURE = re.compile(r"^m(\d+)(?:-\d+)?\s")
_RN_BEAT = re.compile(r"^b\d+(\.\d+)?$")


def looks_like_rntxt(text: str) -> bool:
    head = text[:2000]
    return bool(re.search(r"^m\d+\s", head, re.M)) and bool(
        re.search(r"^(Composer|Title|Time Signature):", head, re.M)
    )


def _rntxt_parse(text: str) -> tuple[PieceInfo, Harmony]:
    info = PieceInfo(has_harmony=True)
    h = Harmony(source="rntxt")
    meters: list[str] = []
    last_measure = 0
    for raw in text.splitlines():
        line = raw.strip()
        mm = _RN_MEASURE.match(line + " ")
        if not mm:
            name, sep, value = line.partition(":")
            value = value.strip()
            if not sep:
                continue
            if name == "Composer":
                info.composer = value or None
            elif name == "Title":
                info.title = value or None
            elif name == "Movement" and value:
                info.title = f"{info.title}: {value}" if info.title else value
            elif name == "Time Signature" and (m := normalize_meter(value)):
                meters.append(m)
            continue
        if re.match(r"^m\d+var", line):
            continue
        last_measure = max(last_measure, int(mm.group(1)))
        for tok in line.split()[1:]:
            if _RN_BEAT.match(tok) or tok in ("||", "|", "||:", ":||"):
                continue
            if tok.endswith(":"):
                key = normalize_key(tok)
                if key:
                    h.keys.append(key)
                    if info.key is None:
                        info.key, info.key_source = key, "rntxt"
                continue
            h.labels.append(tok)
    if not h.labels and not h.keys:
        raise FormatError("no RomanText measures")
    info.meters = list(dict.fromkeys(meters))
    info.n_measures = last_measure or None
    return info, h


# --------------------------------------------------------------------------- DCML TSV


def read_tsv(path: Path) -> list[dict[str, str]]:
    text = read_text(path)
    return list(csv.DictReader(io.StringIO(text), delimiter="\t"))


def dcml_info(row: dict[str, str]) -> PieceInfo:
    """Metadata of one DCML piece from its `metadata.tsv` row (no score parsing needed)."""
    info = PieceInfo()
    info.composer = row.get("composer") or row.get("composer_text") or None
    work = row.get("workTitle") or row.get("title_text") or ""
    movement = row.get("movementTitle") or row.get("subtitle_text") or ""
    number = row.get("workNumber") or ""
    if number and number not in work:
        work = f"{work} {number}".strip()
    info.title = f"{work}: {movement}" if work and movement else (work or movement or None)
    if not info.title and row.get("piece"):
        info.title = row["piece"]
        info.extra["title_from"] = "piece name"
    info.meters = list(dict.fromkeys(re.findall(r"\d+/\d+", row.get("TimeSig", ""))))
    sigs = re.findall(r":\s*(-?\d+)", row.get("KeySig", ""))
    if sigs:
        info.key_signature = int(sigs[0])
    key = normalize_key(row.get("annotated_key"))
    if key:
        info.key, info.key_source = key, "dcml-annotated"
    instruments = [
        row[k] for k in sorted(row) if re.fullmatch(r"staff_\d+_instrument", k or "") and row[k]
    ]
    staves = [k for k in row if re.fullmatch(r"staff_\d+_ambitus", k or "") and row[k]]
    info.instruments = instruments
    info.n_parts = len(instruments) or len(staves) or None
    for col, attr in (("last_mn", "n_measures"), ("n_onsets", "n_notes")):
        v = row.get(col, "")
        if v.isdigit():
            setattr(info, attr, int(v))
    try:
        info.length_qb = float(row["length_qb"]) if row.get("length_qb") else None
    except ValueError:
        pass
    info.has_harmony = (row.get("label_count") or "0") not in ("", "0")
    for k in ("composed_start", "composed_end", "harmony_version"):
        if row.get(k):
            info.extra[k] = row[k]
    return info


def dcml_harmony(path: Path) -> Harmony:
    h = Harmony(source="dcml-harmonies-tsv")
    for row in read_tsv(path):
        chord = (row.get("chord") or "").strip()
        if chord:
            h.labels.append(chord)
        cad = (row.get("cadence") or "").strip()
        if cad:
            h.cadences.append(cad)
        lk = row.get("localkey") or ""
        if lk and (not h.keys or h.keys[-1] != lk):
            h.keys.append(lk)
    return h


def dcml_lines(path: Path) -> dict[str, list[float]]:
    """Melodic lines from a DCML notes TSV: per staff/voice, top note per onset, no tie ends."""
    by_voice: dict[str, dict[str, float]] = {}
    order: dict[str, list[str]] = {}
    for row in read_tsv(path):
        if row.get("tied") in ("0", "-1"):
            continue
        try:
            midi = float(row["midi"])
        except (KeyError, ValueError):
            continue
        voice = f"{row.get('staff', '?')}/{row.get('voice', '1')}"
        onset = row.get("quarterbeats") or f"{row.get('mc')}:{row.get('mc_onset')}"
        slot = by_voice.setdefault(voice, {})
        if onset not in slot:
            order.setdefault(voice, []).append(onset)
            slot[onset] = midi
        else:
            slot[onset] = max(slot[onset], midi)
    return {v: [by_voice[v][o] for o in order[v]] for v in order}


# --------------------------------------------------------------------------- dispatch


def rntxt_info(path: Path) -> PieceInfo:
    return _rntxt_parse(read_text(path))[0]


def parse_score(path: Path, fmt: str) -> list[PieceInfo]:
    """Metadata for a score file; a list because one ABC file can hold many tunes."""
    if fmt == "musicxml":
        return [_musicxml_info(_musicxml_root(read_bytes(path)))]
    if fmt == "mxl":
        return [_musicxml_info(_musicxml_root(_zip_member(path, "mxl")))]
    if fmt in ("mscx", "mscz"):
        data = read_bytes(path) if fmt == "mscx" else _zip_member(path, "mscz")
        root = _xml(data)
        return [_mscx_info(_mscx_root(data), root.get("version"))]
    if fmt == "kern":
        return [_kern_info(read_text(path))]
    if fmt == "abc":
        return _abc_infos(read_text(path))
    if fmt == "rntxt":
        return [_rntxt_parse(read_text(path))[0]]
    raise FormatError(f"unsupported format {fmt}")


def melodic_lines(path: Path, fmt: str) -> dict[str, list[float]] | None:
    """Pitch sequences (semitones above C-1) per voice, or None if the format has no notes."""
    if fmt == "musicxml":
        return _musicxml_lines(_musicxml_root(read_bytes(path)))
    if fmt == "mxl":
        return _musicxml_lines(_musicxml_root(_zip_member(path, "mxl")))
    if fmt in ("mscx", "mscz"):
        data = read_bytes(path) if fmt == "mscx" else _zip_member(path, "mscz")
        return _mscx_lines(_mscx_root(data))
    if fmt == "kern":
        return _kern_lines(read_text(path))
    if fmt == "dcml-notes":
        return dcml_lines(path)
    return None


def harmony(path: Path, fmt: str) -> Harmony | None:
    if fmt == "rntxt":
        return _rntxt_parse(read_text(path))[1]
    if fmt == "dcml-harmonies":
        return dcml_harmony(path)
    if fmt == "kern":
        return _kern_harmony(read_text(path))
    return None

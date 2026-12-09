"""Normalisation of keys, meters and names, shared by the parsers and the query API.

Keys are stored only when a source states the mode (an annotation, a kern `*G:` tandem, a
MusicXML `<mode>`, an ABC `K:` field). A bare key signature is stored separately as a number
of fifths, because a signature alone does not determine a key — and many repertories in the
corpora (chant, makam, Renaissance modal music) are not major/minor tonal at all.
"""

from __future__ import annotations

import re
import unicodedata

MODES = {
    "major": "major",
    "maj": "major",
    "ionian": "ionian",
    "ion": "ionian",
    "minor": "minor",
    "min": "minor",
    "m": "minor",
    "aeolian": "aeolian",
    "aeo": "aeolian",
    "dorian": "dorian",
    "dor": "dorian",
    "phrygian": "phrygian",
    "phr": "phrygian",
    "lydian": "lydian",
    "lyd": "lydian",
    "mixolydian": "mixolydian",
    "mix": "mixolydian",
    "locrian": "locrian",
    "loc": "locrian",
}

_KEY_RE = re.compile(r"^([A-Ga-g])([#♯b♭\-]*)\s*([A-Za-z]*)$")
_METER_RE = re.compile(r"(\d+(?:\+\d+)*)\s*/\s*(\d+)")


def normalize_key(text: str | None) -> str | None:
    """`"F"`, `"f"`, `"b-:"`, `"Eb:"`, `"Gm"`, `"Ador"`, `"F# minor"` -> `"F major"` etc.

    Without an explicit mode word, an upper-case tonic means major and a lower-case tonic
    minor (the DCML, Humdrum and RomanText convention). Returns None when not a key.
    """
    if not text:
        return None
    s = text.strip().rstrip(":").replace(":", " ").strip()
    m = _KEY_RE.match(s)
    if not m:
        return None
    letter, accs, mode_word = m.groups()
    if mode_word:
        if mode_word == "M":
            mode = "major"
        else:
            found = MODES.get(mode_word.lower())
            if found is None:
                return None
            mode = found
    else:
        mode = "minor" if letter.islower() else "major"
    acc = "".join("#" if a in "#♯" else "b" for a in accs)
    return f"{letter.upper()}{acc} {mode}"


def normalize_meter(text: str | None) -> str | None:
    """`"4/4"`, `"*M3/8"`, `"C"`, `"C|"` -> `"4/4"`, `"3/8"`, `"4/4"`, `"2/2"`."""
    if not text:
        return None
    s = text.strip()
    if s.startswith("*M"):
        s = s[2:]
    if s in ("C", "c"):
        return "4/4"
    if s in ("C|", "c|", "¢"):
        return "2/2"
    m = _METER_RE.search(s)
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}"


def fold(text: str | None) -> str:
    """Case- and accent-insensitive search form: `"Dvořák, Antonín"` -> `"dvorak antonin"`."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    plain = plain.casefold().replace("ø", "o").replace("ß", "ss")
    return " ".join(re.sub(r"[^0-9a-z]+", " ", plain).split())


def meters_field(meters: list[str]) -> str:
    """Store distinct meters as `|3/4|2/4|` so that one LIKE finds any of them."""
    distinct = list(dict.fromkeys(m for m in meters if m))
    return "|" + "|".join(distinct) + "|" if distinct else ""

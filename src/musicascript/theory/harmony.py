"""Roman-numeral harmony analysis for tonal, 12-EDO music (common-practice scope only).

Each vertical slice of `ScoreView.slices` (one sonority per onset; each track gives its
highest sounding note) is labelled independently:

1. Its pitch-class set is matched against tertian chord templates (triads and seventh
   chords). A match must contain the root and the third (and the seventh, for seventh
   chords); the fifth may be omitted except where it defines the quality (diminished,
   augmented, half-diminished and fully diminished chords). Among matches, fewer missing
   tones win, then diatonic roots, then the root that is in the bass.
2. The root is named by scale degree of the key (`meta.key`, e.g. "C major", "f# minor").
   Minor keys use the harmonic-minor leading tone for V and vii, and also accept the natural
   seventh degree (v, VII). Chromatic chords that are a dominant (V, V7) or leading-tone chord
   (vii°, vii°7, viiø7) of a diatonic major/minor triad are labelled as applied chords
   ("V7/V", "vii°7/ii"); other chromatic roots get a b/# prefix ("bII6", "bVI").
3. Inversion figures follow the usual figured-bass abbreviations (6, 64; 7, 65, 43, 42).

Symmetric chords (diminished sevenths, augmented triads) have no unique root without pitch
spelling; the most usual reading is chosen (see `_DIM7_TARGET_ORDER`, `_AUG_ROOT_ORDER`).
Minor keys also read IV and ii with the raised sixth (melodic minor) as diatonic, and a major
tonic triad as I (Picardy third). Slices (`ScoreView.slices`) containing a note more than
10 cents off 12-EDO are never rounded: they get `roman=None` and list the note in `off_grid`.

This is a per-onset labelling, not a reduction: passing tones, suspensions and other
non-chord tones are *not* filtered out, so such slices may get an unrelated label or none
(`roman=None`). Spelling is not available in Music IR (pitch is frequency), so enharmonic
distinctions (e.g. German augmented sixth vs. V7/bII) are not made.

Scope: refused (`RulesetScopeError`) for any tuning other than 12-EDO and for any declared
`meta.style` outside the common-practice style tags.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from musicascript.echo import shorten
from musicascript.ir.models import MusicIR
from musicascript.theory.core import (
    RulesetScopeError,
    TheoryError,
    style_in_scope,
    style_scope_hint,
)
from musicascript.theory.view import NoteView, ScoreView, Slice, midi_name, tuning_key

Mode = Literal["major", "minor"]

COMMON_PRACTICE_STYLES = frozenset({"common_practice", "tonal", "baroque", "classical", "romantic"})

_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_PC_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
_KEY_RE = re.compile(r"^\s*([A-Ga-g])([#b]*)\s*([A-Za-z]+)?\s*$")
_MODE_WORDS: dict[str, Mode] = {
    "major": "major",
    "maj": "major",
    "minor": "minor",
    "min": "minor",
}

_MAJOR_SCALE = frozenset({0, 2, 4, 5, 7, 9, 11})
# natural minor + raised leading tone (harmonic minor's 7th): both are diatonic in minor.
_MINOR_SCALE = frozenset({0, 2, 3, 5, 7, 8, 10, 11})

# Numeral of a root, by semitones above the tonic.
_NUMERAL = {
    "major": {
        0: "I",
        1: "bII",
        2: "II",
        3: "bIII",
        4: "III",
        5: "IV",
        6: "#IV",
        7: "V",
        8: "bVI",
        9: "VI",
        10: "bVII",
        11: "VII",
    },
    "minor": {
        0: "I",
        1: "bII",
        2: "II",
        3: "III",
        4: "#III",
        5: "IV",
        6: "#IV",
        7: "V",
        8: "VI",
        9: "#VI",
        10: "VII",
        11: "VII",
    },
}
# Diatonic major/minor triads that can be the target of an applied chord ("/V", "/ii").
_TONICIZABLE = {
    "major": {2: "ii", 4: "iii", 5: "IV", 7: "V", 9: "vi"},
    "minor": {3: "III", 5: "iv", 7: "V", 8: "VI", 10: "VII"},
}

# quality -> (intervals above the root, required intervals, is a seventh chord)
_TEMPLATES: dict[str, tuple[tuple[int, ...], frozenset[int], bool]] = {
    "major": ((0, 4, 7), frozenset({0, 4}), False),
    "minor": ((0, 3, 7), frozenset({0, 3}), False),
    "diminished": ((0, 3, 6), frozenset({0, 3, 6}), False),
    "augmented": ((0, 4, 8), frozenset({0, 4, 8}), False),
    "dominant7": ((0, 4, 7, 10), frozenset({0, 4, 10}), True),
    "major7": ((0, 4, 7, 11), frozenset({0, 4, 11}), True),
    "minor7": ((0, 3, 7, 10), frozenset({0, 3, 10}), True),
    "half-diminished7": ((0, 3, 6, 10), frozenset({0, 3, 6, 10}), True),
    "diminished7": ((0, 3, 6, 9), frozenset({0, 3, 6, 9}), True),
}
_UPPER = frozenset({"major", "augmented", "dominant7", "major7"})
_MARK = {
    "diminished": "°",
    "augmented": "+",
    "half-diminished7": "ø",
    "diminished7": "°",
    "major7": "M",
}
# Symmetric chords (°7, +) have several candidate roots with the same pitch classes. Without
# pitch spelling the root is chosen by the most usual reading: for a diminished seventh the
# degree it leads to (tonic first, then the usual tonicized degrees); for an augmented triad
# the degree of its root.
_DIM7_TARGET_ORDER: dict[str, tuple[int, ...]] = {
    "major": (0, 7, 2, 9, 5, 4),
    "minor": (0, 7, 5, 3, 8, 10),
}
_AUG_ROOT_ORDER: dict[str, tuple[int, ...]] = {"major": (0, 7, 5), "minor": (3, 7, 0)}
# Raised sixth degree of melodic minor: IV and ii (ii7) with it are read as diatonic.
_MINOR_RAISED_SIX = 9
_TRIAD_FIG = ("", "6", "64")
_SEVENTH_FIG = ("7", "65", "43", "42")


@dataclass(frozen=True)
class Key:
    tonic: int  # pitch class 0-11
    mode: Mode

    @property
    def name(self) -> str:
        return f"{_PC_NAMES[self.tonic]} {self.mode}"

    @property
    def scale(self) -> frozenset[int]:
        base = _MAJOR_SCALE if self.mode == "major" else _MINOR_SCALE
        return frozenset((self.tonic + d) % 12 for d in base)

    @property
    def leading_tone(self) -> int:
        return (self.tonic + 11) % 12

    def degree(self, pc: int) -> int:
        """Semitones of `pc` above the tonic (0-11)."""
        return (pc - self.tonic) % 12


def parse_key(value: object) -> Key:
    """Parse "C major", "f# minor", "Bb", "c" (upper case = major, lower case = minor)."""
    m = _KEY_RE.match(str(value)) if isinstance(value, str) else None
    if m is None:
        raise TheoryError(
            f"meta key {shorten(repr(value))} is not a key like 'C major' or 'f# minor'"
        )
    letter, accidentals, mode_word = m.groups()
    pc = (_PC[letter.upper()] + accidentals.count("#") - accidentals.count("b")) % 12
    if mode_word is None:
        mode: Mode = "major" if letter.isupper() else "minor"
    elif mode_word.lower() in _MODE_WORDS:
        mode = _MODE_WORDS[mode_word.lower()]
    else:
        raise TheoryError(f"meta key {shorten(repr(value))}: mode must be major or minor")
    return Key(pc, mode)


@dataclass(frozen=True)
class Chord:
    root: int  # pitch class
    quality: str  # key of _TEMPLATES
    bass: int  # pitch class of the lowest sounding note
    missing: int  # template tones not present

    @property
    def is_seventh(self) -> bool:
        return _TEMPLATES[self.quality][2]

    @property
    def inversion(self) -> int:
        """0 = root position, 1 = first, 2 = second, 3 = third inversion."""
        interval = (self.bass - self.root) % 12
        return _TEMPLATES[self.quality][0].index(interval)


@dataclass(frozen=True)
class HarmonyLabel:
    time: float
    notes: tuple[NoteView, ...]  # lowest first
    chord: Chord | None
    roman: str | None
    off_grid: tuple[NoteView, ...] = ()  # sounding notes > 10 cents off 12-EDO: not analysed

    @property
    def degree_root(self) -> int | None:
        return None if self.chord is None else self.chord.root

    def to_dict(self, key: Key) -> dict[str, Any]:
        c = self.chord
        return {
            "time": round(self.time, 6),
            "pitches": [midi_name(n.midi) for n in self.notes],
            "roman": self.roman,
            "root": None if c is None else _PC_NAMES[c.root],
            "quality": None if c is None else c.quality,
            "inversion": None if c is None else c.inversion,
            "bass": None if c is None else _PC_NAMES[c.bass],
            "key": key.name,
            "location": self.notes[0].location().to_dict() if self.notes else None,
            "off_grid": [
                {"track": n.track, "freq": round(n.freq, 4), "cents_from_12edo": round(n.cents, 2)}
                for n in self.off_grid
            ],
        }


def identify_chord(pcs: frozenset[int], bass: int, key: Key | None = None) -> Chord | None:
    """Best tertian chord containing exactly `pcs` (see module docstring), or None."""
    if len(pcs) < 2:
        return None
    best: tuple[tuple[int, ...], Chord] | None = None
    for root in range(12):
        for quality, (intervals, required, seventh) in _TEMPLATES.items():
            tones = {(root + i) % 12 for i in intervals}
            if not pcs <= tones or not {(root + i) % 12 for i in required} <= pcs:
                continue
            chord = Chord(root, quality, bass, len(tones - pcs))
            rank = (
                chord.missing,
                int(seventh),
                _symmetric_priority(quality, root, key),
                int(key is not None and root not in key.scale),
                int(root != bass),
            )
            if best is None or rank < best[0]:
                best = (rank, chord)
    return None if best is None else best[1]


def _symmetric_priority(quality: str, root: int, key: Key | None) -> int:
    """Lower is better; 0 for non-symmetric chords or without a key."""
    if key is None:
        return 0
    if quality == "diminished7":
        order = _DIM7_TARGET_ORDER[key.mode]
        target = key.degree(root + 1)
    elif quality == "augmented":
        order = _AUG_ROOT_ORDER[key.mode]
        target = key.degree(root)
    else:
        return 0
    return order.index(target) if target in order else len(order)


def _diatonic(chord: Chord, key: Key) -> bool:
    tones = {key.degree(chord.root + i) for i in _TEMPLATES[chord.quality][0]}
    scale = {key.degree(p) for p in key.scale}
    if tones <= scale:
        return True
    if key.mode == "minor" and key.degree(chord.root) in (2, 5):
        # melodic-minor IV and ii (ii7) with the raised sixth degree
        return tones <= scale | {_MINOR_RAISED_SIX}
    return False


def roman_numeral(chord: Chord, key: Key) -> str:
    """Roman numeral with figure, e.g. "V65", "ii°6", "V7/V", "bII6"."""
    figure = (_SEVENTH_FIG if chord.is_seventh else _TRIAD_FIG)[chord.inversion]
    degree = key.degree(chord.root)
    picardy = degree == 0 and chord.quality == "major"  # major tonic triad in minor: I
    if not picardy and not _diatonic(chord, key):
        applied = _applied(chord, key, figure)
        if applied is not None:
            return applied
    return _numeral(_NUMERAL[key.mode][degree], chord.quality) + figure


def _numeral(base: str, quality: str) -> str:
    prefix = base.rstrip("IV")
    letters = base[len(prefix) :]
    letters = letters if quality in _UPPER else letters.lower()
    return prefix + letters + _MARK.get(quality, "")


def _applied(chord: Chord, key: Key, figure: str) -> str | None:
    targets = _TONICIZABLE[key.mode]
    if chord.quality in ("major", "dominant7"):
        target = key.degree(chord.root - 7)
        numeral = "V"
    elif chord.quality in ("diminished", "diminished7", "half-diminished7"):
        target = key.degree(chord.root + 1)
        numeral = "vii" + _MARK[chord.quality]
    else:
        return None
    if target not in targets:
        return None
    return f"{numeral}{figure}/{targets[target]}"


def label_slice(s: Slice, key: Key) -> HarmonyLabel:
    """Label one slice. A slice with any off-grid note gets no label (`roman=None`)."""
    notes = tuple(sorted(s.notes.values(), key=lambda n: n.midi))
    off = tuple(n for n in notes if not n.on_12edo_grid)
    if not notes or off:
        return HarmonyLabel(s.time, notes, None, None, off)
    pcs = frozenset(n.midi % 12 for n in notes)
    chord = identify_chord(pcs, notes[0].midi % 12, key)
    roman = None if chord is None else roman_numeral(chord, key)
    return HarmonyLabel(s.time, notes, chord, roman)


def analyze_view(view: ScoreView, key: Key) -> list[HarmonyLabel]:
    """Label every slice of `view` (`view.slices`, all notes). Slices containing an off-grid
    note are not rounded into 12-EDO: they get `roman=None` and list the notes in `off_grid`.
    The caller must have checked the scope."""
    return [label_slice(s, key) for s in view.slices]


def check_tonal_scope(ir: MusicIR) -> None:
    """Raise `RulesetScopeError` unless `ir` is 12-EDO with no non-tonal style declared."""
    tk = tuning_key(ir.tuning)
    if tk != "edo12":
        raise RulesetScopeError(
            f"roman-numeral analysis is scoped to 12-EDO tonal music; the piece uses {tk}"
        )
    style = ir.meta.get("style")
    if not style_in_scope(style, COMMON_PRACTICE_STYLES):
        raise RulesetScopeError(
            f"roman-numeral analysis is scoped to styles {sorted(COMMON_PRACTICE_STYLES)}, "
            f"but the piece declares style {shorten(repr(style))}{style_scope_hint(style)}"
        )


def analyze_harmony(ir: MusicIR, key: str | None = None) -> list[dict[str, Any]]:
    """Roman-numeral labels for every onset of a tonal 12-EDO piece.

    `key` defaults to `meta.key`. Raises `RulesetScopeError` outside scope and `TheoryError`
    when no key is given.
    """
    check_tonal_scope(ir)
    raw = key if key is not None else ir.meta.get("key")
    if raw is None:
        raise TheoryError("roman-numeral analysis needs a key: pass key= or set meta key")
    k = parse_key(raw)
    view = ScoreView(ir)
    view.require_reference()
    return [label.to_dict(k) for label in analyze_view(view, k)]

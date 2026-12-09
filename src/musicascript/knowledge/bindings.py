"""Resolution of profile bindings against the theory engine and the algorithm registry.

Rule ids are resolved against the registered theory rulesets (`musicascript.theory`).

Algorithm ids (`claim.algorithms`) resolve to one of two registries:

- **generator algorithms**, which generator modules declare with `register_algorithm`. No
  generator registers itself yet;
- **analysis tools**: the fixed table `ANALYSIS_TOOLS` below, naming existing public functions
  of `musicascript.theory` (isorhythm detection, modes, roman-numeral analysis, ...) and the
  scoped construction tools of `musicascript.theory.fugue` (answers, episodes, expositions,
  canons: 12-EDO and common-practice styles only, like the chorale rules they use). Each
  entry carries the same kind of scope as a ruleset (tunings / styles, `None` = any); the
  loader rejects a binding whose tool scope does not cover the profile's scope, exactly as for
  rules.

An `implemented` algorithm binding must name an id from either registry; use
`status: planned` for algorithms that do not exist yet.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from musicascript.theory import (
    COMMON_PRACTICE_STYLES,
    HINDUSTANI_STYLES,
    MEDIEVAL_STYLES,
    SERIAL_STYLES,
    Rule,
    Ruleset,
    analyze_harmony,
    forte_number,
    fugue,
    get_ruleset,
    hindustani,
    identify_chord,
    interval_class_vector,
    isorhythm_from_track,
    modes,
    normal_form,
    normalize_style,
    pitch_classes,
    prime_form,
    rhythm,
    roman_numeral,
    ruleset_names,
    serial,
)

_ALGORITHMS: set[str] = set()


def register_algorithm(algorithm_id: str) -> None:
    """Declare a generator algorithm id as implemented (called by generator modules)."""
    _ALGORITHMS.add(algorithm_id)


@dataclass(frozen=True)
class ToolRef:
    """An existing analysis function a profile claim may bind to, with its scope."""

    id: str
    func: Callable[..., Any]
    description: str
    tunings: frozenset[str] | None = None
    styles: frozenset[str] | None = None

    def __post_init__(self) -> None:
        # Same canonical tags as `Ruleset.styles`, so a profile tag is compared the same way
        # whether it is checked against a ruleset or an analysis tool.
        if self.styles is not None:
            object.__setattr__(self, "styles", frozenset(normalize_style(t) for t in self.styles))


_EDO12 = frozenset({"edo12"})
_SVARA12 = hindustani.SVARA_TUNINGS

ANALYSIS_TOOLS: dict[str, ToolRef] = {
    t.id: t
    for t in (
        ToolRef(
            "theory.posttonal.isorhythm_from_track",
            isorhythm_from_track,
            "talea/color detection on a Music IR track; any tuning, medieval styles only",
            styles=MEDIEVAL_STYLES,
        ),
        ToolRef(
            "theory.rhythm.detect_isorhythm",
            rhythm.detect_isorhythm,
            "talea/color detection on an explicit (pitch, duration) event list",
        ),
        ToolRef(
            "theory.rhythm.augment",
            rhythm.augment,
            "rhythmic augmentation of a duration list (talea restated in longer values)",
        ),
        ToolRef(
            "theory.rhythm.diminish",
            rhythm.diminish,
            "rhythmic diminution of a duration list (talea restated in shorter values)",
        ),
        ToolRef(
            "theory.modes.diatonic_mode",
            modes.diatonic_mode,
            "named diatonic rotation (dorian, phrygian, ...) in an EDO with a diatonic scale",
        ),
        ToolRef(
            "theory.modes.diatonic_mode_name",
            modes.diatonic_mode_name,
            "name of a 5L 2s scale rotation (EDO, ratio or cents scale)",
        ),
        ToolRef(
            "theory.modes.scale_from_ratios",
            modes.Scale.from_ratios,
            "scale from exact frequency ratios (e.g. Pythagorean 9/8 and 256/243 steps)",
        ),
        ToolRef(
            "theory.hindustani.check_raga_sequence",
            hindustani.check_raga_sequence,
            "rag grammar (aroh/avroh-constrained movement, foreign svaras) and vadi/samvadi "
            "emphasis statistics on a svara sequence; Hindustani styles only",
            styles=HINDUSTANI_STYLES,
        ),
        ToolRef(
            "theory.hindustani.raga_grammar_from_track",
            hindustani.raga_grammar_from_track,
            "rag grammar + emphasis statistics on a Music IR track; 12-step tunings "
            "(svara positions taken from the piece's own tuning), Hindustani styles only",
            tunings=_SVARA12,
            styles=HINDUSTANI_STYLES,
        ),
        ToolRef(
            "theory.hindustani.validate_tala_rhythm",
            hindustani.validate_tala_rhythm,
            "place a rhythm (durations in matras) on a tal cycle (tintal, ektal, jhaptal, "
            "rupak) and check cycle completion / landing on sam; Hindustani styles only",
            styles=HINDUSTANI_STYLES,
        ),
        ToolRef(
            "theory.hindustani.tala_check_track",
            hindustani.tala_check_track,
            "locate a Music IR track's onsets on a tal cycle (vibhag, tali/khali); "
            "Hindustani styles only",
            styles=HINDUSTANI_STYLES,
        ),
        # post-tonal / serial tools (issue #18). Set-class tools take integer pitch classes
        # with an explicit modulus, so they are tuning- and style-neutral; reading pitch
        # classes from a Music IR track needs 12-EDO; row tools are scoped to serial styles.
        ToolRef(
            "theory.pcset.prime_form",
            prime_form,
            "prime form of a pitch-class set (any modulus); style-neutral",
        ),
        ToolRef(
            "theory.pcset.normal_form",
            normal_form,
            "normal form of a pitch-class set (any modulus); style-neutral",
        ),
        ToolRef(
            "theory.pcset.interval_class_vector",
            interval_class_vector,
            "interval-class vector of a pitch-class set; style-neutral",
        ),
        ToolRef(
            "theory.pcset.forte_number",
            forte_number,
            "Forte set-class name of a 12-tone pitch-class set (e.g. 3-5 for (016))",
        ),
        ToolRef(
            "theory.posttonal.pitch_classes",
            pitch_classes,
            "12-EDO pitch classes of a Music IR track's notes (off-grid notes raise, never round)",
            tunings=_EDO12,
        ),
        ToolRef(
            "theory.modes.scale_edo",
            modes.Scale.edo,
            "scale from integer steps of n-EDO (e.g. octatonic or whole-tone collections)",
        ),
        ToolRef(
            "theory.serial.row_forms",
            serial.row_forms,
            "the 48 P/I/R/RI forms of a row; serial styles only",
            styles=SERIAL_STYLES,
        ),
        ToolRef(
            "theory.serial.row_matrix",
            serial.row_matrix,
            "twelve-tone matrix of a row; serial styles only",
            styles=SERIAL_STYLES,
        ),
        ToolRef(
            "theory.serial.identify_row_form",
            serial.identify_row_form,
            "labels of the row forms a pitch-class sequence states; serial styles only",
            styles=SERIAL_STYLES,
        ),
        ToolRef(
            "theory.harmony.analyze_harmony",
            analyze_harmony,
            "roman-numeral labels per onset; 12-EDO, common-practice styles only",
            tunings=_EDO12,
            styles=COMMON_PRACTICE_STYLES,
        ),
        ToolRef(
            "theory.harmony.identify_chord",
            identify_chord,
            "tertian chord quality/root/inversion from 12-tone pitch classes",
            tunings=_EDO12,
            styles=COMMON_PRACTICE_STYLES,
        ),
        ToolRef(
            "theory.harmony.roman_numeral",
            roman_numeral,
            "roman numeral of a chord in a major/minor key",
            tunings=_EDO12,
            styles=COMMON_PRACTICE_STYLES,
        ),
        ToolRef(
            "theory.fugue.answer",
            fugue.answer,
            "real or tonal answer of a fugue subject; 12-EDO, common-practice styles only",
            tunings=_EDO12,
            styles=COMMON_PRACTICE_STYLES,
        ),
        ToolRef(
            "theory.fugue.sequence",
            fugue.sequence,
            "diatonic sequence of a subject fragment (episode material); 12-EDO tonal only",
            tunings=_EDO12,
            styles=COMMON_PRACTICE_STYLES,
        ),
        ToolRef(
            "theory.fugue.exposition",
            fugue.exposition,
            "fugal exposition with countersubject search, free counterpoint and optional "
            "episode, validated by common_practice.chorale; 12-EDO, common-practice only",
            tunings=_EDO12,
            styles=COMMON_PRACTICE_STYLES,
        ),
        ToolRef(
            "theory.fugue.canon",
            fugue.canon,
            "strict canon (interval, lag, inversion, augmentation) found by bounded search; "
            "12-EDO, common-practice styles only",
            tunings=_EDO12,
            styles=COMMON_PRACTICE_STYLES,
        ),
        ToolRef(
            "theory.fugue.canon_from_leader",
            fugue.canon_from_leader,
            "strict canon of a given leader, validated by common_practice.chorale; 12-EDO, "
            "common-practice styles only",
            tunings=_EDO12,
            styles=COMMON_PRACTICE_STYLES,
        ),
    )
}


def known_algorithms() -> frozenset[str]:
    """Ids an `implemented` algorithm binding may name: generators and analysis tools."""
    return frozenset(_ALGORITHMS) | frozenset(ANALYSIS_TOOLS)


@dataclass(frozen=True)
class RuleRef:
    rule: Rule
    ruleset: Ruleset


def rule_index() -> dict[str, RuleRef]:
    """All theory rule ids currently registered, mapped to their rule and ruleset."""
    out: dict[str, RuleRef] = {}
    for name in ruleset_names():
        rs = get_ruleset(name)
        for r in rs.rules:
            out[r.id] = RuleRef(r, rs)
    return out

"""Music theory engine: switchable, scoped rulesets that validate Music IR.

Depends only on `musicascript.ir` and `musicascript.tuning` (never on `lang` or `runtime`).
See docs/THEORY_ENGINE.md.
"""

from musicascript.theory import fugue
from musicascript.theory.core import (
    RULE_KINDS,
    Location,
    Rule,
    RuleKind,
    Ruleset,
    RulesetScopeError,
    TheoryError,
    Violation,
    normalize_style,
    style_in_scope,
    style_tags,
)
from musicascript.theory.engine import check_scope, validate
from musicascript.theory.harmony import (
    COMMON_PRACTICE_STYLES,
    Chord,
    HarmonyLabel,
    Key,
    analyze_harmony,
    identify_chord,
    parse_key,
    roman_numeral,
)
from musicascript.theory.hindustani import HINDUSTANI_STYLES
from musicascript.theory.pcset import (
    FORTE_PRIME_FORMS,
    OffGridError,
    forte_number,
    forte_prime_form,
    interval_class_vector,
    normal_form,
    prime_form,
)
from musicascript.theory.posttonal import (
    MEDIEVAL_STYLES,
    SERIAL_STYLES,
    isorhythm_from_track,
    pitch_classes,
)
from musicascript.theory.rulesets import get as get_ruleset
from musicascript.theory.rulesets import names as ruleset_names
from musicascript.theory.view import NoteView, ScoreView, Slice, tuning_key

__all__ = [
    "COMMON_PRACTICE_STYLES",
    "Chord",
    "FORTE_PRIME_FORMS",
    "HINDUSTANI_STYLES",
    "HarmonyLabel",
    "Key",
    "Location",
    "MEDIEVAL_STYLES",
    "NoteView",
    "OffGridError",
    "RULE_KINDS",
    "Rule",
    "RuleKind",
    "Ruleset",
    "RulesetScopeError",
    "SERIAL_STYLES",
    "ScoreView",
    "Slice",
    "TheoryError",
    "Violation",
    "analyze_harmony",
    "check_scope",
    "forte_number",
    "forte_prime_form",
    "fugue",
    "get_ruleset",
    "identify_chord",
    "interval_class_vector",
    "isorhythm_from_track",
    "normal_form",
    "normalize_style",
    "parse_key",
    "pitch_classes",
    "prime_form",
    "roman_numeral",
    "ruleset_names",
    "style_in_scope",
    "style_tags",
    "tuning_key",
    "validate",
]

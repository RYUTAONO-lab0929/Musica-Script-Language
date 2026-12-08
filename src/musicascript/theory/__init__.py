"""Music theory engine: switchable, scoped rulesets that validate Music IR.

Depends only on `musicascript.ir` and `musicascript.tuning` (never on `lang` or `runtime`).
See docs/THEORY_ENGINE.md.
"""

from musicascript.theory.core import (
    RULE_KINDS,
    Location,
    Rule,
    RuleKind,
    Ruleset,
    RulesetScopeError,
    TheoryError,
    Violation,
)
from musicascript.theory.engine import check_scope, validate
from musicascript.theory.rulesets import get as get_ruleset
from musicascript.theory.rulesets import names as ruleset_names
from musicascript.theory.view import NoteView, ScoreView, Slice, tuning_key

__all__ = [
    "RULE_KINDS",
    "Location",
    "NoteView",
    "Rule",
    "RuleKind",
    "Ruleset",
    "RulesetScopeError",
    "ScoreView",
    "Slice",
    "TheoryError",
    "Violation",
    "check_scope",
    "get_ruleset",
    "ruleset_names",
    "tuning_key",
    "validate",
]

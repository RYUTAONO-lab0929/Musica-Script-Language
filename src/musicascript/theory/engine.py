"""Apply a ruleset to a Music IR and produce a JSON-serialisable report."""

from __future__ import annotations

from typing import Any

from musicascript.echo import shorten
from musicascript.ir.models import MusicIR
from musicascript.theory import rulesets
from musicascript.theory.core import (
    RULE_KINDS,
    Ruleset,
    RulesetScopeError,
    Violation,
    is_allowed,
    parse_allow,
    rule_applies,
    style_in_scope,
    style_scope_hint,
)
from musicascript.theory.view import GRID_TOLERANCE_CENTS, ScoreView, tuning_key

REPORT_VERSION = "0.1.0"


def check_scope(ir: MusicIR, ruleset: Ruleset) -> None:
    """Raise `RulesetScopeError` if `ruleset` must not be applied to `ir`."""
    key = tuning_key(ir.tuning)
    if ruleset.tunings is not None and key not in ruleset.tunings:
        raise RulesetScopeError(
            f"ruleset {ruleset.name!r} is scoped to tunings {sorted(ruleset.tunings)}, "
            f"but the piece uses {key}; choose a ruleset declared for this tuning"
        )
    style = ir.meta.get("style")
    if ruleset.styles is not None and not style_in_scope(style, ruleset.styles):
        raise RulesetScopeError(
            f"ruleset {ruleset.name!r} is scoped to styles {sorted(ruleset.styles)}, "
            f"but the piece declares style {shorten(repr(style))}{style_scope_hint(style)}"
        )


def validate(ir: MusicIR, ruleset: str | Ruleset) -> dict[str, Any]:
    """Validate `ir` against `ruleset` (name or object). Raises on scope mismatch.

    The report's `passed` is True iff there is no hard violation that was not intentionally
    excepted via `meta { allow: "rule.id,..." }`.
    """
    rs = rulesets.get(ruleset) if isinstance(ruleset, str) else ruleset
    check_scope(ir, rs)
    view = ScoreView(ir)
    allow = parse_allow(ir.meta.get("allow"))
    style = ir.meta.get("style")
    found: list[Violation] = []
    for rule in rs.rules:
        if not rule_applies(rule, style):
            continue  # the rule's own scope tags exclude this piece's declared style
        for v in rule.check(view):
            if is_allowed(v.rule, allow):
                v = Violation(
                    v.rule, v.kind, v.location, v.reason, v.fix_candidates, v.related, True
                )
            found.append(v)
    found.sort(key=lambda v: (v.location.time, v.location.track, v.rule))
    counts: dict[str, int] = {k: 0 for k in RULE_KINDS}
    counts["excepted"] = 0
    for v in found:
        counts["excepted" if v.excepted else v.kind] += 1
    not_analysed = _not_analysed(view) if rs.uses_12edo else []
    counts["not_analysed"] = len(not_analysed)
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "piece": ir.title,
        "ruleset": rs.name,
        "scope": rs.scope_dict(),
        "tuning": tuning_key(ir.tuning),
        "passed": counts["hard"] == 0,
        "counts": counts,
        "rules": [
            {
                "id": r.id,
                "kind": r.kind,
                "description": r.description,
                "scope": sorted(r.scope),
                "applied": rule_applies(r, style),
            }
            for r in rs.rules
        ],
        "allow": sorted(allow),
        "violations": [v.to_dict() for v in found],
        "not_analysed": not_analysed,
    }
    if rs.uses_12edo and view.reference_problem is not None:
        # only present when there is something to say, so existing reports are unchanged
        report["diagnostics"] = [{"severity": "info", "reason": view.reference_problem}]
    return report


def _not_analysed(view: ScoreView) -> list[dict[str, Any]]:
    """Info entries for notes a 12-EDO ruleset skipped because they are off the grid."""
    return [
        {
            "severity": "info",
            "location": n.location().to_dict(),
            "freq": round(n.freq, 4),
            "cents_from_12edo": round(n.cents, 2),
            "reason": (
                f"{n.freq:.2f} Hz is {n.cents:+.1f} cents from the nearest 12-EDO step "
                f"(tolerance {GRID_TOLERANCE_CENTS:g}); not analysed by this 12-EDO ruleset"
            ),
        }
        for n in view.off_grid_notes()
    ]

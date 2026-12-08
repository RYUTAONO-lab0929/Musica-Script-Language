"""Resolution of profile bindings against the theory engine and the algorithm registry.

Rule ids are resolved against the registered theory rulesets (`musicascript.theory`).
Generator algorithm ids are resolved against `ALGORITHMS`, which generator modules populate
with `register_algorithm`. No generator registers itself yet, so an `implemented` algorithm
binding cannot validate today; use `status: planned` for algorithms that do not exist yet.
"""

from __future__ import annotations

from dataclasses import dataclass

from musicascript.theory import Rule, Ruleset, get_ruleset, ruleset_names

_ALGORITHMS: set[str] = set()


def register_algorithm(algorithm_id: str) -> None:
    """Declare a generator algorithm id as implemented (called by generator modules)."""
    _ALGORITHMS.add(algorithm_id)


def known_algorithms() -> frozenset[str]:
    return frozenset(_ALGORITHMS)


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

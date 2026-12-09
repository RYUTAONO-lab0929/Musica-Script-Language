"""Rule model for the theory engine: rules, violations, rulesets and scope.

A *rule* checks a `ScoreView` and returns `Violation`s. Rules are grouped into *rulesets*
that declare their scope (which tunings and which style tags they are valid for). The engine
refuses to apply a ruleset outside its declared scope instead of producing misleading
reports (e.g. common-practice voice-leading rules on a 19-EDO piece).

Rule kinds (PRODUCT_SPEC §D):
- hard: a violation fails validation unless intentionally excepted.
- soft: a warning; never fails validation.
- statistical: a tendency measured over the piece (informational).
- aesthetic: a preference (informational).
Intentional exceptions are declared in the piece (`meta { allow: "rule.id,..." }`) and turn
matching violations into `excepted` entries.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeGuard

if TYPE_CHECKING:
    from musicascript.theory.view import ScoreView

RuleKind = Literal["hard", "soft", "statistical", "aesthetic"]
RULE_KINDS: tuple[RuleKind, ...] = ("hard", "soft", "statistical", "aesthetic")
_SEVERITY: dict[str, str] = {
    "hard": "error",
    "soft": "warning",
    "statistical": "info",
    "aesthetic": "info",
}


class TheoryError(ValueError):
    """Base error of the theory engine (unknown ruleset, bad configuration)."""


class RulesetScopeError(TheoryError):
    """The ruleset's declared scope does not cover this piece; it must not be applied."""


@dataclass(frozen=True)
class Location:
    track: str
    event_index: int  # index into the IR track's `events` list
    time: float  # seconds
    beat: float | None = None
    line: int | None = None  # source line (from NoteEvent.source), None if unknown

    def to_dict(self) -> dict[str, Any]:
        return {
            "track": self.track,
            "event_index": self.event_index,
            "time": round(self.time, 6),
            "beat": self.beat,
            "line": self.line,
        }


@dataclass(frozen=True)
class Violation:
    rule: str
    kind: RuleKind
    location: Location
    reason: str
    fix_candidates: tuple[str, ...] = ()
    related: tuple[Location, ...] = ()  # other events involved (e.g. the second voice)
    excepted: bool = False

    @property
    def severity(self) -> str:
        return "excepted" if self.excepted else _SEVERITY[self.kind]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "kind": self.kind,
            "severity": self.severity,
            "excepted": self.excepted,
            "location": self.location.to_dict(),
            "related": [r.to_dict() for r in self.related],
            "reason": self.reason,
            "fix_candidates": list(self.fix_candidates),
        }


@dataclass(frozen=True)
class Rule:
    id: str
    ruleset: str
    kind: RuleKind
    description: str
    check: Callable[[ScoreView], list[Violation]]
    scope: frozenset[str] = frozenset()  # style/period tags; empty = inherits ruleset scope

    def __post_init__(self) -> None:
        object.__setattr__(self, "scope", frozenset(normalize_style(t) for t in self.scope))
        if self.kind not in RULE_KINDS:
            raise TheoryError(f"rule {self.id}: unknown kind {self.kind!r}")
        if not self.id.startswith(self.ruleset + "."):
            raise TheoryError(f"rule id {self.id!r} must be namespaced by ruleset {self.ruleset!r}")


@dataclass(frozen=True)
class Ruleset:
    """A named, scoped collection of rules.

    `tunings`: tuning keys the ruleset is valid for (see `tuning_key`), None = any tuning.
    `styles`: style/period tags it is valid for, None = any style. A piece's `meta.style`
    must be one of these tags when both are set.
    `uses_12edo`: the rules read the derived nearest-12-EDO MIDI numbers. Such a ruleset must
    restrict `tunings` to {"edo12"}; this is checked at construction.
    """

    name: str
    description: str
    rules: tuple[Rule, ...]
    tunings: frozenset[str] | None = None
    styles: frozenset[str] | None = None
    uses_12edo: bool = False
    notes: tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        if self.styles is not None:
            object.__setattr__(self, "styles", frozenset(normalize_style(t) for t in self.styles))
        if self.uses_12edo and self.tunings != frozenset({"edo12"}):
            raise TheoryError(f"ruleset {self.name}: 12-EDO derived rules need tunings={{edo12}}")
        for r in self.rules:
            if r.ruleset != self.name:
                raise TheoryError(f"rule {r.id} belongs to {r.ruleset}, not {self.name}")

    def scope_dict(self) -> dict[str, Any]:
        return {
            "tunings": sorted(self.tunings) if self.tunings is not None else "any",
            "styles": sorted(self.styles) if self.styles is not None else "any",
            "uses_12edo": self.uses_12edo,
        }


def normalize_style(tag: object) -> str:
    """Canonical form of one style tag: lower case, runs of spaces, `-` and `_` folded to a
    single `_` ("Common Practice", "common-practice", "COMMON__PRACTICE" -> "common_practice").
    """
    return "_".join(str(tag).strip().lower().replace("-", " ").replace("_", " ").split())


def style_tags(style: object) -> frozenset[str] | None:
    """The normalised tags of a declared style (`meta.style` or a `style=` argument).

    `None` = no style declared. A string is one tag; a list/tuple/set declares several tags
    (`["Baroque", "common practice"]`). An empty list yields the empty set: it declares a
    style without naming one, which no scoped ruleset or tool covers (see `style_in_scope`).
    """
    if style is None:
        return None
    if isinstance(style, list | tuple | set | frozenset):
        return frozenset(normalize_style(t) for t in style)
    return frozenset({normalize_style(style)})


def style_in_scope(style: object, scope: frozenset[str]) -> bool:
    """True if no style is declared, or every declared tag is in `scope`.

    Every tag must be covered (not just one): a piece declared `["baroque", "serial"]` is
    outside a common-practice scope, because applying it would ignore the serial part of the
    declaration. This is the same subset rule the knowledge loader applies to profiles.
    """
    tags = style_tags(style)
    return tags is None or (bool(tags) and tags <= scope)


def style_scope_hint(style: object) -> str:
    """Extra advice for a refusal caused by `style` (empty list declarations)."""
    if style_tags(style) == frozenset():
        return (
            "; the style is an empty list, which names no tag. Name at least one, "
            'e.g. style: "baroque" or style: ["baroque", "classical"]'
        )
    return ""


def rule_applies(rule: Rule, style: object) -> bool:
    """False if the rule declares its own style scope and the piece's style is outside it."""
    if not rule.scope:
        return True
    return style_in_scope(style, rule.scope)


def severity_of(kind: RuleKind) -> str:
    return _SEVERITY[kind]


def is_range_pair(value: object) -> TypeGuard[list[float]]:
    """True for a meta `[low, high]` of two numbers (IR meta lists may also hold strings)."""
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(x, int | float) and not isinstance(x, bool) for x in value)
    )


def parse_allow(value: object) -> frozenset[str]:
    """Parse `meta.allow` ("a.b, c.*") into a set of rule ids / `prefix.*` patterns."""
    if not isinstance(value, str):
        return frozenset()
    return frozenset(p.strip() for p in value.split(",") if p.strip())


def is_allowed(rule_id: str, allow: frozenset[str]) -> bool:
    if rule_id in allow:
        return True
    return any(p.endswith(".*") and rule_id.startswith(p[:-1]) for p in allow)

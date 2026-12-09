"""Ruleset registry. Rulesets are selected by name (e.g. `musica validate --ruleset NAME`)."""

from __future__ import annotations

from musicascript.echo import shorten
from musicascript.theory.core import Ruleset, TheoryError
from musicascript.theory.rulesets import chorale, common_practice, generic, serial

_REGISTRY: dict[str, Ruleset] = {}


def register(ruleset: Ruleset) -> None:
    if ruleset.name in _REGISTRY:
        raise TheoryError(f"ruleset {ruleset.name!r} is already registered")
    _REGISTRY[ruleset.name] = ruleset


def get(name: str) -> Ruleset:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise TheoryError(
            f"unknown ruleset {shorten(repr(name))}; available: {', '.join(names())}"
        ) from None


def names() -> list[str]:
    return sorted(_REGISTRY)


for _rs in (generic.RULESET, common_practice.RULESET, chorale.RULESET, serial.RULESET):
    register(_rs)

__all__ = ["get", "names", "register"]

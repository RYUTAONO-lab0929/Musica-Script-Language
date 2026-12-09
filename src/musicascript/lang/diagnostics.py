"""Structured diagnostics returned to humans and to AI agents."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Literal

Severity = Literal["error", "warning", "info"]

# #103: user-written names (and other user text) echoed in a message are shortened so that a
# diagnostic stays small however long the name is. Names up to SHOWN_NAME_LEN characters
# (the section/part name limit of MS209) are echoed unchanged.
SHOWN_NAME_LEN = 64
_SHORT_HEAD = 40  # characters kept from a longer name
SHOWN_LIST_LEN = 16  # names listed in a hint such as "sections: a, b, ..."


def shorten(text: str) -> str:
    """`text` itself if it has at most SHOWN_NAME_LEN characters, else its first 40
    characters followed by `... (<length> chars)`, e.g. `SSSS... (100000 chars)`."""
    if len(text) <= SHOWN_NAME_LEN:
        return text
    return f"{text[:_SHORT_HEAD]}... ({len(text)} chars)"


def shorten_list(names: Iterable[str]) -> str:
    """Comma-separated `names`, each shortened; past SHOWN_LIST_LEN names the rest are
    counted (`, ... (n more)`). An empty input gives an empty string."""
    items = list(names)
    shown = ", ".join(shorten(n) for n in items[:SHOWN_LIST_LEN])
    if len(items) > SHOWN_LIST_LEN:
        shown += f", ... ({len(items) - SHOWN_LIST_LEN} more)"
    return shown


@dataclass(frozen=True)
class Diagnostic:
    code: str  # stable machine id, e.g. "MS101"
    severity: Severity
    message: str
    line: int = 0
    column: int = 0
    hint: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    def format(self, filename: str = "<source>") -> str:
        loc = f"{filename}:{self.line}:{self.column}" if self.line else filename
        s = f"{loc}: {self.severity} {self.code}: {self.message}"
        if self.hint:
            s += f"\n  hint: {self.hint}"
        return s


class MusicaError(Exception):
    """Raised when compilation cannot continue. Carries all diagnostics collected so far."""

    def __init__(self, diagnostics: list[Diagnostic]):
        self.diagnostics = diagnostics
        super().__init__("\n".join(d.format() for d in diagnostics))

"""Structured diagnostics returned to humans and to AI agents."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

# #103: user text echoed in a message is shortened and its control characters escaped. The
# helpers live in `musicascript.echo` because the IR validators use them too (#108).
from ..echo import SHOWN_LIST_LEN, SHOWN_NAME_LEN, shorten, shorten_list

Severity = Literal["error", "warning", "info"]

__all__ = [
    "SHOWN_LIST_LEN",
    "SHOWN_NAME_LEN",
    "Diagnostic",
    "MusicaError",
    "Severity",
    "shorten",
    "shorten_list",
]


@dataclass(frozen=True)
class Diagnostic:
    code: str  # stable machine id, e.g. "MS100"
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

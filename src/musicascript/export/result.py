"""Per-format export outcome, collected into the provenance report."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Status = Literal["written", "skipped", "failed"]


@dataclass
class FormatResult:
    """What one exporter did. `files` are names relative to the output directory."""

    format: str
    status: Status
    files: list[str] = field(default_factory=list)
    reason: str | None = None  # why it was skipped / failed
    warnings: list[str] = field(default_factory=list)  # what could not be represented exactly
    details: dict[str, Any] = field(default_factory=dict)  # measured figures

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "status": self.status,
            "files": list(self.files),
            "reason": self.reason,
            "warnings": list(self.warnings),
            "details": dict(self.details),
        }


class ExportError(Exception):
    """Invalid export request (unknown format, unusable output directory)."""

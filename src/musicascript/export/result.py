"""Per-format export outcome, collected into the provenance report."""

from __future__ import annotations

import contextlib
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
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


def safe_write(path: Path, data: bytes) -> None:
    """Write `data` to `path` atomically without following a symlink at `path`.

    The bytes go to a temporary file in the same directory, which then replaces the target
    with `os.replace` (that replaces a directory entry; it never writes through a link).
    Existing symlinks and non-regular files are refused rather than replaced.
    """
    if path.is_symlink():
        raise ExportError(f"refusing to write {path.name}: it is a symbolic link")
    if path.exists() and not path.is_file():
        raise ExportError(f"refusing to write {path.name}: it exists and is not a regular file")
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    except OSError as e:
        raise ExportError(f"cannot write {path.name}: {e.strerror}") from e
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except OSError as e:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise ExportError(f"cannot write {path.name}: {e.strerror}") from e

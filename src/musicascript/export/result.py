"""Per-format export outcome, collected into the provenance report."""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Literal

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


def _create_temp(path: Path) -> tuple[int, Path]:
    """Create a new, empty temporary file next to `path` and open it for writing.

    It is opened with mode 0o666, so the kernel applies the process umask exactly as it does
    for any ordinarily created file (`tempfile.mkstemp` would force 0o600). `O_EXCL` makes
    the creation fail rather than reuse or follow an existing entry of the same name.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for _ in range(100):
        tmp = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
        try:
            return os.open(tmp, flags, 0o666), tmp
        except FileExistsError:
            continue
    raise FileExistsError(errno.EEXIST, "no free temporary file name")


def make_parent_dirs(path: Path) -> None:
    """Create the missing folders above the output file `path` (#245), the way `render -o`
    always has. Only the folders named in `path` itself are created; the file is then written
    with `safe_write` / `safe_write_with`, which refuse a symlink at `path`."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ExportError(f"cannot create the folder for {path.name}: {e.strerror}") from e


def safe_write_file(path: Path, data: bytes) -> None:
    """`safe_write` into a file whose missing parent folders are created first (#245): the
    one way every CLI output flag writes a single file."""
    make_parent_dirs(path)
    safe_write(path, data)


def safe_write(path: Path, data: bytes) -> None:
    """Write `data` to `path` atomically without following a symlink at `path`
    (see `safe_write_with`)."""
    safe_write_with(path, lambda f: f.write(data))


def safe_write_with(path: Path, write: Callable[[BinaryIO], object]) -> None:
    """Call `write` with a binary file and move what it wrote to `path` atomically, without
    following a symlink at `path` (#187: renderer stems use this to stream a WAV).

    The bytes go to a temporary file in the same directory, which then replaces the target
    with `os.replace` (that replaces a directory entry; it never writes through a link).
    Existing symlinks and non-regular files are refused rather than replaced.

    Permissions: a new file gets 0o666 minus the umask, like any file the user creates; a
    file that is overwritten keeps its own read/write/execute bits (`& 0o777`). Its setuid,
    setgid and sticky bits are not copied: the new content is not the file they were set on.

    The temporary file is removed on any failure, including an interrupt (`KeyboardInterrupt`,
    `SystemExit`), which is then re-raised unchanged; only an `OSError` becomes `ExportError`.
    """
    if path.is_symlink():
        raise ExportError(f"refusing to write {path.name}: it is a symbolic link")
    if path.exists() and not path.is_file():
        raise ExportError(f"refusing to write {path.name}: it exists and is not a regular file")
    try:
        old_mode = path.stat().st_mode & 0o777 if path.exists() else None
        fd, tmp = _create_temp(path)
    except OSError as e:
        raise ExportError(f"cannot write {path.name}: {e.strerror}") from e
    try:
        with os.fdopen(fd, "wb") as f:
            if old_mode is not None:
                if hasattr(os, "fchmod"):
                    os.fchmod(f.fileno(), old_mode)
                else:  # pragma: no cover - Windows: only the read-only bit exists
                    os.chmod(tmp, old_mode)
            write(f)
        os.replace(tmp, path)
    except BaseException as e:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        if isinstance(e, OSError):
            raise ExportError(f"cannot write {path.name}: {e.strerror}") from e
        raise

"""Writing an Obsidian vault safely (#158).

Rules (docs/OBSIDIAN.md):

- A note is (re)written only if it does not exist yet, or its front matter has the line
  `generated: true`. Any other file is the user's and is never touched.
- A note whose bytes would not change is not rewritten (re-running is byte-identical).
- Nothing is written through a symlink, and nothing outside the vault.
- `prune` removes generated notes that are no longer produced, only inside the scopes the
  caller manages in this run, never in `メモ/`.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

MEMO_DIR = "メモ"
MAX_NOTE_BYTES = 4 * 1024 * 1024
_GENERATED_RE = re.compile(r"^generated:[ \t]*true[ \t]*$", re.MULTILINE)
_CLOSER_RE = re.compile(r"^---[ \t]*$", re.MULTILINE)
_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):[ \t]*(.*?)[ \t]*$")


class VaultError(ValueError):
    """The vault cannot be written safely."""


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def front_matter(text: str) -> str | None:
    """The YAML front matter block (without the `---` lines), or None.

    The block opens with a first line that is exactly `---` and closes at the next line that
    is `---` (trailing spaces allowed); `----` or `--- x` do not close it.
    """
    if not text.startswith("---\n"):
        return None
    m = _CLOSER_RE.search(text, 4)
    if m is None:
        return None
    return text[4 : m.start()]


def is_generated(text: str) -> bool:
    fm = front_matter(text)
    return fm is not None and _GENERATED_RE.search(fm) is not None


def front_matter_fields(text: str) -> dict[str, Any]:
    """Top-level `key: value` pairs; JSON-quoted values are decoded, others kept as text."""
    fm = front_matter(text)
    out: dict[str, Any] = {}
    for line in (fm or "").splitlines():
        m = _KEY_RE.match(line)
        if not m:
            continue
        raw = m.group(2)
        try:
            out[m.group(1)] = json.loads(raw)
        except ValueError:
            out[m.group(1)] = raw
    return out


def read_note(path: Path) -> str | None:
    """Text of a regular, non-symlink note file, or None if it cannot be read as one."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as fh:
            raw = fh.read(MAX_NOTE_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_NOTE_BYTES:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


@dataclass
class WriteReport:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)  # user-owned file at a generated name
    pruned: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)  # generated, no longer produced, not pruned
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            k: len(getattr(self, k))
            for k in ("created", "updated", "unchanged", "kept", "pruned", "stale")
        }
        d["kept_notes"] = sorted(self.kept)
        d["stale_notes"] = sorted(self.stale)
        d["errors"] = list(self.errors)
        d["warnings"] = list(self.warnings)
        return d


class VaultWriter:
    """Writes notes under one vault root; relative POSIX paths only."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _resolve(self, rel: str, *, starter: bool = False) -> Path:
        """The path for `rel`. Refuses `メモ/` (except for the starter note), hidden
        top-level folders, `.`/`..` segments and any symlink on the way."""
        p = PurePosixPath(nfc(rel))
        if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
            raise VaultError(f"not a relative note path: {rel}")
        top = p.parts[0]
        if top.startswith(".") or (top == MEMO_DIR and not starter):
            raise VaultError(f"{rel}: {top}/ belongs to the user; not written")
        cur = self.root
        for part in p.parts:
            cur = cur / part
            if cur.is_symlink():
                raise VaultError(f"{rel}: a symlink is in the way; not written")
        return cur

    def write(self, rel: str, text: str, report: WriteReport) -> None:
        try:
            path = self._resolve(rel)
            if path.exists():
                old = read_note(path)
                if old is None or not is_generated(old):
                    report.kept.append(rel)
                    return
                if old == text:
                    report.unchanged.append(rel)
                else:
                    _write_atomic(path, text)
                    report.updated.append(rel)
                _match_case(path)
            else:
                _write_atomic(path, text)
                report.created.append(rel)
        except VaultError as e:
            report.errors.append(str(e))
        except OSError as e:
            report.errors.append(f"{rel}: {e.strerror or type(e).__name__}")

    def write_once(self, rel: str, text: str, report: WriteReport) -> None:
        """Create a user-owned starter note only if its folder does not exist yet."""
        try:
            path = self._resolve(rel, starter=True)
            if path.parent.exists():
                return
            _write_atomic(path, text)
            report.created.append(rel)
        except VaultError as e:
            report.errors.append(str(e))
        except OSError as e:
            report.errors.append(f"{rel}: {e.strerror or type(e).__name__}")

    def generated_notes(self, scopes: Iterable[str]) -> Iterator[tuple[str, str]]:
        """(relative path, text) of every generated note under the given scopes.

        A scope is a top-level folder or a single top-level file. `メモ/`, hidden folders
        (`.obsidian`, `.trash`) and symlinks are never visited.
        """
        for scope in scopes:
            if scope == MEMO_DIR or scope.startswith("."):
                continue
            top = self.root / scope
            if top.is_symlink():
                continue
            if top.is_file():
                yield from self._generated(top)
                continue
            if not top.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if not d.startswith(".") and not Path(dirpath, d).is_symlink()
                )
                for fn in sorted(filenames):
                    if fn.endswith(".md"):
                        yield from self._generated(Path(dirpath, fn))

    def _generated(self, path: Path) -> Iterator[tuple[str, str]]:
        text = read_note(path)
        if text is not None and is_generated(text):
            yield nfc(path.relative_to(self.root).as_posix()), text

    def prune(
        self, scopes: Iterable[str], produced: set[str], report: WriteReport, *, delete: bool
    ) -> None:
        """Report (or with `delete`, remove) generated notes in `scopes` not in `produced`."""
        # On a case-insensitive file system (APFS, NTFS) the note written as `Foo.md` may
        # still be the directory entry `foo.md`: a case-only match is kept when both names
        # are the same file. On a case-sensitive one they are two files and the other is
        # stale.
        exact = {nfc(p) for p in produced}
        folded = {p.casefold(): p for p in exact}
        for rel, _ in list(self.generated_notes(scopes)):
            if rel in exact or self._same_file(rel, folded.get(rel.casefold())):
                continue
            if not delete:
                report.stale.append(rel)
                continue
            path = self.root / rel
            try:
                path.unlink()
                report.pruned.append(rel)
                self._remove_empty_parents(path.parent)
            except OSError as e:
                report.errors.append(f"{rel}: {e.strerror or type(e).__name__}")

    def _same_file(self, a: str, b: str | None) -> bool:
        if b is None:
            return False
        try:
            return os.path.samefile(self.root / a, self.root / b)
        except OSError:
            return False

    def _remove_empty_parents(self, d: Path) -> None:
        # stop below the top-level folder (e.g. 作曲家/) so the vault layout stays
        while d.parent != self.root and d != self.root:
            try:
                d.rmdir()
            except OSError:
                return
            d = d.parent


def _match_case(path: Path) -> None:
    """On a case-insensitive file system, give an existing file the name's exact case."""
    try:
        names = os.listdir(path.parent)
    except OSError:
        return
    if path.name in names:
        return
    want = nfc(path.name).casefold()
    for n in names:
        if nfc(n).casefold() == want:
            tmp = path.with_name(f".{n}.case.tmp")
            os.rename(path.parent / n, tmp)  # two steps: some file systems ignore a
            os.rename(tmp, path)  # rename that only changes case
            return


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)  # mkstemp creates 0600; notes are ordinary documents
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise

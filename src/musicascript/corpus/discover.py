"""Find the pieces of one dataset directory, without reading file contents (except DCML metadata).

A *candidate* is the unit of incremental work: one or more files that are parsed together and
share a fingerprint. Two layouts are recognised:

- **DCML** (a `metadata.tsv` with `piece` and `rel_path` columns): one candidate per row; the
  score is `rel_path` (usually `MS3/<piece>.mscx`), with `harmonies/<piece>.harmonies.tsv` and
  `notes/<piece>.notes.tsv` as companions. Metadata comes from the TSV row.
- **Generic**: score files are grouped by directory and file stem, so `x.mscx`, `x.mxl` and
  `x.mscz` are one piece in several formats (the primary one is chosen by `FORMAT_PREFERENCE`).
  A harmony file (RomanText `*.rntxt` or When in Rome's `analysis*.txt`; Humdrum `*.hrm`)
  is attached to the score with the same stem, or to the only score in its directory;
  otherwise it is a piece on its own.

A DCML row whose score file does not exist is kept as a candidate with `skip_reason` set, so
the indexer records it as `skipped` ("score file not found"); unsafe paths are still dropped.

Hidden directories (`.git`, ...) and symlinks are skipped in both layouts (DCML paths from
the TSV are checked by `safe_file`), so nothing outside the dataset is read.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from musicascript.corpus.formats import (
    FORMAT_PREFERENCE,
    SCORE_EXTENSIONS,
    read_tsv,
)


@dataclass(frozen=True)
class FileRef:
    path: str  # relative to the dataset directory, POSIX
    role: str  # score | alt | harmony | notes
    format: str


@dataclass
class Candidate:
    relpath: str  # primary file, relative to the dataset directory
    format: str
    files: list[FileRef]
    layout: str  # dcml | generic
    context: str = ""  # extra fingerprint input (the DCML metadata row)
    metadata: dict[str, str] = field(default_factory=dict)
    skip_reason: str | None = None  # set: not parsed, recorded as `skipped` with this reason

    @property
    def formats(self) -> list[str]:
        return sorted({f.format for f in self.files if f.role in ("score", "alt")})


def _harmony_format(name: str) -> str | None:
    """Format of a harmony-only file (RomanText, Humdrum `.hrm`), else None."""
    low = name.lower()
    if low.endswith(".rntxt") or (low.startswith("analysis") and low.endswith(".txt")):
        return "rntxt"
    if low.endswith(".hrm"):
        return "kern"
    return None


def _walk(ds_dir: Path) -> list[str]:
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(ds_dir, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        base = Path(dirpath)
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            p = base / name
            if p.is_symlink() or not p.is_file():
                continue
            out.append(p.relative_to(ds_dir).as_posix())
    return out


def safe_file(ds_dir: Path, rel: str) -> bool:
    """True if `rel` is a regular file inside `ds_dir`, reached without any symlink or `..`."""
    pp = PurePosixPath(rel)
    if not rel or pp.is_absolute() or "\\" in rel or any(p in ("", ".", "..") for p in pp.parts):
        return False
    cur = ds_dir
    for part in pp.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    try:
        cur.resolve().relative_to(ds_dir.resolve())
    except (ValueError, OSError):
        return False
    return cur.is_file()


def _score_is_missing(ds_dir: Path, rel: str) -> bool:
    """True if `rel` is a well-formed relative path that simply does not exist in `ds_dir`.

    Unsafe paths (`..`, absolute, symlinked, not a regular file) are *not* "missing": they stay
    dropped, so nothing about them (not even a name) is recorded.
    """
    pp = PurePosixPath(rel)
    if not rel or pp.is_absolute() or "\\" in rel or any(p in ("", ".", "..") for p in pp.parts):
        return False
    cur = ds_dir
    for part in pp.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
        if not cur.exists():
            return True
    return False


def _dcml_candidates(ds_dir: Path) -> list[Candidate] | None:
    meta = ds_dir / "metadata.tsv"
    if not meta.is_file() or not safe_file(ds_dir, "metadata.tsv"):
        return None
    rows = read_tsv(meta)
    if not rows or "piece" not in rows[0] or "rel_path" not in rows[0]:
        return None
    out: list[Candidate] = []
    for row in rows:
        piece = (row.get("piece") or "").strip()
        rel = (row.get("rel_path") or "").strip()
        # `piece` names one file per companion directory: no separators, not "." or "..".
        # (Titles such as "Hast du denn, Jesu, dein..." are fine.)
        if not piece or not rel or "/" in piece or "\\" in piece or piece in (".", ".."):
            continue
        if not safe_file(ds_dir, rel):
            if _score_is_missing(ds_dir, rel):
                out.append(
                    Candidate(
                        relpath=rel,
                        format="unknown",
                        files=[],
                        layout="dcml",
                        context=json.dumps(row, sort_keys=True, ensure_ascii=False),
                        metadata=row,
                        skip_reason="score file not found",
                    )
                )
            continue
        fmt = SCORE_EXTENSIONS.get(PurePosixPath(rel).suffix.lower(), "")
        files = [FileRef(rel, "score", fmt or "unknown")]
        for sub, role, fmt2 in (
            ("harmonies", "harmony", "dcml-harmonies"),
            ("notes", "notes", "dcml-notes"),
        ):
            comp = f"{sub}/{piece}.{sub}.tsv"
            if safe_file(ds_dir, comp):
                files.append(FileRef(comp, role, fmt2))
        out.append(
            Candidate(
                relpath=rel,
                format=fmt or "unknown",
                files=files,
                layout="dcml",
                context=json.dumps(row, sort_keys=True, ensure_ascii=False),
                metadata=row,
            )
        )
    return sorted(out, key=lambda c: c.relpath)


def discover(ds_dir: Path) -> list[Candidate]:
    """All candidates of a dataset directory, sorted by primary path."""
    dcml = _dcml_candidates(ds_dir)
    if dcml is not None:
        return dcml
    groups: dict[tuple[str, str], dict[str, str]] = {}
    analyses: dict[str, list[tuple[str, str]]] = {}
    for rel in _walk(ds_dir):
        pp = PurePosixPath(rel)
        parent = pp.parent.as_posix()
        hfmt = _harmony_format(pp.name)
        if hfmt is not None:
            analyses.setdefault(parent, []).append((rel, hfmt))
            continue
        fmt = SCORE_EXTENSIONS.get(pp.suffix.lower())
        if fmt is None:
            continue
        groups.setdefault((parent, pp.stem), {}).setdefault(fmt, rel)
    out: list[Candidate] = []
    by_dir: dict[str, list[Candidate]] = {}
    for (parent, _stem), fmts in groups.items():
        primary = next(f for f in FORMAT_PREFERENCE if f in fmts)
        files = [FileRef(fmts[primary], "score", primary)]
        files += [
            FileRef(fmts[f], "alt", f) for f in FORMAT_PREFERENCE if f in fmts and f != primary
        ]
        cand = Candidate(fmts[primary], primary, files, "generic")
        out.append(cand)
        by_dir.setdefault(parent, []).append(cand)
    for parent, paths in analyses.items():
        scores = by_dir.get(parent, [])
        for rel, hfmt in sorted(paths):
            stem = PurePosixPath(rel).stem
            same_stem = [c for c in scores if PurePosixPath(c.relpath).stem == stem]
            target = same_stem[0] if same_stem else (scores[0] if len(scores) == 1 else None)
            if target is not None and not any(f.role == "harmony" for f in target.files):
                target.files.append(FileRef(rel, "harmony", hfmt))
            else:
                out.append(Candidate(rel, hfmt, [FileRef(rel, "score", hfmt)], "generic"))
    return sorted(out, key=lambda c: c.relpath)

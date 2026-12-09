"""Note data of a dossier's reference pieces, for the anti-copy check (#157).

Dossier items never hold notes (docs/REFERENCES.md). The check therefore re-reads the
underlying files, in memory only, and only where they are available:

- `corpus_piece`: through the corpus index (opened with `builder.open_index_readonly`,
  `mode=ro&immutable=1`) and the corpus parsers, under a corpora root the caller names. Pitch
  lines only: the parsers give no onsets, so these references have no rhythm metric.
- `user_file`: a file the caller supplies again, matched to the item by its sha256. MIDI
  gives pitches with onsets (ticks); scores give pitch lines; audio gives no note data.

Every other case is reported as *not checked* with a reason, never as passed. Reasons name
file names or ids only, never a directory.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from musicascript.references.anticopy import (
    MAX_LINE_NOTES,
    MAX_REF_LINES,
    NoteLine,
    ReferencePiece,
)
from musicascript.references.models import DatasetSource, Dossier, ReferenceItem

PIECE_KINDS = ("corpus_piece", "user_file")
MAX_PIECES = 50  # reference pieces read for one check
NOTE_ROLES = ("notes", "score", "alt")  # as in corpus.features.compute


def _not(item: ReferenceItem, reason: str) -> dict[str, str]:
    return {"item_id": item.id, "reason": reason}


def _lines_from_pitches(lines: dict[str, list[float]] | None) -> tuple[NoteLine, ...]:
    if not lines:
        return ()
    out = [
        NoteLine(tuple(seq[:MAX_LINE_NOTES])) for _, seq in sorted(lines.items()) if len(seq) >= 2
    ]
    return tuple(out[:MAX_REF_LINES])


# ----------------------------------------------------------------------- corpus
class _Corpus:
    def __init__(self, root: Path) -> None:
        from musicascript.corpus.schema import default_db_path
        from musicascript.references.builder import CorpusUnavailable, open_index_readonly

        self.root = root
        self.con: sqlite3.Connection | None = None
        self.error: str | None = None
        try:
            self.con = open_index_readonly(default_db_path(root))
        except CorpusUnavailable as e:
            self.error = str(e)
        except (OSError, sqlite3.Error) as e:
            self.error = f"corpus index cannot be opened ({type(e).__name__})"

    def close(self) -> None:
        if self.con is not None:
            self.con.close()

    def piece(self, item: ReferenceItem) -> tuple[ReferencePiece | None, dict[str, str] | None]:
        from musicascript.corpus.discover import safe_file
        from musicascript.corpus.formats import melodic_lines
        from musicascript.corpus.query import get_piece

        if self.con is None:
            return None, _not(item, self.error or "corpus index unavailable")
        src = item.source
        assert isinstance(src, DatasetSource) and src.path is not None
        key = item.features.get("piece_key")
        piece_key = key if isinstance(key, str) else f"{src.dataset}:{src.path}"
        try:
            row = get_piece(self.con, piece_key)
            ds = self.con.execute(
                "SELECT local_path FROM datasets WHERE name = ?", (src.dataset,)
            ).fetchone()
        except sqlite3.Error as e:
            return None, _not(item, f"corpus index query failed ({type(e).__name__})")
        if row is None or ds is None:
            return None, _not(item, "piece not in the corpus index")
        if row["dataset"] != src.dataset or row["path"] != src.path:
            return None, _not(item, "corpus index entry does not match the item's source")
        if "#" in str(row["path"]):
            return None, _not(item, "tune inside a multi-tune file: no note-level reader")
        try:
            from musicascript.corpus.manifest import safe_relpath

            ds_dir = self.root / safe_relpath(str(ds["local_path"]))
            files = [f for f in row["files"] if f.get("role") in NOTE_ROLES]
            for f in sorted(files, key=lambda f: NOTE_ROLES.index(f["role"])):
                if not safe_file(ds_dir, str(f["path"])):
                    continue
                lines = _lines_from_pitches(melodic_lines(ds_dir / f["path"], str(f["format"])))
                if lines:
                    return ReferencePiece(item.id, lines), None
        except Exception as e:  # noqa: BLE001 - a parser failure is reported, not raised
            return None, _not(item, f"cannot read the piece's notes ({type(e).__name__})")
        return None, _not(item, "no note data in the indexed files")


# --------------------------------------------------------------------- user files
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _user_piece(
    item: ReferenceItem, path: Path
) -> tuple[ReferencePiece | None, dict[str, str] | None]:
    from musicascript.corpus.formats import melodic_lines
    from musicascript.references.userfiles import file_kind, midi_note_lines

    name = path.name
    try:
        kind, fmt = file_kind(name)
        if kind == "audio":
            return None, _not(item, f"{name}: audio has no note data")
        if kind == "midi":
            raw = midi_note_lines(path.read_bytes())
            lines = tuple(
                NoteLine(
                    tuple(p for _, p in seq[:MAX_LINE_NOTES]),
                    tuple(float(t) for t, _ in seq[:MAX_LINE_NOTES]),
                )
                for _, seq in sorted(raw.items())
                if len(seq) >= 2
            )[:MAX_REF_LINES]
        else:
            lines = _lines_from_pitches(melodic_lines(path, fmt))
    except Exception as e:  # noqa: BLE001 - reported with the file name only
        return None, _not(item, f"{name}: cannot read notes ({type(e).__name__})")
    if not lines:
        return None, _not(item, f"{name}: no note data")
    return ReferencePiece(item.id, lines), None


def _hash_files(paths: Sequence[Path]) -> tuple[dict[str, Path], list[str]]:
    from musicascript.references.userfiles import (
        UserFileError,
        file_kind,
        is_regular_readable,
        size_limit,
    )

    by_hash: dict[str, Path] = {}
    problems: list[str] = []
    for p in paths:
        try:
            kind, _ = file_kind(p.name)
            if not is_regular_readable(p):
                raise UserFileError(f"{p.name}: not a readable regular file")
            if p.stat().st_size > size_limit(kind):
                raise UserFileError(f"{p.name}: too large")
            by_hash.setdefault(_sha256(p), p)
        except UserFileError as e:
            problems.append(str(e))
        except OSError as e:
            problems.append(f"{p.name}: cannot read ({e.strerror or type(e).__name__})")
    return by_hash, problems


# -------------------------------------------------------------------------- entry
def reference_pieces(
    dossier: Dossier,
    *,
    corpora_root: Path | None = None,
    user_files: Sequence[Path] = (),
) -> tuple[list[ReferencePiece], list[dict[str, str]], list[str]]:
    """(pieces with note data, pieces not checked with reasons, problems with given files).

    Only `corpus_piece` and `user_file` items are pieces; at most `MAX_PIECES` are read (the
    rest are reported as not checked)."""
    items = [it for it in dossier.items if it.kind in PIECE_KINDS]
    pieces: list[ReferencePiece] = []
    skipped: list[dict[str, str]] = []
    by_hash, problems = _hash_files(user_files)
    corpus: _Corpus | None = None
    try:
        for n, it in enumerate(items):
            if n >= MAX_PIECES:
                skipped.append(_not(it, f"more than {MAX_PIECES} reference pieces"))
                continue
            if it.kind == "corpus_piece":
                if corpora_root is None:
                    skipped.append(
                        _not(it, "no corpora root given (--corpora or MUSICASCRIPT_CORPORA_ROOT)")
                    )
                    continue
                if corpus is None:
                    corpus = _Corpus(corpora_root)
                piece, why = corpus.piece(it)
            else:
                path = by_hash.get(it.sha256 or "")
                if path is None:
                    src: Any = it.source
                    skipped.append(
                        _not(it, f"{src.filename}: file not supplied (pass --reference-file)")
                    )
                    continue
                piece, why = _user_piece(it, path)
            if piece is not None:
                pieces.append(piece)
            elif why is not None:
                skipped.append(why)
    finally:
        if corpus is not None:
            corpus.close()
    return pieces, skipped, problems

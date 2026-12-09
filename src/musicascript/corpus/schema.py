"""SQLite schema of the corpus index.

The database lives under the corpora root (`_index/corpus_index.sqlite3`), never in the repo.
Every path stored in it is relative to its dataset's directory; the root itself is not stored.

Tables:

- `meta`: schema version.
- `datasets`: one row per manifest source, with its licence flags. `non_commercial` and
  `share_alike` are 1/0, or NULL when the manifest states them in prose (see `licence_note`).
- `files`: every file a piece was read from, with size, mtime and sha256. This is what makes
  re-runs incremental: a file whose size and mtime are unchanged is not hashed again.
- `pieces`: one row per piece (or per tune, for multi-tune ABC files). `piece_key` is
  `"<dataset>:<relpath>"` (plus `#<n>` for a tune inside a file) and is stable across rebuilds.
  `fingerprint` covers the piece's files and the parser version; a piece is re-parsed only when
  it changes. `status` is `ok` or `error`; an error keeps its short message and no traceback.
- `features`: derived features (second pass), keyed by piece, with the fingerprint they were
  computed from, so they are recomputed only when the piece changes.
- `runs`: one row per `index` run with its counts; an interrupted run stays `running`/`interrupted`.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from pathlib import Path

SCHEMA_VERSION = 1
DB_FILENAME = "corpus_index.sqlite3"

DDL = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS datasets (
  name TEXT PRIMARY KEY,
  local_path TEXT NOT NULL,
  licence_name TEXT NOT NULL,
  licence_url TEXT NOT NULL,
  non_commercial INTEGER,
  share_alike INTEGER,
  licence_note TEXT NOT NULL DEFAULT '',
  composers TEXT NOT NULL DEFAULT '[]',
  url TEXT NOT NULL DEFAULT '',
  commit_id TEXT NOT NULL DEFAULT '',
  manifest_sha256 TEXT NOT NULL,
  in_manifest INTEGER NOT NULL DEFAULT 1,
  last_scan_completed TEXT
);
CREATE TABLE IF NOT EXISTS files (
  dataset TEXT NOT NULL,
  relpath TEXT NOT NULL,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  PRIMARY KEY (dataset, relpath)
);
CREATE TABLE IF NOT EXISTS pieces (
  id INTEGER PRIMARY KEY,
  piece_key TEXT NOT NULL UNIQUE,
  dataset TEXT NOT NULL,
  relpath TEXT NOT NULL,
  fragment TEXT NOT NULL DEFAULT '',
  files TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  composer TEXT,
  composer_norm TEXT NOT NULL DEFAULT '',
  title TEXT,
  form TEXT,
  format TEXT NOT NULL,
  formats TEXT NOT NULL DEFAULT '',
  key TEXT,
  key_source TEXT,
  key_signature INTEGER,
  meter TEXT,
  meters TEXT NOT NULL DEFAULT '',
  n_parts INTEGER,
  instruments TEXT NOT NULL DEFAULT '[]',
  n_measures INTEGER,
  length_qb REAL,
  n_notes INTEGER,
  has_harmony INTEGER NOT NULL DEFAULT 0,
  extra TEXT NOT NULL DEFAULT '{}',
  indexed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pieces_dataset ON pieces(dataset);
CREATE INDEX IF NOT EXISTS pieces_composer ON pieces(composer_norm);
CREATE INDEX IF NOT EXISTS pieces_key ON pieces(key);
CREATE TABLE IF NOT EXISTS features (
  piece_id INTEGER PRIMARY KEY REFERENCES pieces(id) ON DELETE CASCADE,
  fingerprint TEXT NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  data TEXT NOT NULL DEFAULT '{}',
  computed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,
  sources TEXT NOT NULL DEFAULT '',
  piece_limit INTEGER,
  counts TEXT NOT NULL DEFAULT '{}'
);
"""


class SchemaError(RuntimeError):
    """The database was written by an incompatible schema version."""


class IndexBusyError(SchemaError):
    """A read-only open found `-wal`/`-shm` files: the index is being written or a writer
    crashed (#192 N1). A SchemaError subclass so the corpus CLI reports it as one line."""


def default_db_path(root: Path) -> Path:
    return root / "_index" / DB_FILENAME


def connect(db_path: Path, *, create: bool = True, read_only: bool = False) -> sqlite3.Connection:
    """Open (and, if `create`, initialise) the index database.

    `read_only=True` (readers such as `musica corpus query`, #192 L5) opens the file with
    `mode=ro&immutable=1`: SQLite takes no locks and writes no journal or `-wal`/`-shm` side
    file, so nothing appears next to the index on the corpora volume. An immutable reader
    does not see a WAL that a running `corpus index` has not checkpointed yet; the indexer
    checkpoints and removes its WAL when it closes. Writers keep the read-write WAL mode.

    Because of that, a read-only open refuses (`IndexBusyError`) while a `-wal` or `-shm`
    file sits next to the index (#192 N1): either an indexer is writing right now, and an
    immutable reader could see a half-written state, or one crashed and its committed rows
    are still only in the WAL, where an immutable reader silently misses them. Refusing is
    preferred over a warning because a query answer would otherwise look complete while it
    is not; re-running `musica corpus index` (or waiting for the running one) checkpoints
    the WAL into the index and removes both files.
    """
    if read_only and create:
        raise ValueError("a read-only connection cannot create the index")
    if not create and not db_path.is_file():
        raise FileNotFoundError("corpus index not found; run `musica corpus index` first")
    if read_only:
        side = [s for s in ("-wal", "-shm") if db_path.with_name(db_path.name + s).exists()]
        if side:
            raise IndexBusyError(
                f"the corpus index has a {' and '.join(side)} file next to it: an indexer is "
                "running or did not finish, so a read-only query could miss or misread data; "
                "wait for the running `musica corpus index`, or run it again (it checkpoints "
                "the WAL into the index)"
            )
    if create:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    if read_only:
        uri = "file:" + urllib.parse.quote(str(db_path.resolve())) + "?mode=ro&immutable=1"
        con = sqlite3.connect(uri, uri=True)
    else:
        con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if not read_only:
        con.execute("PRAGMA journal_mode = WAL")
    if create:
        con.executescript(DDL)
        con.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        con.commit()
    row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    if row is None or int(row["value"]) != SCHEMA_VERSION:
        con.close()
        found = None if row is None else row["value"]
        raise SchemaError(
            f"corpus index schema {found} != {SCHEMA_VERSION}; delete the index file and re-run"
        )
    return con

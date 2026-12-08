"""Persistent job history: one SQLite file (`<MUSICASCRIPT_HOME>/api/history.sqlite`).

Rows describe jobs (one job = one project entry in the UI's history): kind, status, timestamps,
source hash, provider, iterations, an analysis summary and the job's output files as names
relative to the job directory. Callers store only redacted data; this module never writes a
path. The database runs in WAL mode and carries a `schema_version` table; migrations only go
forward and a database written by a newer version is refused.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# Index i holds the statements that migrate version i to version i + 1.
MIGRATIONS: list[tuple[str, ...]] = [
    (
        """CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at REAL NOT NULL,
            started_at REAL,
            finished_at REAL,
            expired_at REAL,
            timeout_s REAL NOT NULL,
            source_hash TEXT,
            provider TEXT,
            max_iters INTEGER,
            iterations INTEGER,
            analysis_summary TEXT,
            files TEXT NOT NULL DEFAULT '[]',
            bytes INTEGER,
            result TEXT,
            error TEXT
        )""",
        "CREATE INDEX jobs_created ON jobs (created_at)",
        "CREATE INDEX jobs_status ON jobs (status)",
    ),
]

_JSON_COLUMNS = ("analysis_summary", "files", "result", "error")
COLUMNS = (
    "id",
    "kind",
    "status",
    "created_at",
    "started_at",
    "finished_at",
    "expired_at",
    "timeout_s",
    "source_hash",
    "provider",
    "max_iters",
    "iterations",
    "analysis_summary",
    "files",
    "bytes",
    "result",
    "error",
)


@contextmanager
def _tx(con: sqlite3.Connection) -> Iterator[None]:
    """Explicit transaction on an autocommit connection (DDL included)."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


class HistoryStoreError(RuntimeError):
    """The history database cannot be used (e.g. written by a newer MusicaScript)."""


def schema_version(con: sqlite3.Connection) -> int:
    con.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = con.execute("SELECT version FROM schema_version").fetchone()
    return int(row[0]) if row else 0


def migrate(con: sqlite3.Connection, migrations: Sequence[tuple[str, ...]] | None = None) -> int:
    """Apply pending forward migrations, each in its own transaction. Returns the version.
    `con` must be in autocommit mode (isolation_level=None)."""
    if migrations is None:
        migrations = MIGRATIONS
    version = schema_version(con)
    if version > len(migrations):
        raise HistoryStoreError(
            f"job history database has schema version {version}; this MusicaScript "
            f"understands up to {len(migrations)}"
        )
    for target in range(version + 1, len(migrations) + 1):
        with _tx(con):  # one transaction per step: a failed step leaves the previous version
            if schema_version(con) >= target:  # another process migrated meanwhile
                continue
            for stmt in migrations[target - 1]:
                con.execute(stmt)
            con.execute("DELETE FROM schema_version")
            con.execute("INSERT INTO schema_version (version) VALUES (?)", (target,))
    return len(migrations)


class HistoryStore:
    """Thread-safe access to the job history (one connection guarded by a lock)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.Lock()
        # Create the file 0600 before SQLite opens it: SQLite gives the -wal / -shm sidecars
        # the database file's mode. Existing files (and sidecars) are tightened too.
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        _chmod_private(path)
        self._con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        try:
            with self._lock:
                self._con.execute("PRAGMA busy_timeout=5000")
                self._con.execute("PRAGMA journal_mode=WAL")
                migrate(self._con)
        except BaseException:
            self._con.close()
            raise
        for suffix in ("-wal", "-shm"):
            _chmod_private(path.with_name(path.name + suffix))

    def close(self) -> None:
        with self._lock:
            self._con.close()

    # ------------------------------------------------------------ writes
    def upsert(self, row: dict[str, Any]) -> None:
        values = [_encode(c, row.get(c)) for c in COLUMNS]
        cols = ", ".join(COLUMNS)
        marks = ", ".join("?" for _ in COLUMNS)
        updates = ", ".join(f"{c} = excluded.{c}" for c in COLUMNS if c != "id")
        with self._lock, _tx(self._con):
            self._con.execute(
                f"INSERT INTO jobs ({cols}) VALUES ({marks}) "
                f"ON CONFLICT (id) DO UPDATE SET {updates}",
                values,
            )

    def mark_interrupted(self, now: float, error: dict[str, Any]) -> list[str]:
        """Jobs left queued/running by a previous server process become `interrupted`."""
        with self._lock, _tx(self._con):
            ids = [
                r[0]
                for r in self._con.execute(
                    "SELECT id FROM jobs WHERE status IN ('queued', 'running')"
                )
            ]
            self._con.executemany(
                "UPDATE jobs SET status = 'interrupted', finished_at = ?, error = ? WHERE id = ?",
                [(now, json.dumps(error), i) for i in ids],
            )
        return ids

    def mark_expired(self, ids: Iterable[str], now: float) -> None:
        with self._lock, _tx(self._con):
            self._con.executemany(
                # the result body goes with the files (bounded DB growth); the summary stays
                "UPDATE jobs SET status = 'expired', expired_at = ?, files = '[]', result = NULL "
                "WHERE id = ?",
                [(now, i) for i in ids],
            )

    # ------------------------------------------------------------ reads
    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._con.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _decode(row) if row else None

    def timestamps(self) -> dict[str, tuple[str, float, int | None]]:
        """id -> (status, finished_at or created_at, bytes) for every job not yet expired."""
        with self._lock:
            rows = self._con.execute(
                "SELECT id, status, COALESCE(finished_at, created_at), bytes FROM jobs "
                "WHERE status != 'expired'"
            ).fetchall()
        return {r[0]: (r[1], float(r[2]), r[3]) for r in rows}

    def query(
        self,
        statuses: Sequence[str] = (),
        kinds: Sequence[str] = (),
        created_after: float | None = None,
        created_before: float | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Newest first. Returns (total matches, one page of rows)."""
        where: list[str] = []
        args: list[Any] = []
        if statuses:
            where.append(f"status IN ({', '.join('?' for _ in statuses)})")
            args.extend(statuses)
        if kinds:
            where.append(f"kind IN ({', '.join('?' for _ in kinds)})")
            args.extend(kinds)
        if created_after is not None:
            where.append("created_at >= ?")
            args.append(created_after)
        if created_before is not None:
            where.append("created_at < ?")
            args.append(created_before)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        with self._lock:
            total = int(self._con.execute(f"SELECT COUNT(*) FROM jobs{clause}", args).fetchone()[0])
            rows = self._con.execute(
                f"SELECT * FROM jobs{clause} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        return total, [_decode(r) for r in rows]


def _chmod_private(p: Path) -> None:
    try:
        if p.exists() and not p.is_symlink() and p.stat().st_mode & 0o077:
            p.chmod(0o600)  # job history is private to the user
    except OSError:
        pass


def _encode(col: str, v: Any) -> Any:
    if col in _JSON_COLUMNS:
        if v is None:
            return "[]" if col == "files" else None
        return json.dumps(v, default=float, ensure_ascii=False)
    return v


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    for col in _JSON_COLUMNS:
        if out.get(col) is not None:
            out[col] = json.loads(out[col])
    return out

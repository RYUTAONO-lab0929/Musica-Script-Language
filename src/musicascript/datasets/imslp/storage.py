"""External storage guard and SQLite state for the IMSLP collector."""

from __future__ import annotations

import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

GB = 1_000_000_000
MIN_RESERVE_BYTES = 50 * GB
RESERVE_FRACTION = 0.10

STATE_DB = "imslp_state.sqlite3"


class CollectorStopped(RuntimeError):
    """Raised to stop collection safely (storage gone, low space, signal)."""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def volume_mount(path: Path) -> Path:
    """Return /Volumes/<name> for a path on an external volume."""
    parts = path.parts
    if len(parts) < 3 or parts[0] != "/" or parts[1] != "Volumes":
        raise ValueError(f"storage root must be under /Volumes/<volume>: {path}")
    return Path("/", "Volumes", parts[2])


@dataclass
class StorageGuard:
    """Checks that the storage root is on a mounted external volume with space."""

    root: Path
    min_reserve_bytes: int = MIN_RESERVE_BYTES
    reserve_fraction: float = RESERVE_FRACTION
    allow_internal: bool = False  # tests only

    def __post_init__(self) -> None:
        self.root = Path(os.path.abspath(self.root))
        if not self.allow_internal:
            self.mount = volume_mount(self.root)
            if self.mount.is_symlink():
                raise ValueError(f"{self.mount} is a symlink (internal disk alias)")
        else:
            self.mount = self.root

    def _check_mounted(self) -> None:
        if not self.allow_internal:
            if not os.path.ismount(self.mount):
                raise CollectorStopped(f"volume not mounted: {self.mount}")
            if os.stat(self.mount).st_dev == os.stat("/").st_dev:
                raise CollectorStopped(f"{self.mount} is on the internal disk")
        if not self.root.is_dir():
            raise CollectorStopped(f"storage root missing: {self.root}")

    def reserve_bytes(self) -> int:
        total = shutil.disk_usage(self.mount).total
        return max(self.min_reserve_bytes, int(total * self.reserve_fraction))

    def check(self, incoming_bytes: int = 0) -> int:
        """Raise CollectorStopped unless mounted and space stays above the reserve."""
        try:
            self._check_mounted()
            usage = shutil.disk_usage(self.mount)
        except OSError as exc:  # device vanished mid-check
            raise CollectorStopped(f"storage unavailable: {exc}") from exc
        reserve = max(self.min_reserve_bytes, int(usage.total * self.reserve_fraction))
        if usage.free - incoming_bytes < reserve:
            raise CollectorStopped(
                f"free space {usage.free} - {incoming_bytes} would go below reserve {reserve}"
            )
        return usage.free

    def ensure_dirs(self) -> None:
        self._check_mounted()
        for sub in ("cache/api", "files", "incoming", "logs"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)


SCHEMA = """
CREATE TABLE IF NOT EXISTS composers(
  id TEXT PRIMARY KEY,            -- IMSLP category title, e.g. 'Bach, Johann Sebastian'
  name TEXT, birth_date TEXT, death_date TEXT, birth_year INTEGER, death_year INTEGER,
  period TEXT, nationality TEXT, source_url TEXT, raw_wikitext TEXT,
  list_continue TEXT, list_done INTEGER DEFAULT 0, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS works(
  pageid INTEGER PRIMARY KEY, composer_id TEXT, page_title TEXT, title TEXT, opus TEXT,
  composition_year TEXT, instrumentation TEXT, genre TEXT, piece_style TEXT, key TEXT,
  language TEXT, source_url TEXT, revid INTEGER, raw_wikitext TEXT,
  status TEXT DEFAULT 'listed', fetched_at TEXT);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, work_pageid INTEGER, kind TEXT, file_name TEXT, section TEXT,
  description TEXT, edition TEXT, editor TEXT, arranger TEXT, image_type TEXT,
  performers TEXT, recording_year TEXT, license TEXT, misc_notes TEXT, format TEXT,
  mime TEXT, size_bytes INTEGER, sha1_remote TEXT, remote_url TEXT, source_url TEXT,
  status TEXT DEFAULT 'metadata', sha256 TEXT, local_path TEXT, retrieved_at TEXT,
  metadata_at TEXT, error TEXT,
  UNIQUE(work_pageid, file_name));
CREATE INDEX IF NOT EXISTS files_sha256 ON files(sha256);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, at TEXT, level TEXT, message TEXT, details TEXT);
"""


def open_db(root: Path) -> sqlite3.Connection:
    con = sqlite3.connect(root / STATE_DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    con.executescript(SCHEMA)
    return con


def log_event(con: sqlite3.Connection, level: str, message: str, details: str = "") -> None:
    con.execute(
        "INSERT INTO events(at, level, message, details) VALUES (?,?,?,?)",
        (now_iso(), level, message, details),
    )
    con.commit()

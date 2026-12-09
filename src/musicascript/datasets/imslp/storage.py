"""External storage guard and SQLite state for the IMSLP collector."""

from __future__ import annotations

import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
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


def diskutil_internal(mount: Path) -> bool | None:
    """macOS: True if `diskutil` reports the volume as internal; None if unknown.

    Tolerates diskutil being absent (non-macOS) or failing (e.g. volume not mounted).
    """
    try:
        out = subprocess.run(  # noqa: S603 (fixed argv, no shell)
            ["/usr/sbin/diskutil", "info", "-plist", str(mount)],
            capture_output=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    try:
        info = plistlib.loads(out.stdout)
    except (plistlib.InvalidFileException, ValueError):
        return None
    internal = info.get("Internal") if isinstance(info, dict) else None
    return internal if isinstance(internal, bool) else None


@dataclass
class StorageGuard:
    """Checks that the storage root is on a mounted external volume with space."""

    root: Path
    min_reserve_bytes: int = MIN_RESERVE_BYTES
    reserve_fraction: float = RESERVE_FRACTION
    allow_internal: bool = False  # tests only
    lock_wait_s: float | None = None  # store lock wait; None = collector.STORE_LOCK_WAIT_S
    internal_probe: Callable[[Path], bool | None] = diskutil_internal
    platform: str = sys.platform

    def __post_init__(self) -> None:
        # Resolve symlinks first: /Volumes/<boot volume> is a symlink to "/", and a root
        # given through any symlink must be judged by where it really is.
        self.root = Path(os.path.realpath(self.root))
        if not self.allow_internal:
            self.mount = volume_mount(self.root)
            internal = self.internal_probe(self.mount)
            if internal is True:
                raise ValueError(f"{self.mount} is an internal disk (diskutil)")
            if internal is None and self.platform == "darwin":
                # Fail closed on macOS: unknown (not mounted, diskutil failed) is not external.
                raise ValueError(f"could not confirm {self.mount} is external (diskutil)")
        else:
            self.mount = self.root

    def _check_mounted(self) -> None:
        if not self.allow_internal:
            real = Path(os.path.realpath(self.root))
            if real != self.root or volume_mount(real) != self.mount:
                raise CollectorStopped(f"storage root now resolves elsewhere: {real}")
            if not os.path.ismount(self.mount):
                raise CollectorStopped(f"volume not mounted: {self.mount}")
            if os.stat(self.mount).st_dev == os.stat("/").st_dev:
                raise CollectorStopped(f"{self.mount} is on the internal disk")
        if not self.root.is_dir():
            raise CollectorStopped(f"storage root missing: {self.root}")

    def reserve_bytes(self) -> int:
        total = shutil.disk_usage(self.mount).total
        return max(self.min_reserve_bytes, int(total * self.reserve_fraction))

    def _free_and_reserve(self) -> tuple[int, int]:
        try:
            self._check_mounted()
            usage = shutil.disk_usage(self.mount)
        except (OSError, ValueError) as exc:  # device vanished mid-check
            raise CollectorStopped(f"storage unavailable: {exc}") from exc
        return usage.free, max(self.min_reserve_bytes, int(usage.total * self.reserve_fraction))

    def check(self, incoming_bytes: int = 0) -> int:
        """Raise CollectorStopped unless mounted and space stays above the reserve."""
        free, reserve = self._free_and_reserve()
        if free - incoming_bytes < reserve:
            raise CollectorStopped(
                f"free space {free} - {incoming_bytes} would go below reserve {reserve}"
            )
        return free

    def headroom(self) -> int:
        """Bytes that may still be written above the reserve; stops if already breached."""
        free, reserve = self._free_and_reserve()
        if free < reserve:
            raise CollectorStopped(f"free space {free} is below reserve {reserve}")
        return free - reserve

    def ensure_dirs(self) -> None:
        self._check_mounted()
        for sub in ("cache/api", "files", "incoming", "logs"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)


SCHEMA = """
CREATE TABLE IF NOT EXISTS composers(
  id TEXT PRIMARY KEY,            -- IMSLP category title, e.g. 'Bach, Johann Sebastian'
  name TEXT, birth_date TEXT, death_date TEXT, birth_year INTEGER, death_year INTEGER,
  period TEXT, nationality TEXT, source_url TEXT, raw_wikitext TEXT,
  list_continue TEXT, list_done INTEGER DEFAULT 0, fetched_at TEXT, parser_version INTEGER);
CREATE TABLE IF NOT EXISTS works(
  pageid INTEGER PRIMARY KEY, composer_id TEXT, page_title TEXT, title TEXT, opus TEXT,
  composition_year TEXT, instrumentation TEXT, genre TEXT, piece_style TEXT, key TEXT,
  language TEXT, source_url TEXT, revid INTEGER, raw_wikitext TEXT,
  status TEXT DEFAULT 'listed', fetched_at TEXT, parser_version INTEGER);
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


# Columns added after the first release: (table, column, SQL type). Existing databases are
# upgraded in place with ALTER TABLE ... ADD COLUMN (no rows are rewritten or dropped).
MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("composers", "parser_version", "INTEGER"),
    ("works", "parser_version", "INTEGER"),
)


def _migrate(con: sqlite3.Connection) -> None:
    for table, column, sql_type in MIGRATIONS:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
    con.commit()


def open_db(root: Path) -> sqlite3.Connection:
    con = sqlite3.connect(root / STATE_DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def log_event(con: sqlite3.Connection, level: str, message: str, details: str = "") -> None:
    con.execute(
        "INSERT INTO events(at, level, message, details) VALUES (?,?,?,?)",
        (now_iso(), level, message, details),
    )
    con.commit()

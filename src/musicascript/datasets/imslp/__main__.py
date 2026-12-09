"""CLI: python -m musicascript.datasets.imslp {collect,status,verify,import-file}."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .collector import (
    STORE_LOCK_WAIT_S,
    CollectorConfig,
    _signals,
    collect,
    status,
    store_file,
    verify_store,
)
from .storage import CollectorStopped, StorageGuard, open_db
from .verify import CorruptFile

EXIT_STORAGE = 3  # storage root rejected or unavailable (message on stderr, no traceback)


def _storage_error(root: Path, exc: Exception) -> int:
    print(f"error: storage root {root} is not usable: {exc}", file=sys.stderr)
    return EXIT_STORAGE


def _seconds(text: str) -> float:
    value = float(text)
    if not value >= 0 or value == float("inf"):  # also rejects NaN
        raise argparse.ArgumentTypeError(f"expected a finite number of seconds >= 0: {text}")
    return value


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m musicascript.datasets.imslp")
    ap.add_argument(
        "--root",
        required=True,
        type=Path,
        help="storage root on an external volume, e.g. /Volumes/X/MusicaScript-Datasets/IMSLP",
    )
    ap.add_argument(
        "--lock-wait",
        type=_seconds,
        default=None,
        metavar="SECONDS",
        help="how long import-file, collect --allow-downloads and verify wait for the store "
        f"lock held by another process before stopping with exit 3 (default {STORE_LOCK_WAIT_S:g})",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="collect metadata (files only with --allow-downloads)")
    c.add_argument(
        "--composer",
        action="append",
        required=True,
        help="IMSLP category name, e.g. 'Bach, Johann Sebastian'",
    )
    c.add_argument("--max-works", type=int, default=10, help="per composer; 0 = all")
    c.add_argument(
        "--allow-downloads",
        action="store_true",
        help="also try to download files (each URL still checked against robots.txt; "
        "IMSLP currently disallows all file paths, so this only records blocked_robots)",
    )
    c.add_argument(
        "--no-downloads",
        action="store_true",
        help="no-op, kept for compatibility (downloads are off unless --allow-downloads)",
    )
    sub.add_parser("status")
    sub.add_parser("verify", help="re-hash and re-check every stored file")
    imp = sub.add_parser("import-file", help="register a file you downloaded manually")
    imp.add_argument("path", type=Path)
    imp.add_argument("--file-name", required=True, help="IMSLP file name, e.g. PMLP12345-x.pdf")
    args = ap.parse_args(argv)

    # The storage guard refuses a root that is not on a mounted external volume (ValueError)
    # or whose volume is missing or below the reserve (CollectorStopped; `collect` stops
    # safely by itself once running). Report that in one line instead of a traceback.
    try:
        guard = StorageGuard(args.root)
        if args.cmd != "collect":
            guard.check()
    except (ValueError, CollectorStopped) as exc:
        return _storage_error(args.root, exc)
    guard.lock_wait_s = args.lock_wait
    # Anything else the storage side raises (read-only volume, missing permissions, a
    # database that cannot be opened or written) is also a one-line error, exit 3.
    try:
        return _command(args, guard)
    except (CollectorStopped, OSError, sqlite3.Error) as exc:
        return _storage_error(args.root, exc)


def _command(args: argparse.Namespace, guard: StorageGuard) -> int:
    if args.cmd == "collect":
        cfg = CollectorConfig(
            root=args.root,
            composers=args.composer,
            max_works=args.max_works or None,
            try_downloads=args.allow_downloads and not args.no_downloads,
        )
        summary = collect(cfg, guard=guard)  # stops safely by itself once running
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    con = open_db(guard.root)
    try:
        return _db_command(args, guard, con)
    finally:
        con.close()


def _db_command(args: argparse.Namespace, guard: StorageGuard, con: sqlite3.Connection) -> int:
    if args.cmd == "status":
        print(json.dumps(status(con, guard.root), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "verify":
        problems = verify_store(con, guard.root, wait_s=guard.lock_wait_s)
        for line in problems:
            print(line)
        print(json.dumps({"checked": True, "bad": len(problems)}))
        return 1 if problems else 0
    rows = con.execute("SELECT id FROM files WHERE file_name=?", (args.file_name,)).fetchall()
    if len(rows) != 1:
        print(
            f"expected exactly one metadata row for {args.file_name}, found {len(rows)}",
            file=sys.stderr,
        )
        return 2
    try:
        with _signals():  # SIGINT/SIGTERM: stop at the next checkpoint, releasing the lock
            outcome = store_file(guard, con, rows[0]["id"], args.path, "imported")
    except (CorruptFile, OSError) as exc:  # the given file is unreadable or fails checks
        print(f"rejected: {exc}", file=sys.stderr)
        return 1
    print(outcome)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

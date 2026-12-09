"""CLI: python -m musicascript.datasets.imslp {collect,status,verify,import-file}."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .collector import CollectorConfig, _signals, collect, status, store_file, verify_store
from .storage import CollectorStopped, StorageGuard, open_db
from .verify import CorruptFile

EXIT_STORAGE = 3  # storage root rejected or unavailable (message on stderr, no traceback)


def _storage_error(root: Path, exc: Exception) -> int:
    print(f"error: storage root {root} is not usable: {exc}", file=sys.stderr)
    return EXIT_STORAGE


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m musicascript.datasets.imslp")
    ap.add_argument(
        "--root",
        required=True,
        type=Path,
        help="storage root on an external volume, e.g. /Volumes/X/MusicaScript-Datasets/IMSLP",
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
    if args.cmd == "collect":
        cfg = CollectorConfig(
            root=args.root,
            composers=args.composer,
            max_works=args.max_works or None,
            try_downloads=args.allow_downloads and not args.no_downloads,
        )
        try:
            summary = collect(cfg, guard=guard)
        except CollectorStopped as exc:  # before the run started (e.g. volume unmounted)
            return _storage_error(args.root, exc)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    con = open_db(guard.root)
    if args.cmd == "status":
        print(json.dumps(status(con, guard.root), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "verify":
        problems = verify_store(con, guard.root)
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
    except CollectorStopped as exc:  # storage became unusable, lock busy or stop requested
        return _storage_error(args.root, exc)
    except (CorruptFile, OSError) as exc:
        print(f"rejected: {exc}", file=sys.stderr)
        return 1
    print(outcome)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""CLI: python -m musicascript.datasets.imslp {collect,status,verify,import-file}."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .collector import CollectorConfig, collect, status, store_file
from .storage import CollectorStopped, StorageGuard, open_db
from .verify import CorruptFile, check_file, hashes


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

    guard = StorageGuard(args.root)
    if args.cmd == "collect":
        cfg = CollectorConfig(
            root=args.root,
            composers=args.composer,
            max_works=args.max_works or None,
            try_downloads=args.allow_downloads and not args.no_downloads,
        )
        print(json.dumps(collect(cfg, guard=guard), indent=2, ensure_ascii=False))
        return 0
    guard.check()
    con = open_db(guard.root)
    if args.cmd == "status":
        print(json.dumps(status(con, guard.root), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "verify":
        bad = 0
        stored = con.execute(
            "SELECT DISTINCT sha256, local_path, format FROM files WHERE sha256 IS NOT NULL"
        ).fetchall()
        for r in stored:
            p = guard.root / r["local_path"]
            try:
                if hashes(p)[1] != r["sha256"]:
                    raise CorruptFile("sha256 mismatch")
                check_file(p, r["format"])
            except (OSError, RuntimeError, CorruptFile) as exc:
                bad += 1
                print(f"BAD {r['local_path']}: {exc}")
        print(json.dumps({"checked": True, "bad": bad}))
        return 1 if bad else 0
    rows = con.execute("SELECT id FROM files WHERE file_name=?", (args.file_name,)).fetchall()
    if len(rows) != 1:
        print(
            f"expected exactly one metadata row for {args.file_name}, found {len(rows)}",
            file=sys.stderr,
        )
        return 2
    try:
        outcome = store_file(guard, con, rows[0]["id"], args.path, "imported")
    except (CorruptFile, CollectorStopped, OSError) as exc:
        print(f"rejected: {exc}", file=sys.stderr)
        return 1
    print(outcome)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

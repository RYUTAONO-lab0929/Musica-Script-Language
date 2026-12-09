"""`musica corpus index | query | show | stats`.

The parser is registered by `musicascript.cli` through `add_parser`; this module is imported
lazily only when the `corpus` subcommand runs.

The corpora root comes from `--root` or the `MUSICASCRIPT_CORPORA_ROOT` environment variable;
the index defaults to `<root>/_index/corpus_index.sqlite3` (`--db` overrides it).

Exit codes: 0 = ok, 1 = nothing found / piece unknown / a dataset could not be scanned (the
others are still indexed), 2 = usage or setup error (incl. a `--source` matching nothing),
130 = interrupted (work done so far is kept and the next run resumes).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT_ENV = "MUSICASCRIPT_CORPORA_ROOT"


def add_parser(sub: Any) -> None:
    c = sub.add_parser("corpus", help="local index over the external corpora (read-only)")
    csub = c.add_subparsers(dest="corpus_cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", help=f"corpora root holding MANIFEST.json (default: ${ROOT_ENV})")
        p.add_argument("--db", help="index database (default: <root>/_index/corpus_index.sqlite3)")

    s = csub.add_parser("index", help="incrementally index new or changed files")
    common(s)
    s.add_argument(
        "--source", action="append", help="dataset name, prefix or glob (repeatable; default all)"
    )
    s.add_argument("--limit", type=int, help="parse at most N new/changed pieces in this run")
    s.add_argument(
        "--features",
        action="store_true",
        help="second pass: derive interval/harmony features (also bounded by --limit)",
    )
    s.add_argument("--json", action="store_true")
    s.add_argument("--quiet", action="store_true", help="no progress lines on stderr")

    s = csub.add_parser("query", help="find indexed pieces")
    common(s)
    s.add_argument("--composer")
    s.add_argument("--form", help="genre/form as stated by the source (kern AGN, ABC R:, ...)")
    s.add_argument("--meter", help="e.g. 3/4")
    s.add_argument("--key", help="e.g. F, f, 'Bb minor', 'A dorian'")
    s.add_argument("--format", dest="fmt", help="mscx, musicxml, mxl, mscz, kern, abc, rntxt")
    s.add_argument("--title")
    s.add_argument("--dataset", help="dataset name or prefix, e.g. dcml")
    s.add_argument("--harmony", action="store_true", help="only pieces with harmony annotations")
    s.add_argument("--features", action="store_true", help="include derived features")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--json", action="store_true")

    s = csub.add_parser("show", help="one piece with its files and features")
    common(s)
    s.add_argument("piece_key", help="<dataset>:<path>, as printed by `corpus query`")

    s = csub.add_parser("stats", help="counts per dataset")
    common(s)
    s.add_argument("--json", action="store_true")


def _paths(a: argparse.Namespace, need_root: bool) -> tuple[Path | None, Path]:
    root_s = a.root or os.environ.get(ROOT_ENV)
    root = Path(root_s).expanduser() if root_s else None
    if need_root and root is None:
        raise SystemExit(f"error: give --root or set {ROOT_ENV}")
    if a.db:
        return root, Path(a.db).expanduser()
    if root is None:
        raise SystemExit(f"error: give --root, --db or set {ROOT_ENV}")
    from musicascript.corpus.schema import default_db_path

    return root, default_db_path(root)


def run(a: argparse.Namespace) -> int:
    from musicascript.corpus.manifest import ManifestError
    from musicascript.corpus.query import QueryError
    from musicascript.corpus.schema import SchemaError

    try:
        if a.corpus_cmd == "index":
            return _index(a)
        if a.corpus_cmd == "query":
            return _query(a)
        if a.corpus_cmd == "show":
            return _show(a)
        if a.corpus_cmd == "stats":
            return _stats(a)
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 2
    except (ManifestError, QueryError, SchemaError, FileNotFoundError) as e:
        print(f"corpus error: {e}", file=sys.stderr)
        return 2
    except sqlite3.Error as e:
        print(f"corpus error: index database: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"corpus error: {type(e).__name__}: {e.strerror or e}", file=sys.stderr)
        return 2
    return 2


def _progress(quiet: bool) -> Any:
    if quiet:
        return None
    return lambda msg: print(msg, file=sys.stderr, flush=True)


def _index(a: argparse.Namespace) -> int:
    from musicascript.corpus.indexer import compute_features, index_corpora

    root, db = _paths(a, need_root=True)
    assert root is not None
    if not (root / "MANIFEST.json").is_file():
        print("corpus error: no MANIFEST.json under the corpora root", file=sys.stderr)
        return 2
    if a.limit is not None and a.limit < 0:
        print("corpus error: --limit must be >= 0", file=sys.stderr)
        return 2
    progress = _progress(a.quiet)
    out: dict[str, Any] = {}
    interrupted = False
    if a.features:
        frep = compute_features(
            root, db_path=db, sources=a.source, limit=a.limit, progress=progress
        )
        out["features"] = frep.as_dict()
        interrupted = frep.interrupted
    else:
        rep = index_corpora(root, db_path=db, sources=a.source, limit=a.limit, progress=progress)
        out["index"] = rep.as_dict()
        interrupted = rep.interrupted
    if a.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    elif "index" in out:
        for d in out["index"]["datasets"]:
            state = "missing" if d["missing"] else ("complete" if d["complete"] else "partial")
            if d["error"]:
                state = f"failed ({d['error']})"
            print(
                f"{d['name']}\t{state}\tparsed {d['parsed']}\tunchanged {d['unchanged']}\t"
                f"ok {d['pieces_ok']}\terror {d['pieces_error']}\tskipped {d['pieces_skipped']}"
                f"\tremoved {d['removed']}"
            )
        tail = " (limit reached; run again to continue)" if out["index"]["limit_reached"] else ""
        print(f"parsed {out['index']['parsed']} in {out['index']['seconds']} s{tail}")
    else:
        f = out["features"]
        print(
            f"features: computed {f['computed']}, errors {f['errors']}, stale {f['stale']}, "
            f"remaining {f['remaining']}"
        )
    if interrupted:
        return 130
    failed = [d["name"] for d in out.get("index", {}).get("datasets", []) if d["error"]]
    if failed:
        print(f"corpus error: could not scan {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


def _open(a: argparse.Namespace) -> Any:
    from musicascript.corpus.schema import connect

    _, db = _paths(a, need_root=False)
    return connect(db, create=False, read_only=True)  # #192 L5: no -wal/-shm on the SSD


def _query(a: argparse.Namespace) -> int:
    from musicascript.corpus.query import query

    con = _open(a)
    try:
        rows = query(
            con,
            composer=a.composer,
            form=a.form,
            meter=a.meter,
            key=a.key,
            fmt=a.fmt,
            dataset=a.dataset,
            title=a.title,
            has_harmony=True if a.harmony else None,
            limit=a.limit,
            with_features=a.features,
        )
    finally:
        con.close()
    if a.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        for r in rows:
            nc = {True: "NC", False: "", None: "NC?"}[r["licence"]["non_commercial"]]
            print(
                "\t".join(
                    str(x if x is not None else "-")
                    for x in (
                        r["piece_key"],
                        r["composer"],
                        r["title"],
                        r["key"],
                        r["meter"],
                        r["n_parts"],
                        r["n_measures"],
                        r["format"],
                        f"{r['licence']['name']} {nc}".strip(),
                    )
                )
            )
    if not rows:
        print("no matching pieces", file=sys.stderr)
        return 1
    return 0


def _show(a: argparse.Namespace) -> int:
    from musicascript.corpus.query import get_piece

    con = _open(a)
    try:
        piece = get_piece(con, a.piece_key)
    finally:
        con.close()
    if piece is None:
        print(f"unknown piece: {a.piece_key}", file=sys.stderr)
        return 1
    print(json.dumps(piece, indent=2, ensure_ascii=False))
    return 0


def _stats(a: argparse.Namespace) -> int:
    from musicascript.corpus.query import stats

    con = _open(a)
    try:
        st = stats(con)
    finally:
        con.close()
    if a.json:
        print(json.dumps(st, indent=2, ensure_ascii=False))
        return 0
    for name, d in st["datasets"].items():
        p = d["pieces"]
        print(
            f"{name}\tok {p.get('ok', 0)}\terror {p.get('error', 0)}\tskipped {p.get('skipped', 0)}"
            f"\tkey {d['with_key']}\tharmony {d['with_harmony']}"
            f"\tfeatures {d['features'].get('ok', 0)}\t{d.get('licence', '')}"
        )
    print("total\t" + "\t".join(f"{k} {v}" for k, v in sorted(st["totals"].items())))
    return 0

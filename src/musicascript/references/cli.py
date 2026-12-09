"""`musica ref list | show | new | add-item | build | export-obsidian` (ADR-0008).

See docs/REFERENCES.md.

`musicascript.cli` calls `add_parser` to register the subcommand and `run` to execute it.
Output never contains the library's absolute location; ids identify everything.

Exit codes:

- 0: ok.
- 1: something on disk or in an input file is missing or invalid: unknown dossier or item,
  an invalid item in `add-item`'s JSON, an invalid library file, or an OS error (printed as
  its message only, never with a path).
  `export-obsidian` also returns 1 if any note could not be read or written (the JSON
  summary on stdout lists them).
- 2: the command line itself is wrong: bad arguments, an id of the wrong shape for `show`,
  or `new` with missing or invalid request fields (the request comes from the arguments).

Validation errors are printed one per line as `error: <label>: <field>: <message>`, without
input values.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from musicascript.references.models import DOSSIER_ID_RE, ITEM_ID_RE, RequestDescriptor
from musicascript.references.store import (
    MAX_FILE_BYTES,
    DossierError,
    ReferenceStore,
    dump_json,
    format_validation_error,
    parse_item_input,
)


def add_parser(sub: Any) -> None:
    """Register `ref` on the top-level subparsers of `musica`."""
    c = sub.add_parser("ref", help="reference dossiers (accumulating reference library)")
    c.add_argument(
        "--root",
        help="library root (default: $MUSICASCRIPT_REFERENCES or ~/.musicascript/references)",
    )
    rsub = c.add_subparsers(dest="ref_cmd", required=True)
    s = rsub.add_parser("list", help="list saved dossiers (or --items: the shared item pool)")
    s.add_argument("--items", action="store_true", help="list item ids in the shared pool")
    s.add_argument("--json", action="store_true")
    s = rsub.add_parser("show", help="show one dossier or item by id (validated)")
    s.add_argument("id")
    s.add_argument("--summary", action="store_true", help="readable review of a dossier")
    s = rsub.add_parser("new", help="open the dossier for a request (reused if it exists)")
    for f in ("target", "composer", "period", "form"):
        s.add_argument(f"--{f}")
    s = rsub.add_parser(
        "add-item", help="add items from a JSON file to a dossier or to the shared pool"
    )
    s.add_argument("file", help="JSON object or array of item objects ('-' = stdin)")
    s.add_argument("--dossier", help="dossier id; default: shared pool only")
    from musicascript.references.build_cli import add_build_parser

    add_build_parser(rsub)

    s = rsub.add_parser(
        "export-obsidian", help="write a read-only Obsidian vault view of the library (#158)"
    )
    s.add_argument("--vault", required=True, help="vault folder (created if missing)")
    # same dest as `ref --root`; SUPPRESS keeps the parent's value when this one is not given
    s.add_argument("--root", default=argparse.SUPPRESS, help="library root (as `ref --root`)")
    s.add_argument(
        "--corpora",
        help="corpora root with MANIFEST.json: also rebuild dataset, "
        "composer, era, licence and home notes",
    )
    s.add_argument(
        "--prune", action="store_true", help="delete generated notes that are no longer produced"
    )


def run(a: argparse.Namespace) -> int:
    store = ReferenceStore(Path(a.root) if a.root else None)
    try:
        if a.ref_cmd == "list":
            return _list(store, a.items, a.json)
        if a.ref_cmd == "show":
            return _show(store, a.id, getattr(a, "summary", False))
        if a.ref_cmd == "new":
            return _new(store, a)
        if a.ref_cmd == "add-item":
            return _add_item(store, a.file, a.dossier)
        if a.ref_cmd == "build":
            from musicascript.references.build_cli import run_build

            return run_build(store, a)
        if a.ref_cmd == "export-obsidian":
            return _export_obsidian(store, a)
    except DossierError as e:
        _err(str(e))
        return 1
    except OSError as e:
        # strerror only: the exception's own text would include the absolute path
        _err(e.strerror or type(e).__name__)
        return 1
    return 2


def _err(msg: str) -> None:
    for line in msg.splitlines() or [msg]:
        print(f"error: {line}", file=sys.stderr)


def _list(store: ReferenceStore, items: bool, as_json: bool) -> int:
    if items:
        ids = store.item_ids()
        print(json.dumps(ids, indent=2) if as_json else "\n".join(ids))
        return 0
    rows = store.list_dossiers()
    if as_json:
        print(json.dumps([r.to_dict() for r in rows], indent=2, ensure_ascii=False))
    elif not rows:
        print("no dossiers", file=sys.stderr)
    else:
        for r in rows:
            if r.error:
                print(f"{r.id}\tINVALID\t{r.error}")
                continue
            flags = ",".join(
                f
                for f, on in (
                    ("NC", r.non_commercial),
                    ("SA", r.share_alike),
                    ("ND", r.no_derivatives),
                )
                if on
            )
            req = "; ".join(f"{k}={v}" for k, v in r.request.items())
            print(f"{r.id}\t{r.items} items\t{flags or '-'}\t{r.updated_at}\t{req}")
    return 1 if any(r.error for r in rows) else 0


def _show(store: ReferenceStore, ident: str, summary: bool = False) -> int:
    if DOSSIER_ID_RE.match(ident):
        if summary:
            from musicascript.references.builder import format_summary

            print(format_summary(store.load_dossier(ident)))
            return 0
        print(dump_json(store.load_dossier(ident)), end="")
        return 0
    if ITEM_ID_RE.match(ident):
        print(dump_json(store.load_item(ident)), end="")
        return 0
    print(f"not a dossier (dos-...) or item (ref-...) id: {ident!r}", file=sys.stderr)
    return 2


def _new(store: ReferenceStore, a: argparse.Namespace) -> int:
    fields = {f: getattr(a, f) for f in ("target", "composer", "period", "form")}
    try:
        req = RequestDescriptor.model_validate({k: v for k, v in fields.items() if v})
    except ValidationError as e:
        _err(format_validation_error("request", e))
        return 2
    d, created = store.open_dossier(req)
    out = {"id": d.id, "created": created, "items": len(d.items), "content_hash": d.content_hash}
    print(json.dumps(out, indent=2))
    return 0


def _read_input(file: str) -> Any:
    if file == "-":
        raw = sys.stdin.buffer.read(MAX_FILE_BYTES + 1)
    else:
        try:
            with open(file, "rb") as fh:
                raw = fh.read(MAX_FILE_BYTES + 1)
        except OSError as e:
            raise DossierError(f"cannot read input: {e.strerror}") from e
    if len(raw) > MAX_FILE_BYTES:
        raise DossierError(f"input is larger than {MAX_FILE_BYTES} bytes")
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise DossierError(f"input is not valid JSON: {e}") from e


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name} is not allowed")


def _add_item(store: ReferenceStore, file: str, dossier: str | None) -> int:
    data = _read_input(file)
    raw = data if isinstance(data, list) else [data]
    items = [parse_item_input(x, f"item[{i}]") for i, x in enumerate(raw)]
    if dossier is None:
        report = store.add_items(items)
        out: dict[str, Any] = {"target": "pool", **report.to_dict()}
    else:
        d, report = store.append(dossier, items)
        out = {"target": d.id, "content_hash": d.content_hash, **report.to_dict()}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def _export_obsidian(store: ReferenceStore, a: argparse.Namespace) -> int:
    from musicascript.references.obsidian import ExportError, export_obsidian

    corpora = Path(a.corpora) if a.corpora else None
    try:
        res = export_obsidian(Path(a.vault), store, corpora, prune=a.prune)
    except ExportError as e:
        _err(str(e))
        return 1
    print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
    for msg in res.report.warnings:
        print(f"warning: {msg}", file=sys.stderr)
    for msg in res.report.errors:
        _err(msg)
    return 1 if res.report.errors else 0

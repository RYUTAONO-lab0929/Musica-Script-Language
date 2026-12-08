"""`musica profiles list | show <id> | validate [path]`.

Exit codes: 0 = ok, 1 = validation errors (or unknown profile id), 2 = usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from musicascript.knowledge.loader import Catalog, load_catalog, validate_path


def add_parser(sub: Any) -> None:
    c = sub.add_parser("profiles", help="composer/period/culture knowledge profiles")
    psub = c.add_subparsers(dest="profiles_cmd", required=True)
    s = psub.add_parser("list", help="list built-in and plugin profiles")
    s.add_argument("--json", action="store_true")
    s = psub.add_parser("show", help="show one profile with its resolved sources")
    s.add_argument("id")
    s = psub.add_parser("validate", help="validate a pack dir, profile file or sources.yaml")
    s.add_argument("path", nargs="?", help="default: all built-in and plugin profiles")
    s.add_argument("--sources", help="source registry for a single profile file")
    s.add_argument("--json", action="store_true")


def run(a: argparse.Namespace) -> int:
    if a.profiles_cmd == "list":
        return _list(load_catalog(), a.json)
    if a.profiles_cmd == "show":
        return _show(load_catalog(), a.id)
    if a.profiles_cmd == "validate":
        if a.path is None:
            cat = load_catalog()
        else:
            cat = validate_path(Path(a.path), sources=Path(a.sources) if a.sources else None)
        return _report(cat, a.json)
    return 2


def _print_issues(cat: Catalog) -> None:
    for i in cat.issues:
        print(i.format(), file=sys.stderr)


def _list(cat: Catalog, as_json: bool) -> int:
    rows = [
        {
            "id": lp.profile.id,
            "kind": lp.profile.kind,
            "name": lp.profile.name,
            "origin": f"{lp.origin.kind}:{lp.origin.name}",
            "claims": len(lp.profile.claims()),
        }
        for lp in sorted(cat.profiles.values(), key=lambda x: x.profile.id)
    ]
    if as_json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    elif not rows:
        print("no profiles installed", file=sys.stderr)
    else:
        for r in rows:
            print(f"{r['id']}\t{r['kind']}\t{r['claims']} claims\t{r['origin']}\t{r['name']}")
    _print_issues(cat)
    return 0 if cat.ok else 1


def _show(cat: Catalog, pid: str) -> int:
    lp = cat.profiles.get(pid)
    if lp is None:
        print(f"unknown profile id {pid!r}", file=sys.stderr)
        _print_issues(cat)
        return 1
    cited = sorted({c.id for _, cl in lp.profile.claims() for c in cl.sources})
    issues = [i.to_dict() for i in cat.issues if i.file == str(lp.file)]
    out = {
        "profile": lp.profile.model_dump(mode="json", exclude_defaults=True),
        "origin": {"kind": lp.origin.kind, "name": lp.origin.name},
        "sources": [
            cat.sources[s].model_dump(mode="json", exclude_none=True)
            for s in cited
            if s in cat.sources
        ],
        "issues": issues,
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if not any(i["level"] == "error" for i in issues) else 1


def _report(cat: Catalog, as_json: bool) -> int:
    if as_json:
        print(
            json.dumps(
                {
                    "ok": cat.ok,
                    "profiles": sorted(cat.profiles),
                    "sources": len(cat.sources),
                    "issues": [i.to_dict() for i in cat.issues],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        _print_issues(cat)
        n_err = len(cat.errors)
        verdict = "ok" if cat.ok else "FAILED"
        print(
            f"profiles: {verdict} ({len(cat.profiles)} profiles, {len(cat.sources)} sources, "
            f"{n_err} errors, {len(cat.issues) - n_err} warnings)"
        )
    return 0 if cat.ok else 1

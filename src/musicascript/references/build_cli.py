"""`musica ref build ...` (#156): registered by `references.cli`, kept separate so the build
options do not crowd the other `ref` commands.

Exit codes follow `references.cli`:

- 0: the dossier was built (warnings such as "no corpus index configured" or "offline, not
  cached" do not change this);
- 1: a requested source failed: the corpus index could not be opened, a URL could not or may
  not be fetched (robots.txt), or a user file could not be read or analysed. Everything
  else is still saved;
- 2: the command line is wrong: invalid request fields, `--limit` out of range, a malformed
  URL, an unsupported file type, a bad meter or key, `--offline` with `--web`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from musicascript.references.builder import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    BuildError,
    BuildRequest,
    build_dossier,
    format_summary,
)
from musicascript.references.models import RequestDescriptor
from musicascript.references.store import ReferenceStore, format_validation_error


def add_build_parser(rsub: Any) -> None:
    s = rsub.add_parser(
        "build",
        help="build or extend the dossier for a request (corpus, --url, --file)",
        description="Build or extend the dossier for a request. Review it with "
        "`musica ref show --summary <id>` before composing.",
    )
    for f in ("target", "composer", "period", "form"):
        s.add_argument(f"--{f}")
    s.add_argument("--meter", help="corpus filter, e.g. 3/4 (not part of the dossier id)")
    s.add_argument("--key", help="corpus filter, e.g. 'G major' (not part of the dossier id)")
    s.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"nearest corpus pieces to add (1..{MAX_LIMIT}, default {DEFAULT_LIMIT})",
    )
    s.add_argument(
        "--corpus-db",
        help="corpus index (default: $MUSICASCRIPT_CORPORA_ROOT/_index/corpus_index.sqlite3)",
    )
    s.add_argument(
        "--url",
        action="append",
        default=[],
        help="page to cite (repeatable); fetched only if local data is insufficient or --web",
    )
    s.add_argument(
        "--file", action="append", default=[], help="your own score/MIDI/audio (repeatable)"
    )
    s.add_argument("--web", action="store_true", help="fetch --url pages even if not needed")
    s.add_argument("--offline", action="store_true", help="never touch the network")
    s.add_argument("--json", action="store_true", help="print the build report as JSON")


def run_build(store: ReferenceStore, a: argparse.Namespace) -> int:
    fields = {f: getattr(a, f) for f in ("target", "composer", "period", "form")}
    try:
        desc = RequestDescriptor.model_validate({k: v for k, v in fields.items() if v})
    except ValidationError as e:
        _err(format_validation_error("request", e))
        return 2
    req = BuildRequest(
        descriptor=desc,
        meter=a.meter,
        key=a.key,
        limit=a.limit,
        corpus_db=Path(a.corpus_db) if a.corpus_db else None,
        urls=tuple(a.url),
        files=tuple(Path(f) for f in a.file),
        offline=a.offline,
        web=a.web,
    )
    researcher = None
    if not a.offline and a.url:
        from musicascript.references.web import UrllibResearcher

        researcher = UrllibResearcher()
    try:
        dossier, report = build_dossier(store, req, researcher=researcher)
    except BuildError as e:
        _err(str(e))
        return 2
    if a.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(format_summary(dossier))
        r = report
        print(
            f"build: added {r.added}, already present {r.duplicate}, merged {r.merged}"
            + (" (unchanged)" if r.content_hash == r.content_hash_before else "")
        )
        c = r.corpus
        if c.get("status") == "ok":
            print(
                f"corpus: {c['candidates']} candidates, {c['strict_matches']} match every facet,"
                f" {len(c['selected'])} selected"
            )
        for entry in r.web:
            note = f" ({entry['note']})" if entry.get("note") else ""
            print(f"web: {entry['url']}: {entry['status']}{note}")
        for warning in r.warnings:
            print(f"warning: {warning}", file=sys.stderr)
        print(
            f"review: musica ref show --summary {dossier.id}; edit dossiers/{dossier.id}.json"
            " under the library root (it is re-validated on load)"
        )
    for problem in report.errors:
        _err(problem)
    return 1 if report.errors else 0


def _err(msg: str) -> None:
    for line in msg.splitlines() or [msg]:
        print(f"error: {line}", file=sys.stderr)

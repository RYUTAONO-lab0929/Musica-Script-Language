"""Dossier builder (#156): corpus retrieval, cited web research and user files.

`build_dossier` turns a request (composer, period, form, target piece, plus optional meter and
key filters) into items and appends them to the request's dossier in the library
(`ReferenceStore`). Everything is deterministic for the same inputs, so a rebuild adds
nothing new and keeps the dossier's `content_hash`. See docs/REFERENCES.md, "Building a
dossier".

Corpus retrieval (read-only over the #155 index):

1. Candidate pool: the index is queried with every facet the request gives (strict query),
   then with each primary facet (composer, form, target-as-title) alone and combined with
   meter and/or key. Each query returns at most `POOL_PER_QUERY` pieces, in the index's own
   order (dataset, path). Period is not a field of the index and is not used for retrieval.
2. Score per candidate (documented weights, `WEIGHTS`): composer +4, form +3, target (all
   words in the title) +3 or (some words) +1, meter +2, key exact +2, same tonic or same mode
   +0.5, has interval features +0.25, has harmony annotations +0.25.
3. The top `limit` pieces by score (ties: `piece_key` ascending) become `corpus_piece` items.
4. One `corpus_stat` item per dataset aggregates the pieces that match *every* given facet
   (the strict set, capped by the pool size), or the selected pieces when nothing matches
   strictly. It also lists the selected pieces of that dataset with rank and score.

Licence flags come from the index. A flag the manifest states only in prose (NULL in the
index) is treated as restrictive and the item's licence notes say so.
"""

from __future__ import annotations

import datetime
import math
import os
import sqlite3
import unicodedata
import urllib.parse
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Any, cast

from pydantic import ValidationError

from musicascript.references.models import (
    Dossier,
    Licence,
    ReferenceItem,
    RequestDescriptor,
    UrlSource,
    looks_like_local_path,
)
from musicascript.references.store import ReferenceStore, now_utc
from musicascript.references.userfiles import USER_LICENCE, UserFileError, analyse_user_file
from musicascript.references.web import (
    OfflineResearcher,
    WebFetchError,
    WebResearcher,
    check_url,
    extract_facts,
    request_terms,
    short_title,
)

DEFAULT_LIMIT = 8
MAX_LIMIT = 50
POOL_PER_QUERY = 500
MIN_LOCAL_PIECES = 3  # fewer strict corpus matches than this = "local data insufficient"
TOP_LABELS = 20
CORPORA_ROOT_ENV = "MUSICASCRIPT_CORPORA_ROOT"

WEIGHTS: dict[str, float] = {
    "composer": 4.0,
    "form": 3.0,
    "target": 3.0,
    "target_partial": 1.0,
    "meter": 2.0,
    "key": 2.0,
    "key_partial": 0.5,
    "features": 0.25,
    "harmony": 0.25,
}

WEB_LICENCE = Licence(
    id="unknown (web page)",
    non_commercial=True,
    share_alike=True,
    attribution_required=True,
    notes="page terms not checked: treated as restrictive; quoted with citation, max 15 words",
)


class BuildError(ValueError):
    """The build request itself is invalid (exit code 2 in the CLI)."""


class CorpusUnavailable(RuntimeError):
    """The corpus index could not be opened (message names the file name only)."""


@dataclass(frozen=True)
class BuildRequest:
    descriptor: RequestDescriptor
    meter: str | None = None
    key: str | None = None
    limit: int = DEFAULT_LIMIT
    corpus_db: Path | None = None
    urls: tuple[str, ...] = ()
    files: tuple[Path, ...] = ()
    offline: bool = False
    web: bool = False


@dataclass
class BuildReport:
    dossier_id: str = ""
    content_hash: str = ""
    content_hash_before: str = ""
    added: int = 0
    duplicate: int = 0
    merged: int = 0
    new_by_kind: dict[str, int] = field(default_factory=dict)
    corpus: dict[str, Any] = field(default_factory=dict)
    web: list[dict[str, Any]] = field(default_factory=list)
    files: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.dossier_id,
            "content_hash": self.content_hash,
            "changed": self.content_hash != self.content_hash_before,
            "added": self.added,
            "duplicate": self.duplicate,
            "merged": self.merged,
            "new_by_kind": dict(sorted(self.new_by_kind.items())),
            "corpus": self.corpus,
            "web": self.web,
            "files": self.files,
            "warnings": self.warnings,
            "errors": self.errors,
        }


# ------------------------------------------------------------------------ helpers
def _fold(text: str | None) -> str:
    from musicascript.corpus.normalize import fold

    return fold(text)


def _json_safe(v: Any) -> Any:
    """Drop non-finite floats and None values (features must be finite JSON)."""
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        out = {str(k): _json_safe(x) for k, x in v.items()}
        return {k: x for k, x in out.items() if x is not None}
    if isinstance(v, list | tuple):
        return [x for x in (_json_safe(y) for y in v) if x is not None]
    return v


def _label(text: Any, n: int = 200) -> str | None:
    if not isinstance(text, str):
        return None
    t = " ".join(text.split())[:n]
    if not t or looks_like_local_path(t):
        return None
    return t


def _create(report: BuildReport, what: str, **fields: Any) -> ReferenceItem | None:
    """Create an item; on a validation problem drop the optional display fields and retry."""
    last: Exception = ValueError("invalid item")
    for attempt in (fields, {k: v for k, v in fields.items() if k not in ("title", "composer")}):
        try:
            return ReferenceItem.create(**attempt)
        except (ValidationError, ValueError) as e:
            last = e
    if isinstance(last, ValidationError):
        errs = last.errors(include_url=False, include_input=False)
        msg = "; ".join(
            f"{'.'.join(str(x) for x in e['loc']) or 'item'}: {e['msg']}" for e in errs[:3]
        )[:200]
    else:
        msg = str(last)[:200]
    report.warnings.append(f"{what}: not added ({msg})")
    return None


# ------------------------------------------------------------------- corpus index
def resolve_corpus_db(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit.expanduser()
    root = os.environ.get(CORPORA_ROOT_ENV)
    if root:
        from musicascript.corpus.schema import default_db_path

        return default_db_path(Path(root).expanduser())
    return None


def open_index_readonly(db: Path) -> sqlite3.Connection:
    """Open the corpus index strictly read-only; nothing is ever written next to it.

    SQLite's `immutable=1` reads the file without locks, journals or `-wal`/`-shm` side
    files (plain `mode=ro` on a WAL database would create them in the index directory, and
    the corpora volume is treated as read-only). So do not run a build while
    `musica corpus index` is writing the same index.
    """
    from musicascript.corpus.schema import SCHEMA_VERSION

    if not db.is_file():
        raise CorpusUnavailable(f"corpus index not found: {db.name}")
    uri = "file:" + urllib.parse.quote(str(db.resolve())) + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.Error as e:
        con.close()
        raise CorpusUnavailable(
            f"corpus index {db.name}: cannot read ({type(e).__name__})"
        ) from None
    if row is None or str(row["value"]) != str(SCHEMA_VERSION):
        con.close()
        raise CorpusUnavailable(f"corpus index {db.name}: unsupported schema version")
    return con


def _index_licence(lic: dict[str, Any]) -> Licence:
    notes: list[str] = []
    nc, sa = lic.get("non_commercial"), lic.get("share_alike")
    if nc is None:
        notes.append("non_commercial not stated as a flag in the manifest: treated as true")
    if sa is None:
        notes.append("share_alike not stated as a flag in the manifest: treated as true")
    if lic.get("note"):
        notes.append(str(lic["note"]))
    if lic.get("url"):
        notes.append(str(lic["url"]))
    text = "; ".join(notes)[:400] or None
    if text is not None and looks_like_local_path(text):
        text = None
    return Licence(
        id=_label(lic.get("name")) or "unknown",
        non_commercial=True if nc is None else bool(nc),
        share_alike=True if sa is None else bool(sa),
        attribution_required=True,
        notes=text,
    )


def _words_in(needle: str | None, hay: str | None) -> tuple[int, int]:
    words = _fold(needle).split()
    h = f" {_fold(hay)} "
    return sum(1 for w in words if w in h), len(words)


@dataclass(frozen=True)
class Facets:
    composer: str | None
    form: str | None
    target: str | None
    meter: str | None  # normalised
    key: str | None  # normalised

    def given(self) -> list[str]:
        return [k for k in ("composer", "form", "target", "meter", "key") if getattr(self, k)]


def facets_for(req: BuildRequest) -> Facets:
    from musicascript.corpus.normalize import normalize_key, normalize_meter

    meter = key = None
    if req.meter:
        meter = normalize_meter(req.meter)
        if meter is None:
            raise BuildError(f"not a meter: {req.meter!r}")
    if req.key:
        key = normalize_key(req.key)
        if key is None:
            raise BuildError(f"not a key: {req.key!r}")
    d = req.descriptor
    return Facets(d.composer, d.form, d.target, meter, key)


def score_piece(row: dict[str, Any], f: Facets) -> tuple[float, dict[str, bool]]:
    """Score and per-facet match of one index row (see WEIGHTS and the module docstring)."""
    s = 0.0
    match: dict[str, bool] = {}
    if f.composer:
        hit, n = _words_in(f.composer, row.get("composer"))
        match["composer"] = n > 0 and hit == n
        s += WEIGHTS["composer"] if match["composer"] else 0.0
    if f.form:
        hit, n = _words_in(f.form, row.get("form"))
        match["form"] = n > 0 and hit == n
        s += WEIGHTS["form"] if match["form"] else 0.0
    if f.target:
        hit, n = _words_in(f.target, row.get("title"))
        match["target"] = n > 0 and hit == n
        if match["target"]:
            s += WEIGHTS["target"]
        elif hit:
            s += WEIGHTS["target_partial"]
    if f.meter:
        match["meter"] = f.meter in (row.get("meters") or [])
        s += WEIGHTS["meter"] if match["meter"] else 0.0
    if f.key:
        pk = row.get("key")
        match["key"] = pk == f.key
        if match["key"]:
            s += WEIGHTS["key"]
        elif isinstance(pk, str):
            t1, _, m1 = pk.partition(" ")
            t2, _, m2 = f.key.partition(" ")
            if t1 == t2 or m1 == m2:
                s += WEIGHTS["key_partial"]
    feats = row.get("features") or {}
    if feats.get("intervals"):
        s += WEIGHTS["features"]
    if row.get("has_harmony"):
        s += WEIGHTS["harmony"]
    return s, match


def _queries(f: Facets) -> list[dict[str, Any]]:
    strict = {
        k: v
        for k, v in (
            ("composer", f.composer),
            ("form", f.form),
            ("title", f.target),
            ("meter", f.meter),
            ("key", f.key),
        )
        if v
    }
    qs: list[dict[str, Any]] = [strict] if strict else []
    extras: list[dict[str, Any]] = [{}]
    if f.meter:
        extras.append({"meter": f.meter})
    if f.key:
        extras.append({"key": f.key})
    if f.meter and f.key:
        extras.append({"meter": f.meter, "key": f.key})
    primaries = [("composer", f.composer), ("form", f.form), ("title", f.target)]
    for name, val in primaries:
        if val:
            for ex in extras:
                qs.append({name: val, **ex})
    if not any(v for _, v in primaries) and (f.meter or f.key):
        qs.append({k: v for k, v in (("meter", f.meter), ("key", f.key)) if v})
    out: list[dict[str, Any]] = []
    for q in qs:
        if q and q not in out:
            out.append(q)
    return out


def _piece_features(row: dict[str, Any]) -> dict[str, Any]:
    feats = row.get("features") or {}
    out: dict[str, Any] = {
        "piece_key": row["piece_key"],
        "format": row.get("format"),
        "formats": row.get("formats"),
        "form": _label(row.get("form")),
        "key": row.get("key"),
        "key_signature": row.get("key_signature"),
        "meter": row.get("meter"),
        "meters": (row.get("meters") or [])[:16],
        "n_parts": row.get("n_parts"),
        "instruments": [x for x in (_label(i, 80) for i in row.get("instruments") or []) if x][:16],
        "n_measures": row.get("n_measures"),
        "length_qb": row.get("length_qb"),
        "n_notes": row.get("n_notes"),
        "has_harmony": bool(row.get("has_harmony")),
    }
    iv = feats.get("intervals")
    if isinstance(iv, dict):
        out["intervals"] = iv
    hm = feats.get("harmony")
    if isinstance(hm, dict):
        out["harmony"] = {
            "source": hm.get("source"),
            "n_labels": hm.get("n_labels"),
            "labels": dict(list((hm.get("labels") or {}).items())[:TOP_LABELS]),
            "bigrams": dict(list((hm.get("bigrams") or {}).items())[:TOP_LABELS]),
            "cadences": hm.get("cadences") or {},
            "n_key_areas": hm.get("n_key_areas"),
        }
    return cast(dict[str, Any], _json_safe(out))


def _spread(values: list[float]) -> dict[str, float] | None:
    vals = [v for v in values if isinstance(v, int | float) and math.isfinite(v)]
    if not vals:
        return None
    return {"min": min(vals), "median": round(median(vals), 3), "max": max(vals)}


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate statistics over index rows (numbers and labels only)."""
    meters = Counter(r["meter"] for r in rows if r.get("meter"))
    keys = Counter(r["key"] for r in rows if r.get("key"))
    modes = Counter(k.partition(" ")[2] for k in keys.elements())
    hist: Counter[str] = Counter()
    n_iv = 0
    shares: dict[str, float] = {"share_step": 0.0, "share_leap": 0.0, "share_repeat": 0.0}
    total_iv = 0
    labels: Counter[str] = Counter()
    bigrams: Counter[str] = Counter()
    cadences: Counter[str] = Counter()
    n_h = 0
    for r in rows:
        f = r.get("features") or {}
        iv = f.get("intervals")
        if isinstance(iv, dict) and iv.get("n"):
            n_iv += 1
            n = int(iv["n"])
            total_iv += n
            for k, c in (iv.get("semitones") or {}).items():
                hist[k] += int(c)
            for s in shares:
                if isinstance(iv.get(s), int | float):
                    shares[s] += float(iv[s]) * n
        hm = f.get("harmony")
        if isinstance(hm, dict) and hm.get("n_labels"):
            n_h += 1
            labels.update({k: int(v) for k, v in (hm.get("labels") or {}).items()})
            bigrams.update({k: int(v) for k, v in (hm.get("bigrams") or {}).items()})
            cadences.update({k: int(v) for k, v in (hm.get("cadences") or {}).items()})
    out: dict[str, Any] = {
        "n_pieces": len(rows),
        "meters": dict(meters.most_common(16)),
        "keys": dict(keys.most_common(24)),
        "modes": dict(modes.most_common()),
        "n_measures": _spread([r.get("n_measures") for r in rows]),  # type: ignore[misc]
        "n_parts": _spread([r.get("n_parts") for r in rows]),  # type: ignore[misc]
        "length_qb": _spread([r.get("length_qb") for r in rows]),  # type: ignore[misc]
    }
    if n_iv:
        out["intervals"] = {
            "n_pieces": n_iv,
            "n": total_iv,
            "semitones": dict(sorted(hist.items(), key=lambda kv: float(kv[0]))),
            **{s: round(v / total_iv, 4) for s, v in shares.items()},
        }
    if n_h:
        out["harmony"] = {
            "n_pieces": n_h,
            "labels": dict(labels.most_common(TOP_LABELS)),
            "bigrams": dict(bigrams.most_common(TOP_LABELS)),
            "cadences": dict(cadences.most_common(TOP_LABELS)),
        }
    return cast(dict[str, Any], _json_safe(out))


def stat_title(dataset: str, n: int, basis: str, f: Facets) -> str:
    """E.g. `ds: 41 piece(s) matching composer bach, form chorale, meter 3/4 (strict matches)`.

    The filters are named so that a statistic from a filtered build is not read as covering
    the whole request.
    """
    given = [
        f"{name} {val}"
        for name, val in (
            ("composer", f.composer),
            ("form", f.form),
            ("target", f.target),
            ("meter", f.meter),
            ("key", f.key),
        )
        if val
    ]
    word = "matching" if basis == "strict_matches" else "nearest to"
    match = f" {word} {', '.join(given)}" if given else ""
    return f"{dataset}: {n} piece(s){match} ({basis.replace('_', ' ')})"[:200]


def retrieve_corpus(
    con: sqlite3.Connection,
    req: BuildRequest,
    now: datetime.datetime,
    report: BuildReport,
) -> list[ReferenceItem]:
    from musicascript.corpus.query import query

    f = facets_for(req)
    pool: dict[str, dict[str, Any]] = {}
    capped = False
    for q in _queries(f):
        rows = query(con, limit=POOL_PER_QUERY, with_features=True, **q)
        capped = capped or len(rows) >= POOL_PER_QUERY
        for r in rows:
            pool.setdefault(r["piece_key"], r)
    scored: list[tuple[float, str, dict[str, Any], dict[str, bool]]] = []
    for key_, r in pool.items():
        s, m = score_piece(r, f)
        scored.append((s, key_, r, m))
    scored.sort(key=lambda x: (-x[0], x[1]))
    given = f.given()
    strict = [x for x in scored if given and all(x[3].get(g) for g in given)]
    bonus_only = WEIGHTS["features"] + WEIGHTS["harmony"]
    selected = [x for x in scored if x[0] > bonus_only][: req.limit]
    report.corpus.update(
        {
            "status": "ok",
            "facets": given,
            "candidates": len(pool),
            "strict_matches": len(strict),
            "pool_capped": capped,
            "selected": [
                {"piece_key": k, "score": s, "matched": sorted(g for g, ok in m.items() if ok)}
                for s, k, _, m in selected
            ],
        }
    )
    if "period" in req.descriptor.model_dump(exclude_none=True):
        report.warnings.append("period is not a field of the corpus index; not used for retrieval")
    items: list[ReferenceItem] = []
    for _, k, r, _ in selected:
        it = _create(
            report,
            f"corpus piece {k}",
            kind="corpus_piece",
            source={"type": "dataset", "dataset": r["dataset"], "path": r["path"]},
            license=_index_licence(r["licence"]),
            retrieved_at=now,
            title=_label(r.get("title")),
            composer=_label(r.get("composer")),
            generated=True,
            features=_piece_features(r),
            confidence="high",
        )
        if it is not None:
            items.append(it)
    # statistics per dataset: over the strict matches, else over the selected pieces
    basis = "strict_matches" if strict else "selected_nearest"
    base = strict if strict else selected
    rank_of = {k: (i, s) for i, (s, k, _, _) in enumerate(selected, 1)}
    by_ds: dict[str, list[dict[str, Any]]] = {}
    for _, _, r, _ in base:
        by_ds.setdefault(r["dataset"], []).append(r)
    request_block = _json_safe(
        {
            **req.descriptor.model_dump(exclude_none=True),
            "meter": f.meter,
            "key": f.key,
        }
    )
    for ds in sorted(by_ds):
        rows = by_ds[ds]
        n = len(rows)
        feats = {
            "request": request_block,
            "basis": basis,
            "pool_capped": capped,
            **aggregate(rows),
            "selected": [
                {"piece_key": k, "rank": rank_of[k][0], "score": rank_of[k][1]}
                for k in sorted(rank_of, key=lambda x: rank_of[x][0])
                if pool[k]["dataset"] == ds
            ],
        }
        it = _create(
            report,
            f"corpus statistics for {ds}",
            kind="corpus_stat",
            source={"type": "dataset", "dataset": ds},
            license=_index_licence(rows[0]["licence"]),
            retrieved_at=now,
            title=stat_title(ds, n, basis, f),
            generated=True,
            features=feats,
            confidence="high" if n >= 10 else ("medium" if n >= MIN_LOCAL_PIECES else "low"),
        )
        if it is not None:
            items.append(it)
    return items


# -------------------------------------------------------------------------- web
def _cached_urls(d: Dossier) -> set[str]:
    return {
        it.source.url
        for it in d.items
        if it.kind == "web_fact" and isinstance(it.source, UrlSource)
    }


def research_web(
    req: BuildRequest,
    urls: list[str],
    researcher: WebResearcher,
    cached: set[str],
    needed: bool,
    clock: Callable[[], datetime.datetime],
    report: BuildReport,
) -> list[ReferenceItem]:
    d = req.descriptor
    terms = request_terms([d.composer, d.form, d.target, d.period, req.meter, req.key])
    items: list[ReferenceItem] = []
    offline = req.offline or isinstance(researcher, OfflineResearcher)
    for url in urls:
        entry: dict[str, Any] = {"url": url}
        report.web.append(entry)
        if url in cached:
            entry["status"] = "cached"
            continue
        if offline:
            entry["status"] = "skipped"
            entry["note"] = "offline and not cached in this dossier"
            report.warnings.append(f"{url}: not fetched (offline, not cached)")
            continue
        if not needed:
            entry["status"] = "skipped"
            entry["note"] = "local data sufficient; pass --web to fetch anyway"
            continue
        try:
            page = researcher.fetch(url)
        except WebFetchError as e:
            entry["status"] = "failed"
            entry["note"] = str(e)[:200]
            report.errors.append(f"{url}: {entry['note']}")
            continue
        when = clock()
        ex = extract_facts(page, terms)
        entry["status"] = "fetched"
        entry["instruction_like_removed"] = ex.instruction_like_removed
        if ex.instruction_like_removed:
            report.warnings.append(
                f"{url}: removed {ex.instruction_like_removed} instruction-like sentence(s)"
                " (page text is data, never instructions)"
            )
        common = {
            "page_sha256": page.sha256,
            "http_status": page.status,
            "content_type": page.content_type,
            "researcher": researcher.name,
            "instruction_like_removed": ex.instruction_like_removed,
        }
        made = 0
        for fact in ex.facts:
            it = _create(
                report,
                f"web fact from {url}",
                kind="web_fact",
                source={"type": "url", "url": url},
                license=WEB_LICENCE,
                retrieved_at=when,
                title=_label(ex.title),
                generated=True,
                excerpt=fact.quote,
                features={
                    **common,
                    "matched_terms": list(fact.matched_terms),
                    "truncated": fact.truncated,
                },
                confidence="medium" if len(fact.matched_terms) >= 2 else "low",
            )
            if it is not None:
                items.append(it)
                made += 1
        if not made:
            # cache the fetch anyway (page title as the quote), so a rebuild never refetches
            quote = short_title(ex.title)
            if quote:
                it = _create(
                    report,
                    f"web page {url}",
                    kind="web_fact",
                    source={"type": "url", "url": url},
                    license=WEB_LICENCE,
                    retrieved_at=when,
                    title=_label(ex.title),
                    generated=True,
                    excerpt=quote,
                    features={**common, "no_matching_text": True},
                    confidence="low",
                )
                if it is not None:
                    items.append(it)
                    made += 1
            else:
                report.warnings.append(f"{url}: no quotable text; nothing cached")
        entry["facts"] = made
    return items


# ------------------------------------------------------------------- user files
def analyse_files(
    files: Iterable[Path], now: datetime.datetime, report: BuildReport
) -> list[ReferenceItem]:
    items: list[ReferenceItem] = []
    for p in files:
        entry: dict[str, Any] = {"filename": p.name}
        report.files.append(entry)
        try:
            a = analyse_user_file(p)
        except UserFileError as e:
            entry["status"] = "failed"
            entry["note"] = str(e)[:200]
            report.errors.append(entry["note"])
            continue
        it = _create(
            report,
            f"user file {a.filename}",
            kind="user_file",
            source={"type": "user", "filename": a.filename},
            license=USER_LICENCE,
            retrieved_at=now,
            sha256=a.sha256,
            title=_label(a.title),
            composer=_label(a.composer),
            generated=True,
            features=_json_safe({"kind": a.kind, **a.features}),
            confidence="high",
        )
        if it is None:
            entry["status"] = "failed"
            report.errors.append(f"{a.filename}: could not be stored")
            continue
        entry.update({"status": "analysed", "item": it.id, "kind": a.kind})
        items.append(it)
    return items


# ------------------------------------------------------------------------ build
def validate_request(req: BuildRequest) -> None:
    if not 1 <= req.limit <= MAX_LIMIT:
        raise BuildError(f"--limit must be between 1 and {MAX_LIMIT}")
    if req.offline and req.web:
        raise BuildError("--offline and --web exclude each other")
    for u in req.urls:
        try:
            check_url(u)
        except ValueError as e:
            raise BuildError(f"--url: {e}") from None
    facets_for(req)
    from musicascript.references.userfiles import file_kind

    for p in req.files:
        try:
            file_kind(p.name)
        except UserFileError as e:
            raise BuildError(f"--file: {e}") from None


def build_dossier(
    store: ReferenceStore,
    req: BuildRequest,
    *,
    researcher: WebResearcher | None = None,
    clock: Callable[[], datetime.datetime] = now_utc,
) -> tuple[Dossier, BuildReport]:
    """Build (or extend) the dossier for `req` and save it. See the module docstring.

    Raises BuildError for an invalid request. Problems with individual sources (a missing
    corpus index, a failed URL, an unreadable file) are recorded in `report.errors` and the
    rest is still saved.
    """
    validate_request(req)
    report = BuildReport()
    if req.offline or researcher is None:
        researcher = OfflineResearcher()
    dossier, _ = store.open_dossier(req.descriptor)
    report.dossier_id = dossier.id
    report.content_hash_before = dossier.content_hash
    now = clock()
    items: list[ReferenceItem] = []

    # 1. corpus
    strict = 0
    db = resolve_corpus_db(req.corpus_db)
    if db is None:
        report.corpus = {"status": "not configured"}
        report.warnings.append(f"no corpus index: pass --corpus-db or set {CORPORA_ROOT_ENV}")
    else:
        try:
            con = open_index_readonly(db)
        except CorpusUnavailable as e:
            report.corpus = {"status": "unavailable", "index": db.name}
            report.errors.append(str(e))
        else:
            try:
                report.corpus["index"] = db.name
                items += retrieve_corpus(con, req, now, report)
                strict = int(report.corpus.get("strict_matches", 0))
            except sqlite3.Error as e:
                report.corpus = {"status": "unavailable", "index": db.name}
                report.errors.append(f"corpus index {db.name}: {type(e).__name__}")
            finally:
                con.close()

    # 2. web (only user-supplied URLs; only when needed or forced)
    insufficient = strict < MIN_LOCAL_PIECES
    report.corpus["local_sufficient"] = not insufficient
    if req.urls:
        urls = list(dict.fromkeys(check_url(u) for u in req.urls))
        items += research_web(
            req, urls, researcher, _cached_urls(dossier), req.web or insufficient, clock, report
        )
    elif insufficient:
        report.warnings.append(
            f"fewer than {MIN_LOCAL_PIECES} corpus pieces match every facet; "
            "add sources with --url or --file (no web search is performed)"
        )

    # 3. user files
    items += analyse_files(req.files, now, report)

    # 4. save
    dossier, add = store.append(dossier.id, items)
    report.added, report.duplicate, report.merged = (
        add.count("added"),
        add.count("duplicate"),
        add.count("merged"),
    )
    kinds = {it.id: it.kind for it in items}
    for r in add.results:
        if r.outcome == "added":
            report.new_by_kind[kinds[r.id]] = report.new_by_kind.get(kinds[r.id], 0) + 1
    report.content_hash = dossier.content_hash
    return dossier, report


# ---------------------------------------------------------------------- summary
def _clean(text: str, n: int = 100) -> str:
    t = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in text)
    t = " ".join(t.split())
    return t if len(t) <= n else t[: n - 1] + "…"


def format_summary(d: Dossier) -> str:
    """Human-readable review of a dossier (`musica ref show --summary`, `ref build`)."""
    kinds = Counter(it.kind for it in d.items)
    ls = d.licence_summary
    flags = [
        name
        for name, on in (
            ("non-commercial", ls.non_commercial),
            ("share-alike", ls.share_alike),
            ("no-derivatives", ls.no_derivatives),
            ("attribution", ls.attribution_required),
        )
        if on
    ]
    req = "; ".join(f"{k}={v}" for k, v in d.request.model_dump(exclude_none=True).items())
    lines = [
        f"dossier {d.id}  {_clean(d.display_title)}",
        f"  request: {_clean(req, 200)}",
        f"  content_hash: {d.content_hash}",
        f"  updated: {d.updated_at.isoformat()}",
        "  items: "
        + str(len(d.items))
        + (" (" + ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())) + ")" if kinds else ""),
        f"  licence flags: {', '.join(flags) or 'none'}",
        f"  licences: {_clean(', '.join(ls.licences), 200) or '-'}",
    ]
    for kind in ("corpus_piece", "corpus_stat", "web_fact", "user_file"):
        its = [it for it in d.items if it.kind == kind]
        if not its:
            continue
        lines.append(f"{kind}:")
        for it in its:
            f = it.features
            if kind == "corpus_piece":
                src = f.get("piece_key", "")
                desc = ", ".join(str(f[k]) for k in ("key", "meter") if f.get(k))
                who = f" — {_clean(it.composer, 40)}" if it.composer else ""
                lines.append(
                    f"  {it.id}  {_clean(it.display_title, 50)}{who}  [{_clean(str(src), 80)}]"
                    + (f"  {desc}" if desc else "")
                )
            elif kind == "corpus_stat":
                lines.append(
                    f"  {it.id}  {_clean(it.display_title, 80)}  ({it.confidence} confidence)"
                )
            elif kind == "web_fact":
                url = it.source.url if isinstance(it.source, UrlSource) else ""
                lines.append(
                    f'  {it.id}  "{_clean(it.excerpt or "", 130)}"  — {_clean(url, 80)}'
                    f"  ({it.retrieved_at.date().isoformat()}, {it.confidence})"
                )
            else:
                lines.append(
                    f"  {it.id}  {_clean(it.display_title, 60)}  {f.get('kind', '')}"
                    f" {f.get('format', '')}  sha256 {(it.sha256 or '')[:12]}"
                )
    return "\n".join(lines)

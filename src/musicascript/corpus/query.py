"""Read-only queries over the corpus index.

Results identify pieces by `piece_key` (`"<dataset>:<path relative to the dataset>"`) and carry
the dataset's licence flags, so callers (e.g. the reference-dossier builder) can cite and
filter without ever seeing an absolute path. Only pieces with `status = 'ok'` are returned.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from musicascript.corpus.normalize import fold, normalize_key, normalize_meter

MAX_LIMIT = 10_000


class QueryError(ValueError):
    """A query argument could not be understood."""


def _like(text: str) -> str:
    """Escape LIKE wildcards; use with `ESCAPE '\\'`."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _flag(v: Any) -> bool | None:
    return None if v is None else bool(v)


def _summary(row: sqlite3.Row, with_features: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "piece_key": row["piece_key"],
        "dataset": row["dataset"],
        "path": row["relpath"] + (f"#{row['fragment']}" if row["fragment"] else ""),
        "composer": row["composer"],
        "title": row["title"],
        "form": row["form"],
        "key": row["key"],
        "key_signature": row["key_signature"],
        "meter": row["meter"],
        "meters": [m for m in row["meters"].split("|") if m],
        "n_parts": row["n_parts"],
        "instruments": json.loads(row["instruments"]),
        "n_measures": row["n_measures"],
        "length_qb": row["length_qb"],
        "n_notes": row["n_notes"],
        "format": row["format"],
        "formats": [f for f in row["formats"].split("|") if f],
        "has_harmony": bool(row["has_harmony"]),
        "licence": {
            "name": row["licence_name"],
            "url": row["licence_url"],
            "non_commercial": _flag(row["non_commercial"]),
            "share_alike": _flag(row["share_alike"]),
            "note": row["licence_note"],
        },
    }
    if with_features:
        data = row["feature_data"]
        out["features"] = json.loads(data) if data and row["feature_status"] == "ok" else None
    return out


_SELECT = """
SELECT p.*, d.licence_name, d.licence_url, d.non_commercial, d.share_alike, d.licence_note,
       f.data AS feature_data, f.status AS feature_status
FROM pieces p JOIN datasets d ON d.name = p.dataset
LEFT JOIN features f ON f.piece_id = p.id AND f.fingerprint = p.fingerprint
"""


def query(
    con: sqlite3.Connection,
    *,
    composer: str | None = None,
    form: str | None = None,
    meter: str | None = None,
    key: str | None = None,
    fmt: str | None = None,
    dataset: str | None = None,
    title: str | None = None,
    has_harmony: bool | None = None,
    limit: int = 50,
    with_features: bool = False,
) -> list[dict[str, Any]]:
    """Pieces matching every given filter, ordered by dataset and path.

    - `composer`, `title`, `form`: every word must occur (case- and accent-insensitive);
    - `meter`: any meter of the piece equals it (`"3/4"`, `"C"` = 4/4);
    - `key`: exact normalised key (`"F"`, `"f"`, `"F major"`, `"Bb minor"`, `"A dorian"`);
    - `fmt`: the piece is available in that format (`mscx`, `musicxml`, `mxl`, `kern`, ...);
    - `dataset`: exact name or prefix (`"dcml"` matches `dcml/...`).
    """
    where = ["p.status = 'ok'"]
    params: list[Any] = []
    if composer:
        for word in fold(composer).split():
            where.append("p.composer_norm LIKE ? ESCAPE '\\'")
            params.append(f"%{_like(word)}%")
    for column, text in (("p.title", title), ("p.form", form)):
        if text:
            for word in fold(text).split():
                where.append(f"corpus_fold({column}) LIKE ? ESCAPE '\\'")
                params.append(f"%{_like(word)}%")
    if meter:
        m = normalize_meter(meter)
        if m is None:
            raise QueryError(f"not a meter: {meter!r}")
        where.append("p.meters LIKE ? ESCAPE '\\'")
        params.append(f"%|{_like(m)}|%")
    if key:
        k = normalize_key(key)
        if k is None:
            raise QueryError(f"not a key: {key!r}")
        where.append("p.key = ?")
        params.append(k)
    if fmt:
        where.append("p.formats LIKE ? ESCAPE '\\'")
        params.append(f"%|{_like(fmt.lower().lstrip('.'))}|%")
    if dataset:
        where.append("(p.dataset = ? OR p.dataset LIKE ? ESCAPE '\\')")
        params += [dataset, _like(dataset.rstrip("/")) + "/%"]
    if has_harmony is not None:
        where.append("p.has_harmony = ?")
        params.append(int(has_harmony))
    con.create_function("corpus_fold", 1, fold, deterministic=True)
    n = max(1, min(int(limit), MAX_LIMIT))
    sql = f"{_SELECT} WHERE {' AND '.join(where)} ORDER BY p.dataset, p.relpath, p.fragment LIMIT ?"
    rows = con.execute(sql, [*params, n]).fetchall()
    return [_summary(r, with_features) for r in rows]


def get_piece(con: sqlite3.Connection, piece_key: str) -> dict[str, Any] | None:
    row = con.execute(f"{_SELECT} WHERE p.piece_key = ?", (piece_key,)).fetchone()
    if row is None:
        return None
    out = _summary(row, True)
    out["status"] = row["status"]
    out["error"] = row["error"]
    out["files"] = json.loads(row["files"])
    out["extra"] = json.loads(row["extra"])
    out["key_source"] = row["key_source"]
    return out


def stats(con: sqlite3.Connection) -> dict[str, Any]:
    """Counts per dataset (pieces by status, features) plus totals and the last run."""
    per: dict[str, dict[str, Any]] = {}
    for d in con.execute("SELECT * FROM datasets ORDER BY name"):
        per[d["name"]] = {
            "licence": d["licence_name"],
            "non_commercial": _flag(d["non_commercial"]),
            "share_alike": _flag(d["share_alike"]),
            "in_manifest": bool(d["in_manifest"]),
            "last_scan_completed": d["last_scan_completed"],
            "pieces": {},
            "features": {},
            "with_key": 0,
            "with_harmony": 0,
        }
    for r in con.execute(
        """SELECT dataset, status, COUNT(*) n, SUM(key IS NOT NULL) k, SUM(has_harmony) h
           FROM pieces GROUP BY dataset, status"""
    ):
        e = per.setdefault(
            r["dataset"], {"pieces": {}, "features": {}, "with_key": 0, "with_harmony": 0}
        )
        e["pieces"][r["status"]] = r["n"]
        if r["status"] == "ok":
            e["with_key"] = r["k"] or 0
            e["with_harmony"] = r["h"] or 0
    for r in con.execute(
        """SELECT p.dataset, f.status, COUNT(*) n FROM features f JOIN pieces p ON p.id = f.piece_id
           WHERE f.fingerprint = p.fingerprint GROUP BY p.dataset, f.status"""
    ):
        per[r["dataset"]]["features"][r["status"]] = r["n"]
    totals: dict[str, int] = {}
    for e in per.values():
        for status, n in e["pieces"].items():
            totals[status] = totals.get(status, 0) + n
    last = con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "datasets": per,
        "totals": totals,
        "last_run": None
        if last is None
        else {
            "started_at": last["started_at"],
            "finished_at": last["finished_at"],
            "status": last["status"],
        },
    }

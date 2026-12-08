"""Local SQLite store for scanned assets (`~/.musicascript/registry.sqlite`).

Absolute and relative paths live only in this local database. `public_export` produces
metadata that is safe to publish: no paths, no usernames, no license information.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import Root, registry_path
from .scanner import ScanResult, scan_root

PUBLIC_SCHEMA = "musicascript.assets.public/1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    name        TEXT NOT NULL,
    root_label  TEXT NOT NULL,
    rel_path    TEXT NOT NULL,
    abs_path    TEXT NOT NULL,
    meta_json   TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '[]',
    scanned_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS assets_root ON assets(root_label);
CREATE INDEX IF NOT EXISTS assets_kind ON assets(kind);
"""

_ABS_PATH_RE = re.compile(
    r"^[/~]|(^|[\s\"'=(])(~?/[^/\s]+/|\\\\)|[A-Za-z]:[\\/]|file:/", re.IGNORECASE
)


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    db = path or registry_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(_SCHEMA)
        yield con
        con.commit()
    finally:
        con.close()


def store_scan(con: sqlite3.Connection, result: ScanResult) -> None:
    """Upsert scanned assets. Assets of this root that disappeared are removed, unless the
    scan was truncated or hit errors (missing/unmounted root, unreadable dirs): then we
    cannot know, and existing entries are kept."""
    now = time.time()
    con.executemany(
        """INSERT INTO assets (id, kind, name, root_label, rel_path, abs_path, meta_json,
                               params_json, scanned_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?)
           ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, name=excluded.name,
               root_label=excluded.root_label, rel_path=excluded.rel_path,
               abs_path=excluded.abs_path, meta_json=excluded.meta_json,
               scanned_at=excluded.scanned_at""",
        [
            (a.id, a.kind, a.name, a.root_label, a.rel_path, a.abs_path, json.dumps(a.meta), now)
            for a in result.assets
        ],
    )
    if not result.truncated and result.errors == 0:
        con.execute(
            "DELETE FROM assets WHERE root_label = ? AND scanned_at < ?",
            (result.root_label, now),
        )


def scan_all(roots: list[Root], con: sqlite3.Connection) -> list[ScanResult]:
    results = []
    for root in roots:
        res = scan_root(root)
        store_scan(con, res)
        results.append(res)
    return results


def _row_private(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": r["id"],
        "kind": r["kind"],
        "name": r["name"],
        "root_label": r["root_label"],
        "rel_path": r["rel_path"],
        "abs_path": r["abs_path"],
        "meta": json.loads(r["meta_json"]),
        "parameters": json.loads(r["params_json"]),
    }


def list_assets(con: sqlite3.Connection, kind: str | None = None) -> list[dict[str, Any]]:
    if kind:
        rows = con.execute("SELECT * FROM assets WHERE kind = ? ORDER BY kind, name, id", (kind,))
    else:
        rows = con.execute("SELECT * FROM assets ORDER BY kind, name, id")
    return [_row_private(r) for r in rows]


def get_asset(con: sqlite3.Connection, asset_id: str) -> dict[str, Any] | None:
    r = con.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    return _row_private(r) if r else None


def set_parameters(con: sqlite3.Connection, asset_id: str, params: list[dict[str, Any]]) -> None:
    """Record parameters *reported by a real plugin host* (runtime.plugin) for one asset.

    Only the plugin runtime calls this, with what the plugin enumerated at load time.
    """
    cur = con.execute(
        "UPDATE assets SET params_json = ? WHERE id = ?", (json.dumps(params), asset_id)
    )
    if cur.rowcount == 0:
        raise KeyError(asset_id)


def _scrub(v: Any, secrets: tuple[str, ...]) -> Any:
    """Defensive: redact any string that looks like an absolute path or contains a secret."""
    if isinstance(v, str):
        if _ABS_PATH_RE.search(v) or any(s and s in v for s in secrets):
            return "<redacted>"
        return v
    if isinstance(v, dict):
        return {k: _scrub(x, secrets) for k, x in v.items()}
    if isinstance(v, list):
        return [_scrub(x, secrets) for x in v]
    return v


def to_public(asset: dict[str, Any]) -> dict[str, Any]:
    """Public view: id, kind, name and whitelisted metadata. Parameters stay empty until a
    real plugin host has reported them (never invented)."""
    secrets = (str(Path.home()), asset.get("abs_path", ""))
    out: dict[str, Any] = _scrub(
        {
            "id": asset["id"],
            "kind": asset["kind"],
            "name": asset["name"],
            "meta": asset["meta"],
            "parameters": asset.get("parameters", []),
        },
        secrets,
    )
    return out


def public_export(con: sqlite3.Connection, kind: str | None = None) -> dict[str, Any]:
    return {
        "schema": PUBLIC_SCHEMA,
        "assets": [to_public(a) for a in list_assets(con, kind)],
    }

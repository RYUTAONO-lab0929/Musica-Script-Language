"""Read `<corpora root>/MANIFEST.json` into dataset descriptions.

The manifest is written by the dataset collector, not by this package. It is treated as data:
names and paths are validated (relative, no `..`, inside the root) before anything is read.
Licence flags are copied as stated; a flag that is not a JSON boolean (some entries describe
per-item licences in prose) becomes `None`, meaning "unknown — check the item".
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any

MANIFEST_NAME = "MANIFEST.json"
INDEX_DIRNAME = "_index"


class ManifestError(ValueError):
    """The manifest is missing or malformed."""


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    local_path: str  # relative to the corpora root, POSIX separators
    licence_name: str
    licence_url: str
    non_commercial: bool | None
    share_alike: bool | None
    licence_note: str  # raw flag text when a flag is not a boolean
    composers: tuple[str, ...]
    url: str
    commit: str
    status: str
    manifest_sha256: str  # hash of the canonical JSON of this entry


def _flag(value: Any) -> tuple[bool | None, str]:
    if isinstance(value, bool):
        return value, ""
    if value is None:
        return None, ""
    return None, str(value)


def safe_relpath(text: str) -> str:
    """Validate a manifest-relative path: relative, POSIX, no `..` or empty parts."""
    p = PurePosixPath(text.strip().rstrip("/"))
    if not text.strip() or p.is_absolute() or "\\" in text:
        raise ManifestError(f"local_path must be a relative POSIX path: {text!r}")
    if any(part in ("..", "") for part in p.parts) or p.parts[0] == INDEX_DIRNAME:
        raise ManifestError(f"local_path not allowed: {text!r}")
    return p.as_posix()


def dataset_from_entry(entry: Mapping[str, Any]) -> DatasetSpec:
    name = str(entry.get("name") or "").strip()
    if not name:
        raise ManifestError("source entry without a name")
    nc, nc_note = _flag(entry.get("non_commercial"))
    sa, sa_note = _flag(entry.get("share_alike"))
    note = "; ".join(
        f"{k}: {v}" for k, v in (("non_commercial", nc_note), ("share_alike", sa_note)) if v
    )
    composers = entry.get("composers") or []
    canonical = json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str)
    return DatasetSpec(
        name=name,
        local_path=safe_relpath(str(entry.get("local_path") or name)),
        licence_name=str(entry.get("licence_name") or ""),
        licence_url=str(entry.get("licence_url") or ""),
        non_commercial=nc,
        share_alike=sa,
        licence_note=note,
        composers=tuple(str(c) for c in composers if isinstance(c, str)),
        url=str(entry.get("url") or ""),
        commit=str(entry.get("commit") or ""),
        status=str(entry.get("status") or ""),
        manifest_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )


def load_manifest(root: Path) -> list[DatasetSpec]:
    """All `status == "done"` sources of the manifest under `root`, sorted by name."""
    path = root / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ManifestError(f"no {MANIFEST_NAME} under the corpora root") from e
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ManifestError(f"cannot read {MANIFEST_NAME}: {type(e).__name__}") from e
    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, list):
        raise ManifestError(f"{MANIFEST_NAME} has no 'sources' list")
    out: dict[str, DatasetSpec] = {}
    for entry in sources:
        if not isinstance(entry, dict):
            continue
        spec = dataset_from_entry(entry)
        if spec.status and spec.status != "done":
            continue
        out[spec.name] = spec
    return [out[k] for k in sorted(out)]


def select(specs: Sequence[DatasetSpec], patterns: Sequence[str] | None) -> list[DatasetSpec]:
    """Filter by exact name, name prefix (`dcml` matches `dcml/...`) or glob pattern."""
    if not patterns:
        return list(specs)
    picked = []
    for s in specs:
        for p in patterns:
            p = p.rstrip("/")
            if s.name == p or s.name.startswith(p + "/") or fnmatchcase(s.name, p):
                picked.append(s)
                break
    return picked

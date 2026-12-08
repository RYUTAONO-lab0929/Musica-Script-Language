"""Strictly read-only asset scanner.

Guarantees:
- only allow-listed roots are walked; symlinks are never followed (nor recorded);
- files are opened read-only (`open(..., "rb")` / `soundfile.info`); nothing is written in a root;
- walking is bounded by a file-count cap and a depth cap.

Plugin parameters are *not* read here: they are unknown until a real plugin host reports them.
"""

from __future__ import annotations

import hashlib
import os
import plistlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import soundfile as sf

from .config import Root

MAX_FILES = 200_000
MAX_DEPTH = 16
MAX_PLIST_BYTES = 1_000_000

AUDIO_EXTS = {".wav", ".aif", ".aiff", ".flac"}
FILE_KINDS = {".adg": "adg", ".adv": "adv", ".amxd": "amxd", ".nki": "nki"}
BUNDLE_KINDS = {".vst3": "vst3", ".component": "au"}
KINDS = ("vst3", "au", "adg", "adv", "amxd", "nki", "audio")


@dataclass
class AssetRecord:
    id: str
    kind: str
    name: str
    root_label: str
    rel_path: str  # POSIX path relative to the root (private)
    abs_path: str  # private, local registry only
    meta: dict[str, Any] = field(default_factory=dict)  # public, whitelisted fields only


@dataclass
class ScanResult:
    root_label: str
    assets: list[AssetRecord]
    files_seen: int
    truncated: bool
    errors: int


def asset_id(kind: str, root_label: str, rel_path: str) -> str:
    """Stable id: independent of where the root lives on disk."""
    h = hashlib.sha1(f"{root_label}\0{rel_path}".encode()).hexdigest()
    return f"{kind}_{h[:20]}"


def _read_plist(path: Path) -> dict[str, Any] | None:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_PLIST_BYTES:
            return None
        with path.open("rb") as f:
            data = plistlib.load(f)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    return data if isinstance(data, dict) else None


def _str(d: dict[str, Any], key: str) -> str | None:
    v = d.get(key)
    return v if isinstance(v, str) else None


def _fourcc(v: Any) -> str | None:
    if isinstance(v, str):
        return v
    if isinstance(v, int) and 0 <= v < 2**32:
        return v.to_bytes(4, "big").decode("latin-1")
    return None


def _bundle_meta(path: Path, kind: str) -> tuple[str | None, dict[str, Any]]:
    info = _read_plist(path / "Contents" / "Info.plist")
    if info is None:
        return None, {"info_plist": False}
    meta: dict[str, Any] = {"info_plist": True}
    name = _str(info, "CFBundleName")
    for key, out in (
        ("CFBundleIdentifier", "bundle_id"),
        ("CFBundleShortVersionString", "version"),
    ):
        if (v := _str(info, key)) is not None:
            meta[out] = v
    if "version" not in meta and (v := _str(info, "CFBundleVersion")) is not None:
        meta["version"] = v
    if kind == "au":
        comps = []
        raw = info.get("AudioComponents")
        for c in raw if isinstance(raw, list) else []:
            if not isinstance(c, dict):
                continue
            comps.append(
                {
                    "manufacturer": _fourcc(c.get("manufacturer")),
                    "type": _fourcc(c.get("type")),
                    "subtype": _fourcc(c.get("subtype")),
                    "name": _str(c, "name"),
                }
            )
        meta["components"] = comps
        if comps and comps[0]["name"]:
            name = comps[0]["name"]
    return name, meta


def _audio_meta(path: Path) -> dict[str, Any]:
    try:
        info = sf.info(str(path))
    except (RuntimeError, OSError, ValueError):
        return {"readable": False}
    return {
        "readable": True,
        "duration_s": float(info.duration),
        "sample_rate": int(info.samplerate),
        "channels": int(info.channels),
        "format": str(info.format),
    }


def scan_root(root: Root, max_files: int = MAX_FILES, max_depth: int = MAX_DEPTH) -> ScanResult:
    """Walk one root read-only and return the assets found."""
    base = root.path
    assets: list[AssetRecord] = []
    seen = 0
    errors = 0
    truncated = False

    def on_error(_: OSError) -> None:
        nonlocal errors
        errors += 1

    def record(p: Path, kind: str, name: str | None, meta: dict[str, Any]) -> None:
        rel = p.relative_to(base).as_posix()
        assets.append(
            AssetRecord(
                id=asset_id(kind, root.label, rel),
                kind=kind,
                name=name or p.stem,
                root_label=root.label,
                rel_path=rel,
                abs_path=str(p),
                meta=meta,
            )
        )

    if not base.is_dir() or base.is_symlink():
        return ScanResult(root.label, [], 0, False, 1)

    for dirpath, dirnames, filenames in os.walk(base, followlinks=False, onerror=on_error):
        d = Path(dirpath)
        depth = len(d.relative_to(base).parts)
        keep: list[str] = []
        for dn in sorted(dirnames):
            seen += 1
            p = d / dn
            if p.is_symlink():
                continue
            ext = p.suffix.lower()
            if ext in BUNDLE_KINDS:
                kind = BUNDLE_KINDS[ext]
                name, meta = _bundle_meta(p, kind)
                record(p, kind, name, meta)
                continue  # never descend into plugin bundles
            if depth + 1 < max_depth:
                keep.append(dn)
        dirnames[:] = keep
        for fn in sorted(filenames):
            seen += 1
            p = d / fn
            if p.is_symlink():
                continue
            ext = p.suffix.lower()
            if ext in AUDIO_EXTS:
                record(p, "audio", None, _audio_meta(p))
            elif ext in FILE_KINDS:
                record(p, FILE_KINDS[ext], None, {})
            elif ext == ".vst3":  # single-file VST3 (non-bundle layout)
                record(p, "vst3", None, {"info_plist": False})
        if seen >= max_files:
            truncated = True
            break
    return ScanResult(root.label, assets, seen, truncated, errors)

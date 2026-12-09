"""Strictly read-only asset scanner.

Guarantees:
- only allow-listed roots are walked; symlinks are never followed (nor recorded);
- every path component below the root is `lstat`-ed and symlinks are rejected;
- only regular files are opened (FIFOs/devices are skipped), read-only, with O_NOFOLLOW;
- nothing is written in a root;
- walking is bounded by a file-count cap and a depth cap.

Plugin parameters are *not* read here: they are unknown until a real plugin host reports them.
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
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


_OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)


def safe_lstat(base: Path, p: Path) -> os.stat_result | None:
    """lstat every component from `base` down to `p`; None if any is a symlink or missing,
    or if `p` is not inside `base`."""
    try:
        rel = p.relative_to(base)
    except ValueError:
        return None
    cur = base
    st: os.stat_result | None = None
    try:
        for part in rel.parts:
            if part in ("..", "."):
                return None
            cur = cur / part
            st = cur.lstat()
            if stat.S_ISLNK(st.st_mode):
                return None
    except OSError:
        return None
    return st


@contextmanager
def open_regular(base: Path, p: Path) -> Iterator[Any]:
    """Open `p` read-only if it is a regular, non-symlinked file inside `base`.

    Raises OSError otherwise. O_NONBLOCK keeps a FIFO from blocking; the fstat check then
    rejects it before any read.
    """
    st = safe_lstat(base, p)
    if st is None or not stat.S_ISREG(st.st_mode):
        raise OSError(f"not a regular file inside its root: {p.name}")
    fd = os.open(p, _OPEN_FLAGS)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (st.st_dev, st.st_ino):
            raise OSError(f"file changed while opening: {p.name}")
        if hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
        f = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with f:
        yield f


def _read_plist(base: Path, path: Path) -> dict[str, Any] | None:
    try:
        with open_regular(base, path) as f:
            if os.fstat(f.fileno()).st_size > MAX_PLIST_BYTES:
                return None
            data = plistlib.load(f)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    return data if isinstance(data, dict) else None


MAX_TEXT_CHARS = 200
# C0/C1 controls, bidi and other format characters (Unicode Cf), line/paragraph separators
_CONTROL_RE = re.compile(
    "[\x00-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f"
    "\ufeff\ufff9-\ufffb]"
)


def strip_controls(v: str) -> str:
    """Drop characters that can drive a terminal or reorder displayed text."""
    return _CONTROL_RE.sub("", v)


def clean_text(v: str, limit: int = MAX_TEXT_CHARS) -> str:
    """Bundle metadata is vendor data: drop C0/C1 control characters (e.g. terminal escape
    sequences in a crafted name), bidi and other format characters (U+202E, U+2066, ...)
    and line/paragraph separators, and cap the length."""
    return strip_controls(v)[:limit]


def _str(d: dict[str, Any], key: str) -> str | None:
    v = d.get(key)
    return clean_text(v) if isinstance(v, str) else None


def _fourcc(v: Any) -> str | None:
    if isinstance(v, str):
        return v
    if isinstance(v, int) and 0 <= v < 2**32:
        return v.to_bytes(4, "big").decode("latin-1")
    return None


def _bundle_meta(base: Path, path: Path, kind: str) -> tuple[str | None, dict[str, Any]]:
    info = _read_plist(base, path / "Contents" / "Info.plist")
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


def _audio_meta(base: Path, path: Path) -> dict[str, Any]:
    try:
        with open_regular(base, path) as f:
            info = sf.info(f)
    except (RuntimeError, OSError, ValueError, TypeError):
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

    try:
        base_st = base.lstat()
    except OSError:
        base_st = None
    if base_st is None or not stat.S_ISDIR(base_st.st_mode):
        # missing / unmounted / not a directory: report as an error so nothing gets deleted
        return ScanResult(root.label, [], 0, True, 1)

    def budget() -> bool:
        nonlocal seen, truncated
        if seen >= max_files:
            truncated = True
            return False
        seen += 1
        return True

    for dirpath, dirnames, filenames in os.walk(base, followlinks=False, onerror=on_error):
        d = Path(dirpath)
        if safe_lstat(base, d) is None and d != base:
            dirnames[:] = []
            continue
        depth = len(d.relative_to(base).parts)
        keep: list[str] = []
        for dn in sorted(dirnames):
            if not budget():
                break
            p = d / dn
            st = safe_lstat(base, p)
            if st is None or not stat.S_ISDIR(st.st_mode):
                continue
            ext = p.suffix.lower()
            if ext in BUNDLE_KINDS:
                kind = BUNDLE_KINDS[ext]
                name, meta = _bundle_meta(base, p, kind)
                record(p, kind, name, meta)
                continue  # never descend into plugin bundles
            if depth + 1 < max_depth:
                keep.append(dn)
        dirnames[:] = [] if truncated else keep
        for fn in sorted(filenames):
            if truncated or not budget():
                break
            p = d / fn
            st = safe_lstat(base, p)
            if st is None or not stat.S_ISREG(st.st_mode):
                continue  # symlinks, FIFOs, sockets, devices
            ext = p.suffix.lower()
            if ext in AUDIO_EXTS:
                record(p, "audio", None, _audio_meta(base, p))
            elif ext in FILE_KINDS:
                record(p, FILE_KINDS[ext], None, {})
            elif ext == ".vst3":  # single-file VST3 (non-bundle layout)
                record(p, "vst3", None, {"info_plist": False})
        if truncated:
            break
    return ScanResult(root.label, assets, seen, truncated, errors)

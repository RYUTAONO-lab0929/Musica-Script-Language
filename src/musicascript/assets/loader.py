"""Resolve registry ids to audio for the standalone runtime's sampler/granular devices."""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import soundfile as sf
from scipy.signal import resample_poly

from .config import load_roots
from .registry import connect, get_asset
from .scanner import open_regular, safe_lstat

MAX_ASSET_SECONDS = 600.0
CACHE_MAX_BYTES = 512 * 1024 * 1024
_BLOCK_FRAMES = 1 << 16
ALLOWED_SR = (8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 192000)


class AssetError(RuntimeError):
    """An asset could not be resolved or read safely."""


def verify_asset_path(asset: dict[str, Any], roots: dict[str, Path]) -> tuple[Path, Path]:
    """Registry row -> (root path, real file path) after the allow-list and file-type checks.

    `roots` maps root labels to allow-listed root paths (from `load_roots`)."""
    asset_id = asset["id"]
    if asset["kind"] != "audio":
        raise AssetError(f"asset '{asset_id}' is a {asset['kind']}, not audio")
    root = roots.get(asset["root_label"])
    path = Path(asset["abs_path"])
    if root is None or not path.is_absolute():
        raise AssetError(f"asset '{asset_id}' is outside the allow-listed roots")
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError) as e:
        raise AssetError(f"asset '{asset_id}' is missing on disk (rescan)") from e
    if real != path or not real.is_relative_to(root):
        # symlinks anywhere on the way, or a path outside its own root
        raise AssetError(f"asset '{asset_id}' is outside the allow-listed roots")
    if safe_lstat(root, real) is None:
        raise AssetError(f"asset '{asset_id}' is outside the allow-listed roots")
    return root, real


def _resolve(asset_id: str) -> tuple[Path, Path]:
    """Registry id -> (root path, file path) after the allow-list and file-type checks."""
    with connect() as con:
        asset = get_asset(con, asset_id)
    if asset is None:
        raise AssetError(f"unknown asset id '{asset_id}' (run `musica assets scan`)")
    return verify_asset_path(asset, {r.label: r.path for r in load_roots()})


def resolve_path(asset_id: str) -> Path:
    """Registry id -> real path, verified to be a regular file inside the asset's own root."""
    return _resolve(asset_id)[1]


def _read_mono(root: Path, path: Path, sr: int) -> npt.NDArray[np.float64]:
    with open_regular(root, path) as fh, sf.SoundFile(fh, mode="r") as f:
        src_sr = int(f.samplerate)
        remaining = min(int(f.frames), int(MAX_ASSET_SECONDS * src_sr))
        chunks = []
        while remaining > 0:
            block = f.read(frames=min(_BLOCK_FRAMES, remaining), dtype="float64", always_2d=True)
            if len(block) == 0:
                break
            chunks.append(block.mean(axis=1))
            remaining -= len(block)
    mono = np.concatenate(chunks) if chunks else np.zeros(0)
    if src_sr != sr and len(mono):
        g = math.gcd(src_sr, sr)
        mono = resample_poly(mono, sr // g, src_sr // g)
    return np.asarray(mono, dtype=np.float64)


class _ByteBoundedCache:
    """LRU cache bounded by total array bytes rather than entry count."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._items: OrderedDict[tuple[str, int, int, int], npt.NDArray[np.float64]] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key: tuple[str, int, int, int]) -> npt.NDArray[np.float64] | None:
        with self._lock:
            v = self._items.get(key)
            if v is not None:
                self._items.move_to_end(key)
            return v

    def put(self, key: tuple[str, int, int, int], v: npt.NDArray[np.float64]) -> None:
        if v.nbytes > self.max_bytes:
            return
        with self._lock:
            if key in self._items:
                return
            self._items[key] = v
            self._bytes += v.nbytes
            while self._bytes > self.max_bytes:
                _, old = self._items.popitem(last=False)
                self._bytes -= old.nbytes

    @property
    def nbytes(self) -> int:
        return self._bytes

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0


_cache = _ByteBoundedCache(CACHE_MAX_BYTES)


def load_asset(asset_id: str, sr: int) -> npt.NDArray[np.float64]:
    """Return the asset as mono float64 at `sr`, at most MAX_ASSET_SECONDS long."""
    if sr not in ALLOWED_SR:
        raise AssetError(f"unsupported sample rate {sr}")
    root, path = _resolve(asset_id)
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size, sr)
        hit = _cache.get(key)
        if hit is None:
            hit = _read_mono(root, path, sr)
            hit.setflags(write=False)
            _cache.put(key, hit)
        return hit.copy()
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        raise AssetError(f"cannot read asset '{asset_id}': {e}") from e

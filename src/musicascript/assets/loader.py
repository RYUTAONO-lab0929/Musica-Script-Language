"""Resolve registry ids to audio for the standalone runtime's sampler/granular devices."""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import numpy.typing as npt
import soundfile as sf
from scipy.signal import resample_poly

from .config import load_roots
from .registry import connect, get_asset

MAX_ASSET_SECONDS = 600.0
ALLOWED_SR = (8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 192000)


class AssetError(RuntimeError):
    """An asset could not be resolved or read safely."""


def resolve_path(asset_id: str) -> Path:
    """Registry id -> real path, verified to lie inside a currently allow-listed root."""
    with connect() as con:
        asset = get_asset(con, asset_id)
    if asset is None:
        raise AssetError(f"unknown asset id '{asset_id}' (run `musica assets scan`)")
    if asset["kind"] != "audio":
        raise AssetError(f"asset '{asset_id}' is a {asset['kind']}, not audio")
    roots = {r.label: r.path for r in load_roots()}
    try:
        real = Path(asset["abs_path"]).resolve(strict=True)
    except (OSError, RuntimeError) as e:
        raise AssetError(f"asset '{asset_id}' is missing on disk (rescan)") from e
    if not any(real.is_relative_to(p) for p in roots.values()):
        raise AssetError(f"asset '{asset_id}' is outside the allow-listed roots")
    return real


@lru_cache(maxsize=32)
def _load(path: str, mtime_ns: int, sr: int) -> npt.NDArray[np.float64]:
    with sf.SoundFile(path, mode="r") as f:
        src_sr = int(f.samplerate)
        frames = min(int(f.frames), int(MAX_ASSET_SECONDS * src_sr))
        x = f.read(frames=frames, dtype="float64", always_2d=True)
    mono = x.mean(axis=1)
    if src_sr != sr:
        g = math.gcd(src_sr, sr)
        mono = resample_poly(mono, sr // g, src_sr // g)
    out = np.asarray(mono, dtype=np.float64)
    out.setflags(write=False)
    return out


def load_asset(asset_id: str, sr: int) -> npt.NDArray[np.float64]:
    """Return the asset as mono float64 at `sr`, at most MAX_ASSET_SECONDS long."""
    if sr not in ALLOWED_SR:
        raise AssetError(f"unsupported sample rate {sr}")
    path = resolve_path(asset_id)
    try:
        st = path.stat()
        return _load(str(path), st.st_mtime_ns, sr).copy()
    except (RuntimeError, OSError, ValueError) as e:
        raise AssetError(f"cannot read asset '{asset_id}': {e}") from e

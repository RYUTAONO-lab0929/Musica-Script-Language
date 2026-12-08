"""Optional timbral-similarity hook. DISABLED by default.

MusicaScript ships no embedding model (no CLAP, no downloads). A caller may register an
embedder ``fn(mono: np.ndarray, sr: int) -> 1-D np.ndarray`` (e.g. a locally installed CLAP
wrapper); the result is the cosine similarity between the embeddings of two signals.

This is a *descriptive* distance between sounds. It is NEVER a quality score: it is labelled
as such in every result, it is not used by `evaluate.objective_deficit`, and the revise-loop
stop criteria never read it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np

from .validate import as_frames

LABEL = "timbral similarity: descriptive embedding cosine similarity, NOT a quality score"

Embedder = Callable[[np.ndarray, int], np.ndarray]

_embedder: tuple[str, Embedder] | None = None


def register_embedder(name: str, fn: Embedder | None) -> None:
    """Enable the hook with `fn` (or disable it with None)."""
    global _embedder
    _embedder = None if fn is None else (str(name), fn)


def enabled() -> bool:
    return _embedder is not None


def timbral_similarity(x: Any, reference: Any, sr: int) -> dict[str, Any]:
    """Similarity between `x` and `reference` (same sample rate), or a disabled record."""
    base: dict[str, Any] = {"label": LABEL, "is_quality_score": False}
    if _embedder is None:
        return {**base, "enabled": False, "similarity": None, "embedder": None}
    name, fn = _embedder
    a, sr = as_frames(x, sr)
    b, _ = as_frames(reference, sr)
    ea = np.asarray(fn(a.mean(axis=1), sr), dtype=np.float64).ravel()
    eb = np.asarray(fn(b.mean(axis=1), sr), dtype=np.float64).ravel()
    if ea.shape != eb.shape or ea.size == 0 or not np.all(np.isfinite(np.r_[ea, eb])):
        raise ValueError("embedder returned empty, mismatched or non-finite embeddings")
    denom = float(np.linalg.norm(ea) * np.linalg.norm(eb))
    sim = float(ea @ eb / denom) if denom > 0 else 0.0
    return {**base, "enabled": True, "similarity": round(sim, 4), "embedder": name}

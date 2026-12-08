"""Structural self-similarity of rendered audio.

Features are cepstral coefficients of log energies in log-spaced frequency bands (an
MFCC-like descriptor; no mel filterbank and no pitch-class folding, so nothing assumes
12-tone equal temperament). Frames are sampled at most `max_frames` times across the file,
so the self-similarity matrix is at most ``max_frames**2`` floats regardless of length.

Self-similarity is cosine similarity between frame features. The novelty curve is Foote's
checkerboard-kernel correlation along the diagonal (J. Foote, "Automatic audio segmentation
using a measure of audio novelty", Proc. IEEE ICME 2000). Peaks of the novelty curve are
reported as candidate segment boundaries. These are descriptive measurements; they do not
say whether a form is good.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy import signal
from scipy.fft import dct

from .validate import as_frames

MAX_FRAMES_HARD = 1024


def frame_features(
    m: np.ndarray,
    sr: int,
    max_frames: int = 512,
    nfft: int = 2048,
    n_bands: int = 40,
    n_coeffs: int = 13,
    min_hop_s: float = 0.1,
) -> tuple[np.ndarray, np.ndarray]:
    """(times_s, features[frames, n_coeffs]) for a mono float signal."""
    n = m.shape[0]
    if n < nfft:
        return np.zeros(0), np.zeros((0, n_coeffs))
    hop = max(int(min_hop_s * sr), (n - nfft) // max(1, max_frames - 1), 1)
    starts = np.arange(0, n - nfft + 1, hop)[:max_frames]
    win = np.hanning(nfft)
    freqs = np.fft.rfftfreq(nfft, 1 / sr)
    edges = np.geomspace(40.0, min(sr / 2, 16000.0), n_bands + 1)
    band_of = np.searchsorted(edges, freqs, side="right") - 1
    valid = (band_of >= 0) & (band_of < n_bands)
    feats = np.empty((len(starts), n_coeffs))
    for i, s in enumerate(starts):
        p = np.abs(np.fft.rfft(m[s : s + nfft] * win)) ** 2
        bands = np.bincount(band_of[valid], weights=p[valid], minlength=n_bands)
        c = dct(np.log(bands + 1e-10), type=2, norm="ortho")
        feats[i] = c[1 : n_coeffs + 1]  # drop c0 (overall level)
    times = (starts + nfft / 2) / sr
    return times, feats


def self_similarity(feats: np.ndarray) -> np.ndarray:
    """Cosine self-similarity in [-1, 1]."""
    norm = np.linalg.norm(feats, axis=1, keepdims=True)
    f = feats / np.maximum(norm, 1e-12)
    return np.clip(f @ f.T, -1.0, 1.0)


def novelty(ssm: np.ndarray, half_width: int) -> np.ndarray:
    """Foote novelty: correlate a Gaussian-tapered checkerboard kernel along the diagonal.
    The SSM is zero-padded at the edges; the result is normalised to max 1 (or all zeros)."""
    n = ssm.shape[0]
    L = max(1, int(half_width))
    idx = np.arange(-L, L) + 0.5
    g = np.exp(-0.5 * (idx / (0.5 * L)) ** 2)
    kernel = np.outer(g, g) * np.outer(np.sign(idx), np.sign(idx))
    pad = np.pad(ssm, L)
    nov = np.array([float((pad[i : i + 2 * L, i : i + 2 * L] * kernel).sum()) for i in range(n)])
    nov = np.maximum(nov, 0.0)
    return nov / nov.max() if nov.size and nov.max() > 0 else np.zeros(n)


def structure(
    x: Any,
    sr: int,
    max_frames: int = 512,
    kernel_s: float = 4.0,
    min_segment_s: float = 2.0,
    threshold: float = 0.3,
    max_boundaries: int = 32,
) -> dict[str, Any]:
    """Self-similarity summary and candidate segment boundaries (seconds).

    The SSM itself is not returned (it can be up to 1024x1024); `ssm_downsampled` is a
    <= 32x32 block-averaged copy, rounded to 3 decimals, for display.
    """
    a, sr = as_frames(x, sr)
    max_frames = max(8, min(int(max_frames), MAX_FRAMES_HARD))
    m = a.mean(axis=1)
    times, feats = frame_features(m, sr, max_frames=max_frames)
    result: dict[str, Any] = {
        "method": "cosine SSM of 13 cepstral coeffs (40 log bands, c0 dropped); Foote novelty",
        "frames": int(len(times)),
        "frame_hop_s": round(float(times[1] - times[0]), 4) if len(times) > 1 else None,
        "boundaries_s": [],
        "novelty_peaks": [],
        "mean_self_similarity": None,
        "ssm_downsampled": [],
    }
    if len(times) < 4:
        result["note"] = "too short for structure analysis"
        return result
    hop = float(times[1] - times[0])
    ssm = self_similarity(feats)
    L = max(2, min(int(round(kernel_s / 2 / hop)), len(times) // 4))
    nov = novelty(ssm, L)
    dist = max(1, int(round(min_segment_s / hop)))
    peaks, props = signal.find_peaks(nov, height=threshold, distance=dist)
    order = np.argsort(props["peak_heights"])[::-1][:max_boundaries]
    peaks = np.sort(peaks[order])
    # frame i's novelty marks the change between frames i-1 and i
    result["boundaries_s"] = [round(float(times[p] - hop / 2), 3) for p in peaks]
    result["novelty_peaks"] = [round(float(nov[p]), 3) for p in peaks]
    result["mean_self_similarity"] = round(float(ssm.mean()), 4)
    result["ssm_downsampled"] = _downsample(ssm, 32)
    result["kernel_half_width_frames"] = L
    return result


def _downsample(ssm: np.ndarray, size: int) -> list[list[float]]:
    n = ssm.shape[0]
    k = min(size, n)
    edges = np.linspace(0, n, k + 1).astype(int)
    out = [
        [
            round(float(ssm[edges[i] : edges[i + 1], edges[j] : edges[j + 1]].mean()), 3)
            for j in range(k)
        ]
        for i in range(k)
    ]
    return out

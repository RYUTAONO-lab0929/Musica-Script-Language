"""Input validation shared by the evaluation-v2 analysers (loudness, structure, evaluate).

Audio arrays are ``(samples,)`` (mono) or ``(samples, channels)``; this module never guesses a
transposed layout. Limits keep runtime and memory bounded.
"""

from __future__ import annotations

import numpy as np

MIN_SR = 8000
MAX_SR = 384_000
MAX_CHANNELS = 24
MAX_SECONDS = 3 * 3600.0  # 3 hours: hard cap on what the evaluators will process


class AudioInputError(ValueError):
    """The audio array or sample rate cannot be analysed."""


def check_sr(sr: object) -> int:
    if isinstance(sr, bool) or not isinstance(sr, int | np.integer):
        raise AudioInputError(f"sample rate must be an integer, got {type(sr).__name__}")
    if not MIN_SR <= int(sr) <= MAX_SR:
        raise AudioInputError(f"sample rate {sr} outside [{MIN_SR}, {MAX_SR}] Hz")
    return int(sr)


def as_frames(
    x: object,
    sr: object,
    *,
    allow_nonfinite: bool = False,
    max_seconds: float = MAX_SECONDS,
) -> tuple[np.ndarray, int]:
    """Return ``(float64 array of shape (n, ch), sr)`` or raise `AudioInputError`.

    Zero-length input is allowed (callers decide what an empty measurement means); NaN/Inf
    are rejected unless `allow_nonfinite`.
    """
    rate = check_sr(sr)
    a = np.asarray(x)
    if a.dtype.kind not in "fiu":
        raise AudioInputError(f"audio must be a real numeric array, got dtype {a.dtype}")
    if a.ndim == 1:
        a = a[:, None]
    if a.ndim != 2:
        raise AudioInputError(f"audio must be 1-D or 2-D (samples, channels), got {a.ndim}-D")
    if a.shape[1] < 1:
        raise AudioInputError("audio has zero channels")
    if a.shape[1] > MAX_CHANNELS:
        raise AudioInputError(
            f"{a.shape[1]} channels > {MAX_CHANNELS}; expected shape (samples, channels)"
        )
    if a.shape[0] > max_seconds * rate:
        raise AudioInputError(f"audio longer than {max_seconds:.0f} s cap")
    a = a.astype(np.float64, copy=False)
    if not allow_nonfinite and a.size and not np.all(np.isfinite(a)):
        raise AudioInputError("audio contains NaN or Inf")
    return a, rate

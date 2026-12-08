"""Programme loudness per Recommendation ITU-R BS.1770-5 (11/2023), Annex 1, with the
'EBU Mode' momentary / short-term maxima of EBU Tech 3341 (V4, Nov 2023, §2.1-2.2) and
Loudness Range of EBU Tech 3342 (V4, Nov 2023, §2 and its reference MATLAB function).

What is implemented (BS.1770-5 Annex 1):

* K-weighting = stage 1 shelving filter (Table 1) followed by stage 2 high-pass "RLB" filter
  (Table 2). The Recommendation publishes coefficients for 48 kHz only and says other rates
  need coefficients giving "the same response". For other rates the biquads are re-derived
  with the bilinear transform (``K = tan(pi f0 / fs)``) from the analog-prototype parameters
  used by libebur128 (f0, gain, Q below). At 48 kHz this reproduces Tables 1 and 2 to
  < 1e-8 (asserted in tests); at other rates the magnitude response is compared with the
  48 kHz filter in tests (see docs/evidence/27-eval-v2.md for the measured deviation).
* Mean square per channel over 400 ms gating blocks overlapping by 75 % (step 100 ms),
  channel-weighted sum (Table 3: L, R, C = 1.0; Ls, Rs = 1.41; LFE excluded),
  ``l = -0.691 + 10 log10(sum G_i z_i)``, absolute gate -70 LKFS, relative gate -10 LU.
* Block length is ``4 * round(0.1 * fs)`` samples so blocks tile into 100 ms hops; this equals
  ``round(0.4 * fs)`` for every fs divisible by 10 and differs by at most 2 samples otherwise.

Memory is bounded: the signal is filtered in chunks and only per-hop energies are kept.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from scipy import signal

from .validate import as_frames

# BS.1770-5 Annex 1, Table 1 (stage 1, 48 kHz) and Table 2 (stage 2, 48 kHz).
TABLE1_48K = {
    "b": (1.53512485958697, -2.69169618940638, 1.19839281085285),
    "a": (1.0, -1.69065929318241, 0.73248077421585),
}
TABLE2_48K = {"b": (1.0, -2.0, 1.0), "a": (1.0, -1.99004745483398, 0.99007225036621)}

# Analog-prototype parameters that reproduce Tables 1/2 at 48 kHz (as used by libebur128).
_SHELF_F0 = 1681.974450955533
_SHELF_GAIN_DB = 3.999843853973347
_SHELF_Q = 0.7071752369554196
_SHELF_VB_EXP = 0.4996667741545416
_HP_F0 = 38.13547087602444
_HP_Q = 0.5003270373238773

ABS_GATE_LKFS = -70.0
REL_GATE_LU = -10.0
LRA_REL_GATE_LU = -20.0  # EBU Tech 3342
LRA_PERCENTILES = (10.0, 95.0)
OFFSET = -0.691
_CHUNK_HOPS = 600  # 60 s of audio per filtering chunk


def k_weighting_sos(sr: int) -> np.ndarray:
    """Second-order sections (stage 1 shelf, stage 2 high-pass) for sample rate `sr`."""
    k = math.tan(math.pi * _SHELF_F0 / sr)
    vh = 10.0 ** (_SHELF_GAIN_DB / 20.0)
    vb = vh**_SHELF_VB_EXP
    a0 = 1.0 + k / _SHELF_Q + k * k
    shelf = [
        (vh + vb * k / _SHELF_Q + k * k) / a0,
        2.0 * (k * k - vh) / a0,
        (vh - vb * k / _SHELF_Q + k * k) / a0,
        1.0,
        2.0 * (k * k - 1.0) / a0,
        (1.0 - k / _SHELF_Q + k * k) / a0,
    ]
    k = math.tan(math.pi * _HP_F0 / sr)
    d = 1.0 + k / _HP_Q + k * k
    hp = [1.0, -2.0, 1.0, 1.0, 2.0 * (k * k - 1.0) / d, (1.0 - k / _HP_Q + k * k) / d]
    return np.array([shelf, hp], dtype=np.float64)


def default_channel_weights(n_channels: int) -> tuple[list[float], str]:
    """BS.1770-5 Table 3 weights for common layouts; otherwise 1.0 each (stated as assumed)."""
    if n_channels <= 3:
        return [1.0] * n_channels, "L/R/C (1.0 each)" if n_channels > 1 else "mono (1.0)"
    if n_channels == 5:
        return [1.0, 1.0, 1.0, 1.41, 1.41], "5.0 order L,R,C,Ls,Rs"
    if n_channels == 6:
        return [1.0, 1.0, 1.0, 0.0, 1.41, 1.41], "5.1 order L,R,C,LFE,Ls,Rs (LFE excluded)"
    return [1.0] * n_channels, f"{n_channels} channels, layout unknown: 1.0 each (assumed)"


@dataclass(frozen=True)
class Loudness:
    integrated_lufs: float | None
    momentary_max_lufs: float | None
    short_term_max_lufs: float | None
    loudness_range_lu: float | None
    gated_blocks: int
    total_blocks: int
    channel_weights: list[float]
    channel_layout: str
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("integrated_lufs", "momentary_max_lufs", "short_term_max_lufs"):
            if d[k] is not None:
                d[k] = round(d[k], 2)
        if d["loudness_range_lu"] is not None:
            d["loudness_range_lu"] = round(d["loudness_range_lu"], 2)
        return d


def _hop_energies(x: np.ndarray, sr: int, hop: int) -> np.ndarray:
    """Sum of squared K-weighted samples per complete hop, shape (n_hops, channels)."""
    sos = k_weighting_sos(sr)
    n_hops = x.shape[0] // hop
    out = np.zeros((n_hops, x.shape[1]))
    zi = np.zeros((sos.shape[0], 2, x.shape[1]))
    step = _CHUNK_HOPS * hop
    for h0 in range(0, n_hops, _CHUNK_HOPS):
        seg = x[h0 * hop : min(h0 * hop + step, n_hops * hop)]
        y, zi = signal.sosfilt(sos, seg, axis=0, zi=zi)
        k = seg.shape[0] // hop
        out[h0 : h0 + k] = (y[: k * hop] ** 2).reshape(k, hop, -1).sum(axis=1)
    return out


def _window_levels(e: np.ndarray, n_hops: int, length: int, w: np.ndarray) -> np.ndarray:
    """Loudness (LKFS) of sliding windows of `n_hops` hops, one per hop step."""
    if e.shape[0] < n_hops:
        return np.zeros(0)
    c = np.concatenate([np.zeros((1, e.shape[1])), np.cumsum(e, axis=0)])
    z = (c[n_hops:] - c[:-n_hops]) / length  # mean square per channel
    p = z @ w
    with np.errstate(divide="ignore"):
        return OFFSET + 10.0 * np.log10(p)


def _gated_mean(levels: np.ndarray, rel_gate: float) -> tuple[float | None, np.ndarray]:
    above_abs = levels[levels > ABS_GATE_LKFS]
    if above_abs.size == 0:
        return None, above_abs
    rel = 10.0 * np.log10(np.mean(10.0 ** (above_abs / 10.0))) + rel_gate
    return rel, above_abs[above_abs > rel]


def loudness(
    x: Any, sr: int, channel_weights: list[float] | tuple[float, ...] | None = None
) -> Loudness:
    """Integrated loudness (LUFS == LKFS), momentary/short-term maxima and LRA.

    `x` is ``(samples,)`` or ``(samples, channels)``. Values are None when there is too little
    signal (shorter than one 400 ms block / 3 s window) or everything is below the -70 LKFS
    absolute gate. NaN/Inf raise `AudioInputError`.
    """
    a, sr = as_frames(x, sr)
    if channel_weights is None:
        weights, layout = default_channel_weights(a.shape[1])
    else:
        weights, layout = [float(g) for g in channel_weights], "caller-supplied weights"
        if len(weights) != a.shape[1] or any(not math.isfinite(g) or g < 0 for g in weights):
            raise ValueError("channel_weights must be one finite, non-negative value per channel")
    w = np.asarray(weights)
    hop = max(1, round(0.1 * sr))
    e = _hop_energies(a, sr, hop)

    momentary = _window_levels(e, 4, 4 * hop, w)  # 400 ms blocks, 75 % overlap
    short = _window_levels(e, 30, 30 * hop, w)  # 3 s windows at 10 Hz
    total = int(momentary.size)
    integrated: float | None = None
    gated = 0
    _, kept = _gated_mean(momentary, REL_GATE_LU)
    if kept.size:
        # BS.1770 averages the gated blocks' mean squares (per channel, then weighted),
        # which equals the power mean of the gated block loudnesses.
        integrated = float(10.0 * np.log10(np.mean(10.0 ** (kept / 10.0))))
        gated = int(kept.size)
    lra: float | None = None
    _, st_kept = _gated_mean(short, LRA_REL_GATE_LU)
    if st_kept.size:
        lo, hi = _ebu_percentiles(st_kept)
        lra = float(hi - lo)
    finite_m = momentary[np.isfinite(momentary)]
    finite_s = short[np.isfinite(short)]
    note = ""
    if total == 0:
        note = "shorter than one 400 ms gating block"
    elif integrated is None:
        note = "all blocks below the -70 LKFS absolute gate"
    return Loudness(
        integrated_lufs=integrated,
        momentary_max_lufs=float(finite_m.max()) if finite_m.size else None,
        short_term_max_lufs=float(finite_s.max()) if finite_s.size else None,
        loudness_range_lu=lra,
        gated_blocks=gated,
        total_blocks=total,
        channel_weights=weights,
        channel_layout=layout,
        note=note,
    )


def _ebu_percentiles(v: np.ndarray) -> tuple[float, float]:
    """10th / 95th percentile exactly as in the EBU Tech 3342 reference MATLAB function
    (1-based index ``round((n-1) * p / 100 + 1)`` into the sorted values)."""
    s = np.sort(v)
    n = s.size

    def at(p: float) -> float:
        # MATLAB round() rounds halves away from zero; values here are positive.
        return float(s[int(math.floor((n - 1) * p / 100.0 + 1.0 + 0.5)) - 1])

    return at(LRA_PERCENTILES[0]), at(LRA_PERCENTILES[1])

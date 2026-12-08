"""Pure numpy/scipy DSP building blocks for the standalone runtime (no commercial code)."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from scipy import signal

F = NDArray[np.float64]
# A parameter value: a constant, or one value per output sample (a rendered control curve).
P = float | F

# Control-rate block for *recursive filter coefficients* (biquads, one-pole damping).
# Everything else that is modulated (FM index/ratio, mixes, gains, feedback, drive) is applied
# per sample with vectorized numpy. Coefficients of an IIR filter cannot change per sample
# without a per-sample Python loop, so they are recomputed once per block (sr/32 = 1.5 kHz at
# 48 kHz, 0.67 ms) from the curve value at the block centre while the filter state is carried
# across blocks. Runs of identical coefficients are filtered in a single call.
CONTROL_BLOCK = 32


def is_varying(v: P) -> bool:
    """True if `v` is a per-sample array that actually changes."""
    return isinstance(v, np.ndarray) and v.size > 1 and bool(np.ptp(v) > 0)


def scalar(v: P) -> float:
    """First value of a parameter (for code paths that only take constants)."""
    return float(v[0]) if isinstance(v, np.ndarray) else float(v)


def _col(v: P) -> P:
    """Broadcast a per-sample parameter against (n, ch) audio."""
    return v[:, None] if isinstance(v, np.ndarray) else v


def block_values(v: F, n: int, block: int = CONTROL_BLOCK) -> F:
    """One value per control block: the per-sample value at each block's centre."""
    centres = np.minimum(np.arange(0, n, block) + block // 2, n - 1)
    return np.asarray(v[centres], dtype=np.float64)


def tv_filter(x: F, b: F, a: F, block: int = CONTROL_BLOCK) -> F:
    """IIR filter whose coefficients change per block: b (nb, nb_taps), a (nb, na_taps).

    Filter state (transposed direct form II, as in scipy.signal.lfilter) is carried from block
    to block. Consecutive blocks with identical coefficients are processed in one call, so a
    curve that is constant over a region costs one lfilter call for that region.
    """
    n = x.shape[0]
    nb = b.shape[0]
    order = max(b.shape[1], a.shape[1]) - 1
    zi = np.zeros((order,) + tuple(x.shape[1:]))
    out = np.empty_like(x)
    coeffs = np.concatenate([b, a], axis=1)
    change = np.flatnonzero(np.any(np.diff(coeffs, axis=0) != 0, axis=1)) + 1
    bounds: list[int] = [0, *(int(i) for i in change), nb]
    for i0, i1 in zip(bounds[:-1], bounds[1:], strict=True):
        s, e = i0 * block, min(i1 * block, n)
        out[s:e], zi = signal.lfilter(b[i0], a[i0], x[s:e], axis=0, zi=zi)
    return out


def rbj_biquad(kind: str, fc: F, q: F | float, sr: int) -> tuple[F, F]:
    """Vectorised RBJ-cookbook low/high-pass coefficients, one row per cutoff value."""
    fc = np.clip(fc, 20.0, sr / 2 * 0.95)
    w0 = 2 * np.pi * fc / sr
    alpha = np.sin(w0) / (2 * np.asarray(q, dtype=np.float64))
    cw = np.cos(w0)
    if kind == "lowpass":
        b = np.stack([(1 - cw) / 2, 1 - cw, (1 - cw) / 2], axis=1)
    else:
        b = np.stack([(1 + cw) / 2, -(1 + cw), (1 + cw) / 2], axis=1)
    a = np.stack([1 + alpha, -2 * cw, 1 - alpha], axis=1)
    return b / a[:, :1], a / a[:, :1]


def envelope(n_sustain: int, n_total: int, sr: int, attack: float, release: float) -> F:
    """Linear attack, hold, linear release starting at n_sustain. Length n_total."""
    env = np.ones(n_total)
    a = min(int(attack * sr), n_sustain)
    if a > 0:
        env[:a] = np.linspace(0.0, 1.0, a, endpoint=False)
    r = n_total - n_sustain
    if r > 0:
        level = env[n_sustain - 1] if n_sustain > 0 else 0.0
        env[n_sustain:] = np.linspace(level, 0.0, r)
    # 2 ms de-click at both ends
    k = min(int(0.002 * sr), n_total // 2)
    if k > 0:
        env[:k] *= np.linspace(0, 1, k)
        env[-k:] *= np.linspace(1, 0, k)
    return env


def sine(freq: float, n: int, sr: int, phase: float = 0.0) -> F:
    t = np.arange(n) / sr
    return np.sin(2 * np.pi * freq * t + phase)


def additive(freq: float, n: int, sr: int, partials: list[float], inharm: float) -> F:
    t = np.arange(n) / sr
    out = np.zeros(n)
    norm = sum(abs(p) for p in partials) or 1.0
    for k, amp in enumerate(partials, start=1):
        fk = freq * k * np.sqrt(1 + inharm * k * k)
        if fk >= sr / 2 * 0.95 or amp == 0:
            continue
        out += amp * np.sin(2 * np.pi * fk * t + 0.37 * k)
    return np.asarray(out / norm, dtype=np.float64)


def _polyblep(t: F, dt: float) -> F:
    out = np.zeros_like(t)
    m1 = t < dt
    x = t[m1] / dt
    out[m1] = x + x - x * x - 1.0
    m2 = t > 1.0 - dt
    x = (t[m2] - 1.0) / dt
    out[m2] = x * x + x + x + 1.0
    return out


def oscillator(wave: str, freq: float, n: int, sr: int) -> F:
    dt = freq / sr
    ph = (np.arange(n) * dt) % 1.0
    if wave == "saw":
        return (2.0 * ph - 1.0) - _polyblep(ph, dt)
    sq = np.where(ph < 0.5, 1.0, -1.0) + _polyblep(ph, dt) - _polyblep((ph + 0.5) % 1.0, dt)
    if wave == "square":
        return sq
    tri = np.cumsum(sq) * (4 * dt)  # leaky-free integration of band-limited square
    tri -= np.mean(tri)
    peak = np.max(np.abs(tri)) or 1.0
    return tri / peak


def resonant_lowpass(x: F, sr: int, cutoff: P, resonance: P) -> F:
    if not (is_varying(cutoff) or is_varying(resonance)):
        fc = float(np.clip(scalar(cutoff), 20.0, sr / 2 * 0.95))
        q = 0.707 + scalar(resonance) * 12.0
        b, a = _rbj_lowpass(fc, q, sr)
        return signal.lfilter(b, a, x)
    n = x.shape[0]
    fcs = block_values(np.broadcast_to(np.asarray(cutoff, dtype=np.float64), (n,)), n)
    res = block_values(np.broadcast_to(np.asarray(resonance, dtype=np.float64), (n,)), n)
    bb, aa = rbj_biquad("lowpass", fcs, 0.707 + res * 12.0, sr)
    return tv_filter(x, bb, aa)


def _rbj_lowpass(fc: float, q: float, sr: int) -> tuple[F, F]:
    w0 = 2 * np.pi * fc / sr
    alpha = np.sin(w0) / (2 * q)
    cw = np.cos(w0)
    b = np.array([(1 - cw) / 2, 1 - cw, (1 - cw) / 2])
    a = np.array([1 + alpha, -2 * cw, 1 - alpha])
    return b / a[0], a / a[0]


def butter(x: F, sr: int, cutoff: P, kind: str) -> F:
    """2nd-order Butterworth low/high-pass. A varying cutoff uses the equivalent bilinear
    biquad (RBJ, Q = 1/sqrt(2)) with coefficients updated per control block."""
    if not is_varying(cutoff):
        fc = float(np.clip(scalar(cutoff), 20.0, sr / 2 * 0.95))
        sos = signal.butter(2, fc, btype=kind, fs=sr, output="sos")
        return signal.sosfilt(sos, x, axis=0)
    assert isinstance(cutoff, np.ndarray)
    bb, aa = rbj_biquad(kind, block_values(cutoff, x.shape[0]), 1 / np.sqrt(2), sr)
    return tv_filter(x, bb, aa)


def fm(freq: float, n: int, sr: int, ratio: P, index: P, index_decay: float) -> F:
    """Two-operator FM. `ratio` and `index` may be per-sample arrays (applied per sample)."""
    t = np.arange(n) / sr
    idx = index * (np.exp(-t / index_decay) if index_decay > 0 else 1.0)
    if isinstance(ratio, np.ndarray):
        # integrate the modulator frequency so a moving ratio has no phase jumps
        mod_phase = 2 * np.pi * freq / sr * (np.cumsum(ratio) - ratio)
    else:
        mod_phase = 2 * np.pi * freq * ratio * t
    return np.sin(2 * np.pi * freq * t + idx * np.sin(mod_phase))


def noise(color: str, n: int, rng: np.random.Generator) -> F:
    w = rng.standard_normal(n)
    if color == "white" or n < 4:
        return np.asarray(w / 3.0, dtype=np.float64)
    spec = np.fft.rfft(w)
    f = np.arange(len(spec), dtype=np.float64)
    f[0] = 1.0
    spec = spec / (np.sqrt(f) if color == "pink" else f)
    out = np.fft.irfft(spec, n)
    out -= out.mean()
    peak = np.max(np.abs(out)) or 1.0
    return out / peak * 0.8


def pluck(
    freq: float, n: int, sr: int, decay: float, brightness: float, rng: np.random.Generator
) -> F:
    period = max(2, int(round(sr / freq)))
    # per-period feedback gain so that amplitude falls 60 dB in `decay` seconds
    g = 10 ** (-3 * period / (sr * max(decay, 1e-3)))
    excite = np.zeros(n)
    burst = rng.uniform(-1, 1, min(period, n))
    if brightness < 1.0:
        burst = signal.lfilter([brightness + 0.05], [1, -(0.95 - brightness * 0.9)], burst)
    excite[: len(burst)] = burst
    y = excite.copy()
    P = period
    if P < n:
        y[P] += (g / 2) * y[0]  # the y[-1] term lies before the signal start (zero)
    for st in range(P + 1, n, P):
        e = min(st + P, n)
        y[st:e] += (g / 2) * (y[st - P : e - P] + y[st - P - 1 : e - P - 1])
    peak = np.max(np.abs(y)) or 1.0
    return y / peak


def granular(
    freq: float | None,
    n: int,
    sr: int,
    grain: P,
    density: P,
    jitter: P,
    spread: P,
    source: str,
    rng: np.random.Generator,
    material: F | None = None,
) -> F:
    """Returns stereo (n, 2). Grains are Hann-windowed, positions Poisson-distributed.

    Every parameter may be a per-sample array. `density` then drives an inhomogeneous Poisson
    process (candidates at the peak rate, thinned with probability density(t)/peak);
    `grain`, `jitter` and `spread` are read at each grain's onset (event rate).
    """
    out = np.zeros((n, 2))
    grain_s = np.asarray(grain, dtype=np.float64)
    g_min = max(8, int(float(np.min(grain_s)) * sr))
    dur = n / sr
    peak_density = float(np.max(density))
    count = rng.poisson(max(peak_density * dur, 1.0))
    starts = np.sort(rng.uniform(0, max(n - g_min, 1), count)).astype(int)
    if isinstance(density, np.ndarray):
        keep = rng.uniform(0, 1, len(starts)) * peak_density < density[starts]
        starts = starts[keep]
    base = freq or 440.0
    windows: dict[int, F] = {}

    def at(v: P, i: int) -> float:
        return float(v[i]) if isinstance(v, np.ndarray) else float(v)

    for s in starts:
        g_len = max(8, int(at(grain, s) * sr))
        win = windows.setdefault(g_len, np.asarray(np.hanning(g_len), dtype=np.float64))
        jit = at(jitter, s)
        if material is not None and len(material) > g_len:
            off = int(rng.uniform(0, len(material) - g_len))
            g = material[off : off + g_len]
        elif source == "noise":
            g = rng.standard_normal(g_len) * 0.4
        else:
            f = base * 2 ** (rng.normal(0, jit * 2.0) / 12) if jit else base
            g = np.sin(2 * np.pi * f * np.arange(g_len) / sr + rng.uniform(0, 2 * np.pi))
        # density-independent level
        g = g * win / np.sqrt(max(at(density, s) * g_len / sr, 1.0))
        p = np.clip(rng.normal(0, at(spread, s) * 0.6), -1, 1)
        theta = (p + 1) * np.pi / 4
        e = min(s + g_len, n)
        out[s:e, 0] += g[: e - s] * np.cos(theta)
        out[s:e, 1] += g[: e - s] * np.sin(theta)
    return out


# ---------------------------------------------------------------- block recursions
def feedback_comb(x: F, lag: int, g: P) -> F:
    """y[n] = x[n] + g[n]*y[n-lag], computed block-wise in O(n) numpy (lag >= 1).

    `g` may be a per-sample array: the recursion is exact per sample because each block only
    reads outputs that are at least `lag` samples old.
    """
    y = np.array(x, dtype=np.float64, copy=True)
    for s in range(lag, len(y), lag):
        e = min(s + lag, len(y))
        gs = g[s:e] if isinstance(g, np.ndarray) else g
        y[s:e] += gs * y[s - lag : e - lag]
    return y


def allpass(x: F, lag: int, g: float) -> F:
    """Schroeder allpass y[n] = -g x[n] + x[n-lag] + g y[n-lag]."""
    y = -g * x
    y[lag:] += x[:-lag] if lag < len(x) else 0
    for s in range(lag, len(y), lag):
        e = min(s + lag, len(y))
        y[s:e] += g * y[s - lag : e - lag]
    return y


# ---------------------------------------------------------------- effects (operate on (n, ch))
def reverb(x: F, sr: int, size: P, damp: P, mix: P) -> F:
    """Schroeder/Freeverb-style: parallel combs + series allpasses, decorrelated per channel.

    `size` (comb feedback) and `mix` act per sample; `damp` (a one-pole low-pass in the
    feedback-free wet path) is updated per control block.
    """
    combs = [1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617]
    aps = [556, 441, 341, 225]
    scale = sr / 44100
    fb = 0.7 + 0.28 * size
    n = x.shape[0]
    if is_varying(damp):
        assert isinstance(damp, np.ndarray)
        d = block_values(damp, n) * 0.8
        db, da = (1 - d)[:, None], np.stack([np.ones_like(d), -d], axis=1)
    out = np.zeros_like(x)
    for ch in range(x.shape[1]):
        spread = 23 * ch
        wet: F = np.zeros(n)
        for dl in combs:
            wet += feedback_comb(x[:, ch], int((dl + spread) * scale), fb)
        if is_varying(damp):
            wet = tv_filter(wet, db, da) / len(combs)
        else:
            dd = scalar(damp) * 0.8
            wet = signal.lfilter([1 - dd], [1, -dd], wet) / len(combs)
        for dl in aps:
            wet = allpass(wet, int((dl + spread) * scale), 0.5)
        out[:, ch] = wet
    return x * (1 - _col(mix)) + out * _col(mix)


def delay(x: F, sr: int, time: float, feedback: P, mix: P) -> F:
    """Feedback delay; `feedback` and `mix` may vary per sample (`time` is constant)."""
    D = max(1, int(time * sr))
    wet = np.zeros_like(x)
    wet[D:] = x[:-D] if D < len(x) else 0
    for ch in range(x.shape[1]):
        wet[:, ch] = feedback_comb(wet[:, ch], D, feedback)
    return x * (1 - _col(mix)) + wet * _col(mix)


def db_to_lin(v: P) -> P:
    if isinstance(v, np.ndarray):
        return np.asarray(10 ** (v / 20), dtype=np.float64)
    return float(10 ** (v / 20))


def gain(x: F, level_db: P) -> F:
    return x * _col(db_to_lin(level_db))


def saturate(x: F, drive_db: P, mix: P) -> F:
    g = _col(db_to_lin(drive_db))
    wet = np.tanh(x * g) / np.tanh(g)
    return x * (1 - _col(mix)) + wet * _col(mix)

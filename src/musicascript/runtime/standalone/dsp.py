"""Pure numpy/scipy DSP building blocks for the standalone runtime (no commercial code)."""

from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import signal

F = NDArray[np.float64]
# A parameter value: a constant, or one value per output sample (a rendered control curve).
P = float | F


@dataclass(frozen=True)
class BlockCurve:
    """A control curve already evaluated once per control block (see CONTROL_BLOCK).

    Used for parameters that only enter filter coefficients, so no full-length per-sample
    array is materialised for them."""

    values: F


# Block-rate parameter: constant, per-sample array, or per-block values.
PB = float | F | BlockCurve

# Control-rate block for *recursive filter coefficients* (biquads, one-pole damping).
# Everything else that is modulated (FM index/ratio, mixes, gains, feedback, drive) is applied
# per sample with vectorized numpy. Coefficients of an IIR filter cannot change per sample
# without a per-sample Python loop, so they are recomputed once per block (sr/32 = 1.5 kHz at
# 48 kHz, 0.67 ms) from the curve value at the block centre. Biquads are run with
# scipy.signal.lfilter, but at each coefficient change the state is carried through the
# equivalent topology-preserving-transform state-variable filter (TPT SVF): the SVF
# integrator states are kept and re-expressed as the new coefficients' lfilter state.
# The SVF is well-behaved under modulation, so even 20 Hz <-> 20 kHz jumps at high Q stay
# near the static filters' level (carrying the raw lfilter state gave +19 dB transients).
CONTROL_BLOCK = 32
_DEADLINE_EVERY = 512  # loop iterations between wall-clock checks


class DeadlineExceeded(RuntimeError):
    """A DSP loop ran past the caller's wall-clock deadline."""


def check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise DeadlineExceeded("render exceeded wall-clock limit")


def _values(v: PB) -> F | None:
    if isinstance(v, BlockCurve):
        return v.values
    return v if isinstance(v, np.ndarray) else None


def is_varying(v: PB) -> bool:
    """True if `v` is an array (per sample or per block) that actually changes."""
    arr = _values(v)
    return arr is not None and arr.size > 1 and bool(np.ptp(arr) > 0)


def scalar(v: PB) -> float:
    """First value of a parameter (for code paths that only take constants)."""
    arr = _values(v)
    return float(arr[0]) if arr is not None else float(v)  # type: ignore[arg-type]


def _col(v: P) -> P:
    """Broadcast a per-sample parameter against (n, ch) audio."""
    return v[:, None] if isinstance(v, np.ndarray) else v


def n_blocks(n: int, block: int = CONTROL_BLOCK) -> int:
    return (n + block - 1) // block


def block_centres(n: int, block: int = CONTROL_BLOCK) -> NDArray[np.int64]:
    """Sample index of each control block's centre (clipped to the signal)."""
    return np.minimum(np.arange(0, n, block) + block // 2, n - 1)


def block_values(v: PB, n: int, block: int = CONTROL_BLOCK) -> F:
    """One value per control block: the value at each block's centre."""
    if isinstance(v, BlockCurve):
        return np.asarray(v.values[: n_blocks(n, block)], dtype=np.float64)
    if isinstance(v, np.ndarray):
        return np.asarray(v[block_centres(n, block)], dtype=np.float64)
    return np.full(n_blocks(n, block), float(v))


def _state_from_history(b: F, a: F, x: F, y: F, s: int, order: int) -> F:
    """lfilter (DF2T) state that continues filtering at sample `s` with coefficients (b, a)
    as if they had always been used on the actual past input x[:s] and output y[:s]
    (vectorised scipy.signal.lfiltic over channels)."""
    bb = np.zeros(order + 1)
    aa = np.zeros(order + 1)
    bb[: len(b)] = b
    aa[: len(a)] = a
    zi = np.zeros((order, *x.shape[1:]))
    for m in range(order):
        for k in range(m + 1, order + 1):
            j = s - (k - m)
            if j >= 0:
                zi[m] += bb[k] * x[j] - aa[k] * y[j]
    return zi


def tv_filter(x: F, b: F, a: F, block: int = CONTROL_BLOCK, deadline: float | None = None) -> F:
    """Generic IIR filter whose coefficients change per block: b (nb, nb_taps), a (nb, na_taps)
    with a[:, 0] == 1 (used for the reverb's one-pole damping). Consecutive blocks with
    identical coefficients are processed in one lfilter call; at each change the state is
    rebuilt from past input/output (direct-form-I semantics). Biquads use `tv_biquad`."""
    n = x.shape[0]
    nb = b.shape[0]
    order = max(b.shape[1], a.shape[1]) - 1
    out = np.empty_like(x)
    coeffs = np.concatenate([b, a], axis=1)
    change = np.flatnonzero(np.any(np.diff(coeffs, axis=0) != 0, axis=1)) + 1
    bounds: list[int] = [0, *(int(i) for i in change), nb]
    for i, (i0, i1) in enumerate(zip(bounds[:-1], bounds[1:], strict=True)):
        if i % _DEADLINE_EVERY == 0:
            check_deadline(deadline)
        s, e = i0 * block, min(i1 * block, n)
        zi = _state_from_history(b[i0], a[i0], x, out, s, order)
        out[s:e], _ = signal.lfilter(b[i0], a[i0], x[s:e], axis=0, zi=zi)
    return out


def _svf_observability(kind: str, fc: F, q: F, sr: int) -> F:
    """Stack of [C; C A] (shape (m, 2, 2)) of the TPT SVF (states ic1, ic2) whose low/high-pass
    output equals the RBJ biquad with the same fc and Q (both: prewarped bilinear transform)."""
    g = np.tan(np.pi * fc / sr)
    k = 1.0 / q
    a1 = 1.0 / (1.0 + g * (g + k))
    a2 = g * a1
    a3 = g * a2
    A = np.stack(
        [np.stack([2 * a1 - 1, -2 * a2], axis=-1), np.stack([2 * a2, 1 - 2 * a3], axis=-1)],
        axis=-2,
    )
    if kind == "lowpass":  # lp = v2
        C = np.stack([a2, 1 - a3], axis=-1)
    else:  # hp = x - k v1 - v2
        C = np.stack([-k * a1 - a2, k * a2 - (1 - a3)], axis=-1)
    return np.stack([C, np.einsum("mi,mij->mj", C, A)], axis=-2)


def tv_biquad(
    x: F,
    kind: str,
    fc: F,
    q: F | float,
    sr: int,
    block: int = CONTROL_BLOCK,
    deadline: float | None = None,
) -> F:
    """Low/high-pass biquad with per-block cutoff `fc` and Q (one value per block).

    Runs of identical coefficients use one lfilter call. At a change, the lfilter (DF2T)
    state z is mapped to SVF states s = O_svf^-1 O_df z of the old filter and back with the
    new filter's matrices, so the SVF's integrator states are continuous across the change.
    The (2, 2) state maps of all changes are computed in one batched numpy call.
    """
    n = x.shape[0]
    fc = np.clip(fc, 20.0, sr / 2 * 0.95)
    qs = np.broadcast_to(np.asarray(q, dtype=np.float64), fc.shape)
    b, a = rbj_biquad(kind, fc, qs, sr)
    nb = b.shape[0]
    coeffs = np.concatenate([b, a], axis=1)
    change = np.flatnonzero(np.any(np.diff(coeffs, axis=0) != 0, axis=1)) + 1
    starts = np.concatenate([[0], change]).astype(np.int64)
    bounds: list[int] = [*(int(i) for i in starts), nb]
    # observability matrices of both realisations at each segment start
    o_df = np.zeros((len(starts), 2, 2))
    o_df[:, 0, 0] = 1.0
    o_df[:, 1, 0] = -a[starts, 1]
    o_df[:, 1, 1] = 1.0
    o_svf = _svf_observability(kind, fc[starts], qs[starts], sr)
    # state map from segment j-1 to segment j: O_df_j^-1 O_svf_j O_svf_{j-1}^-1 O_df_{j-1}
    to_svf = np.linalg.solve(o_svf, o_df)  # s = to_svf @ z
    from_svf = np.linalg.solve(o_df, o_svf)  # z = from_svf @ s
    maps = from_svf[1:] @ to_svf[:-1]
    out = np.empty_like(x)
    z = np.zeros((2, *x.shape[1:]))
    for i, (i0, i1) in enumerate(zip(bounds[:-1], bounds[1:], strict=True)):
        if i % _DEADLINE_EVERY == 0:
            check_deadline(deadline)
        if i > 0:
            z = (maps[i - 1] @ z.reshape(2, -1)).reshape(z.shape)
        s, e = i0 * block, min(i1 * block, n)
        out[s:e], z = signal.lfilter(b[i0], a[i0], x[s:e], axis=0, zi=z)
        z[np.abs(z) < 1e-30] = 0.0  # flush denormals in the carried state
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


def additive_partials(
    freq: float, sr: int, partials: list[float], inharm: float
) -> list[tuple[int, float, float]]:
    """(number k, amplitude, frequency) of the partials `additive` synthesises: those with a
    non-zero amplitude below the Nyquist frequency sr/2. sr/2 is the threshold of every synth's
    Nyquist guard (#147; it was 0.95 x sr/2 here before)."""
    out: list[tuple[int, float, float]] = []
    for k, amp in enumerate(partials, start=1):
        fk = freq * k * np.sqrt(1 + inharm * k * k)
        if fk >= sr / 2 or amp == 0:
            continue
        out.append((k, amp, fk))
    return out


def additive(freq: float, n: int, sr: int, partials: list[float], inharm: float) -> F:
    t = np.arange(n) / sr
    out = np.zeros(n)
    norm = sum(abs(p) for p in partials) or 1.0
    for k, amp, fk in additive_partials(freq, sr, partials, inharm):
        out += amp * np.sin(2 * np.pi * fk * t + 0.37 * k)
    return np.asarray(out / norm, dtype=np.float64)


def fade_gate(off: NDArray[np.bool_], width: int) -> F:
    """1 where `off` is False and 0 where it is True, with a linear ramp of `width` samples in
    the `True`-free stretch next to each `off` run, so a gain multiplied by it reaches 0
    exactly where `off` begins instead of jumping there (the FM Nyquist guard, #147)."""
    n = off.size
    idx = np.flatnonzero(off)
    if idx.size == 0:
        return np.ones(n)
    pos = np.arange(n)
    j = np.searchsorted(idx, pos)  # first off sample at or after pos
    nxt = np.where(j < idx.size, idx[np.minimum(j, idx.size - 1)] - pos, n)
    prv = np.where(j > 0, pos - idx[np.maximum(j - 1, 0)], n)
    return np.asarray(np.clip(np.minimum(nxt, prv) / max(1, width), 0.0, 1.0), dtype=np.float64)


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


def resonant_lowpass(x: F, sr: int, cutoff: PB, resonance: PB, deadline: float | None = None) -> F:
    if not (is_varying(cutoff) or is_varying(resonance)):
        fc = float(np.clip(scalar(cutoff), 20.0, sr / 2 * 0.95))
        q = 0.707 + scalar(resonance) * 12.0
        b, a = _rbj_lowpass(fc, q, sr)
        return signal.lfilter(b, a, x)
    n = x.shape[0]
    fcs, res = block_values(cutoff, n), block_values(resonance, n)
    return tv_biquad(x, "lowpass", fcs, 0.707 + res * 12.0, sr, deadline=deadline)


def _rbj_lowpass(fc: float, q: float, sr: int) -> tuple[F, F]:
    w0 = 2 * np.pi * fc / sr
    alpha = np.sin(w0) / (2 * q)
    cw = np.cos(w0)
    b = np.array([(1 - cw) / 2, 1 - cw, (1 - cw) / 2])
    a = np.array([1 + alpha, -2 * cw, 1 - alpha])
    return b / a[0], a / a[0]


def butter(x: F, sr: int, cutoff: PB, kind: str, deadline: float | None = None) -> F:
    """2nd-order Butterworth low/high-pass. A varying cutoff uses the equivalent bilinear
    biquad (RBJ, Q = 1/sqrt(2)) with coefficients updated per control block."""
    if not is_varying(cutoff):
        fc = float(np.clip(scalar(cutoff), 20.0, sr / 2 * 0.95))
        sos = signal.butter(2, fc, btype=kind, fs=sr, output="sos")
        return signal.sosfilt(sos, x, axis=0)
    fcs = block_values(cutoff, x.shape[0])
    return tv_biquad(x, kind, fcs, 1 / np.sqrt(2), sr, deadline=deadline)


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
    # a period longer than the note never feeds back; bounding it keeps a sub-audio or
    # denormal freq (IR allows any 0 < freq, sr / freq can be inf) from overflowing int()
    period = max(2, int(round(min(sr / freq, n + 1))))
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
    if is_varying(density):
        assert isinstance(density, np.ndarray)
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
        g = g * win / np.sqrt(max(at(density, s) * at(grain, s), 1.0))
        p = np.clip(rng.normal(0, at(spread, s) * 0.6), -1, 1)
        theta = (p + 1) * np.pi / 4
        e = min(s + g_len, n)
        out[s:e, 0] += g[: e - s] * np.cos(theta)
        out[s:e, 1] += g[: e - s] * np.sin(theta)
    return out


# ---------------------------------------------------------------- block recursions
def feedback_comb(x: F, lag: int, g: P, deadline: float | None = None) -> F:
    """y[n] = x[n] + g[n]*y[n-lag], computed block-wise in O(n) numpy (lag >= 1).

    `g` may be a per-sample array: the recursion is exact per sample because each block only
    reads outputs that are at least `lag` samples old.
    """
    y = np.array(x, dtype=np.float64, copy=True)
    for i, s in enumerate(range(lag, len(y), lag)):
        if i % _DEADLINE_EVERY == 0:
            check_deadline(deadline)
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
def reverb(x: F, sr: int, size: P, damp: PB, mix: P, deadline: float | None = None) -> F:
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
        d = block_values(damp, n) * 0.8
        db, da = (1 - d)[:, None], np.stack([np.ones_like(d), -d], axis=1)
    out = np.zeros_like(x)
    for ch in range(x.shape[1]):
        spread = 23 * ch
        wet: F = np.zeros(n)
        for dl in combs:
            wet += feedback_comb(x[:, ch], int((dl + spread) * scale), fb, deadline)
        if is_varying(damp):
            wet = tv_filter(wet, db, da, deadline=deadline) / len(combs)
        else:
            dd = scalar(damp) * 0.8
            wet = signal.lfilter([1 - dd], [1, -dd], wet) / len(combs)
        for dl in aps:
            wet = allpass(wet, int((dl + spread) * scale), 0.5)
        out[:, ch] = wet
    return x * (1 - _col(mix)) + out * _col(mix)


def delay(x: F, sr: int, time: float, feedback: P, mix: P, deadline: float | None = None) -> F:
    """Feedback delay; `feedback` and `mix` may vary per sample (`time` is constant)."""
    D = max(1, int(time * sr))
    wet = np.zeros_like(x)
    wet[D:] = x[:-D] if D < len(x) else 0
    for ch in range(x.shape[1]):
        wet[:, ch] = feedback_comb(wet[:, ch], D, feedback, deadline)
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

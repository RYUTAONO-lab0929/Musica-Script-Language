"""Pure numpy/scipy DSP building blocks for the standalone runtime (no commercial code)."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from scipy import signal

F = NDArray[np.float64]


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


def resonant_lowpass(x: F, sr: int, cutoff: float, resonance: float) -> F:
    cutoff = float(np.clip(cutoff, 20.0, sr / 2 * 0.95))
    q = 0.707 + resonance * 12.0
    b, a = _rbj_lowpass(cutoff, q, sr)
    return signal.lfilter(b, a, x)


def _rbj_lowpass(fc: float, q: float, sr: int) -> tuple[F, F]:
    w0 = 2 * np.pi * fc / sr
    alpha = np.sin(w0) / (2 * q)
    cw = np.cos(w0)
    b = np.array([(1 - cw) / 2, 1 - cw, (1 - cw) / 2])
    a = np.array([1 + alpha, -2 * cw, 1 - alpha])
    return b / a[0], a / a[0]


def butter(x: F, sr: int, cutoff: float, kind: str) -> F:
    cutoff = float(np.clip(cutoff, 20.0, sr / 2 * 0.95))
    sos = signal.butter(2, cutoff, btype=kind, fs=sr, output="sos")
    return signal.sosfilt(sos, x, axis=0)


def fm(freq: float, n: int, sr: int, ratio: float, index: float, index_decay: float) -> F:
    t = np.arange(n) / sr
    idx = index * (np.exp(-t / index_decay) if index_decay > 0 else 1.0)
    mod = np.sin(2 * np.pi * freq * ratio * t)
    return np.sin(2 * np.pi * freq * t + idx * mod)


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
    grain: float,
    density: float,
    jitter: float,
    spread: float,
    source: str,
    rng: np.random.Generator,
    material: F | None = None,
) -> F:
    """Returns stereo (n, 2). Grains are Hann-windowed, positions Poisson-distributed."""
    out = np.zeros((n, 2))
    g_len = max(8, int(grain * sr))
    win = np.hanning(g_len)
    dur = n / sr
    count = rng.poisson(max(density * dur, 1.0))
    starts = np.sort(rng.uniform(0, max(n - g_len, 1), count)).astype(int)
    base = freq or 440.0
    for s in starts:
        if material is not None and len(material) > g_len:
            off = int(rng.uniform(0, len(material) - g_len))
            g = material[off : off + g_len]
        elif source == "noise":
            g = rng.standard_normal(g_len) * 0.4
        else:
            f = base * 2 ** (rng.normal(0, jitter * 2.0) / 12) if jitter else base
            g = np.sin(2 * np.pi * f * np.arange(g_len) / sr + rng.uniform(0, 2 * np.pi))
        g = g * win
        p = np.clip(rng.normal(0, spread * 0.6), -1, 1)
        theta = (p + 1) * np.pi / 4
        e = min(s + g_len, n)
        out[s:e, 0] += g[: e - s] * np.cos(theta)
        out[s:e, 1] += g[: e - s] * np.sin(theta)
    # density-independent level
    norm = np.sqrt(max(density * grain, 1.0))
    return out / norm


# ---------------------------------------------------------------- block recursions
def feedback_comb(x: F, lag: int, g: float) -> F:
    """y[n] = x[n] + g*y[n-lag], computed block-wise in O(n) numpy (lag >= 1)."""
    y = np.array(x, dtype=np.float64, copy=True)
    for s in range(lag, len(y), lag):
        e = min(s + lag, len(y))
        y[s:e] += g * y[s - lag : e - lag]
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
def reverb(x: F, sr: int, size: float, damp: float, mix: float) -> F:
    """Schroeder/Freeverb-style: parallel combs + series allpasses, decorrelated per channel."""
    combs = [1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617]
    aps = [556, 441, 341, 225]
    scale = sr / 44100
    fb = 0.7 + 0.28 * size
    out = np.zeros_like(x)
    for ch in range(x.shape[1]):
        spread = 23 * ch
        wet: F = np.zeros(x.shape[0])
        for d in combs:
            wet += feedback_comb(x[:, ch], int((d + spread) * scale), fb)
        wet = signal.lfilter([1 - damp * 0.8], [1, -damp * 0.8], wet) / len(combs)
        for d in aps:
            wet = allpass(wet, int((d + spread) * scale), 0.5)
        out[:, ch] = wet
    return x * (1 - mix) + out * mix


def delay(x: F, sr: int, time: float, feedback: float, mix: float) -> F:
    D = max(1, int(time * sr))
    wet = np.zeros_like(x)
    wet[D:] = x[:-D] if D < len(x) else 0
    for ch in range(x.shape[1]):
        wet[:, ch] = feedback_comb(wet[:, ch], D, feedback)
    return x * (1 - mix) + wet * mix


def saturate(x: F, drive_db: float, mix: float) -> F:
    g = 10 ** (drive_db / 20)
    wet = np.tanh(x * g) / np.tanh(g)
    return x * (1 - mix) + wet * mix

"""Audio analysis of *rendered audio* (not of the score).

These are measurements, not judgements of artistic quality.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
from scipy import signal


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1) if x.ndim == 2 else x


def dbfs(v: float) -> float | None:
    return float(20 * np.log10(v)) if v > 0 else None


def true_peak(x: np.ndarray, oversample: int = 4, block: int = 1 << 18) -> float:
    """4x oversampled peak (approximation of ITU-R BS.1770 true peak).

    Long signals are oversampled in blocks of `block` input samples with a 64-sample margin on
    each side (far longer than the polyphase filter's reach), so memory stays bounded and
    the result matches the one-shot computation."""
    n = x.shape[0]
    if n <= block:
        y = signal.resample_poly(x, oversample, 1, axis=0)
        return float(np.max(np.abs(y))) if y.size else 0.0
    margin = 64
    peak = 0.0
    for s in range(0, n, block):
        lo, hi = max(0, s - margin), min(n, s + block + margin)
        y = signal.resample_poly(x[lo:hi], oversample, 1, axis=0)
        k0 = (s - lo) * oversample
        k1 = k0 + min(block, n - s) * oversample
        peak = max(peak, float(np.max(np.abs(y[k0:k1]))))
    return peak


def spectrum_peaks(x: np.ndarray, sr: int, n_peaks: int = 8, fmin: float = 20.0) -> list[float]:
    m = _mono(x)
    if len(m) == 0:
        return []
    n = 1 << int(np.ceil(np.log2(min(len(m), sr * 8))))
    seg = m[:n] if len(m) >= n else np.pad(m, (0, n - len(m)))
    spec = np.abs(np.fft.rfft(seg * np.hanning(n)))
    freqs = np.fft.rfftfreq(n, 1 / sr)
    spec[freqs < fmin] = 0
    idx, _ = signal.find_peaks(spec, distance=max(1, int(10 / (sr / n))))
    top = idx[np.argsort(spec[idx])[::-1][:n_peaks]]
    return sorted(float(freqs[i]) for i in top)


def has_frequency(
    x: np.ndarray, sr: int, freq: float, tol_cents: float = 15.0, rel_db: float = -30.0
) -> bool:
    """True if there is a spectral peak within tol_cents of `freq` above rel_db of the maximum."""
    m = _mono(x)
    n = 1 << int(np.ceil(np.log2(max(len(m), 2))))
    spec = np.abs(np.fft.rfft(np.pad(m, (0, n - len(m))) * np.hanning(n)))
    freqs = np.fft.rfftfreq(n, 1 / sr)
    lo, hi = freq * 2 ** (-tol_cents / 1200), freq * 2 ** (tol_cents / 1200)
    band = spec[(freqs >= lo) & (freqs <= hi)]
    if band.size == 0:
        return False
    return bool(20 * np.log10(band.max() / (spec.max() + 1e-12) + 1e-12) >= rel_db)


def onsets(x: np.ndarray, sr: int, hop: int = 512) -> list[float]:
    """Spectral-flux onset times in seconds."""
    m = _mono(x)
    if len(m) < 2048:
        return []
    pre = 2048  # leading silence so an attack at t=0 is a detectable rise
    _, t, Z = signal.stft(
        np.concatenate([np.zeros(pre), m]), sr, nperseg=2048, noverlap=2048 - hop, boundary=None
    )
    t = t - pre / sr
    mag = np.log1p(np.abs(Z))
    flux = np.maximum(np.diff(mag, axis=1), 0).sum(axis=0)
    if flux.max() <= 0:
        return []
    flux = flux / flux.max()
    thr = np.median(flux) + 0.15
    peaks, _ = signal.find_peaks(flux, height=thr, distance=max(1, int(0.05 * sr / hop)))
    return [max(0.0, float(t[p + 1])) for p in peaks]


# `true_peak` oversamples at most this many input frames at once (its `block` plus margins).
_TRUE_PEAK_SPAN = (1 << 18) + 128


def analysis_peak_bytes(n_frames: int, channels: int) -> int:
    """Conservative peak of the temporary memory `analyze` / `evaluate.evaluate` allocate for a
    float64 signal of `n_frames` x `channels` (#188), the input itself not included.

    Measured with tracemalloc (2-30 s, 1-16 channels, 48 kHz): about 16 full-length mono
    buffers (the mono mix, its squares, windowed FFT, the STFT for flux and for onsets), one
    full-length copy per channel (`abs(x)`, `isfinite`) and the 4x oversampled true-peak
    block with its absolute value, which covers the whole signal when it is shorter than one
    block (hence up to 8.3 x the input at 16 channels, 16 x at one). This bound is 17 mono
    buffers + per channel 1 full-length + 8 true-peak-span buffers; it is 1.2-2.5 x the
    measured peaks."""
    span = min(n_frames, _TRUE_PEAK_SPAN)
    return 8 * (17 * n_frames + channels * (n_frames + 8 * span))


def analyze(x: np.ndarray, sr: int) -> dict[str, Any]:
    if x.ndim == 1:
        x = x[:, None]
    m = _mono(x)
    n = len(m)
    peak = float(np.max(np.abs(x))) if n else 0.0
    rms = float(np.sqrt(np.mean(m**2))) if n else 0.0
    frame = max(1, int(0.05 * sr))
    frames = m[: n // frame * frame].reshape(-1, frame) if n >= frame else m[None, :]
    frms = np.sqrt((frames**2).mean(axis=1))
    silent = frms < 10 ** (-60 / 20)
    active = frms[~silent]
    spec = np.abs(np.fft.rfft(m * np.hanning(n))) if n else np.zeros(1)
    freqs = np.fft.rfftfreq(n, 1 / sr) if n else np.zeros(1)
    centroid = float((spec * freqs).sum() / (spec.sum() + 1e-12))
    corr = None
    if x.shape[1] >= 2 and np.std(x[:, 0]) > 0 and np.std(x[:, 1]) > 0:
        corr = float(np.corrcoef(x[:, 0], x[:, 1])[0, 1])
    _, _, Z = signal.stft(m, sr, nperseg=2048) if n >= 2048 else (None, None, np.zeros((1, 1)))
    mag = np.abs(Z)
    flux = (
        float(np.mean(np.sqrt((np.diff(mag, axis=1) ** 2).sum(axis=0))))
        if mag.shape[1] > 1
        else 0.0
    )
    return {
        "duration_s": n / sr,
        "channels": int(x.shape[1]),
        "sample_rate": sr,
        "finite": bool(np.all(np.isfinite(x))),
        "peak_dbfs": dbfs(peak),
        "true_peak_dbfs": dbfs(true_peak(x)),
        "rms_dbfs": dbfs(rms),
        "crest_factor_db": (dbfs(peak) or 0) - (dbfs(rms) or 0) if rms > 0 else None,
        "dynamic_range_db": float(
            20 * np.log10(np.percentile(active, 95) / max(np.percentile(active, 10), 1e-9))
        )
        if active.size > 4
        else None,
        "silence_ratio": float(silent.mean()) if silent.size else 1.0,
        "spectral_centroid_hz": centroid,
        "spectral_flux": flux,
        "stereo_correlation": corr,
        "onset_count": len(onsets(x, sr)),
        "dominant_frequencies_hz": [round(f, 2) for f in spectrum_peaks(x, sr)],
        "channel_rms_dbfs": [
            dbfs(float(np.sqrt(np.mean(x[:, c] ** 2)))) for c in range(x.shape[1])
        ],
    }


def spectrogram(
    x: np.ndarray, sr: int, max_frames: int = 256, n_bands: int = 96, **kw: Any
) -> dict[str, Any]:
    """Compact log-frequency magnitude spectrogram of an in-memory signal, for display.

    See `_spectrogram` for the method. `spectrogram_file` gives the same result for a sound
    file while reading only the windows it needs (bounded memory for long files).
    """
    m = _mono(x if x.ndim == 2 else x[:, None])
    nfft = int(kw.get("nfft", 2048))
    padded = np.pad(m, (0, nfft))

    def read(start: int, count: int) -> np.ndarray:
        return padded[start : start + count]

    return _spectrogram(read, len(m), sr, max_frames, n_bands, **kw)


class AnalysisCancelled(Exception):
    """Raised by `spectrogram_file` when its `should_stop` callback returns true."""


def spectrogram_file(
    path: str,
    max_frames: int = 256,
    n_bands: int = 96,
    should_stop: Callable[[], bool] | None = None,
    **kw: Any,
) -> dict[str, Any]:
    """`spectrogram` for a sound file, reading at most max_frames * windows_per_frame windows.
    `should_stop` is polled before each window is read; when it returns true the computation
    is abandoned with `AnalysisCancelled` (the API uses it to drop a superseded request)."""
    import soundfile as sf

    with sf.SoundFile(path) as f:
        n, sr = f.frames, f.samplerate

        def read(start: int, count: int) -> np.ndarray:
            if should_stop is not None and should_stop():
                raise AnalysisCancelled
            f.seek(min(start, n))
            block = f.read(count, dtype="float32", always_2d=True).mean(axis=1)
            return np.pad(block, (0, count - len(block)))

        return _spectrogram(read, n, sr, max_frames, n_bands, **kw)


def _spectrogram(
    read: Any,
    n: int,
    sr: int,
    max_frames: int = 256,
    n_bands: int = 96,
    fmin: float = 20.0,
    nfft: int = 2048,
    windows_per_frame: int = 4,
) -> dict[str, Any]:
    """The signal (mono) is split into at most `max_frames` equal time columns. Each column
    averages the power of up to `windows_per_frame` Hann windows of `nfft` samples spread
    evenly across it, so long files stay cheap: this is an overview, not every-sample STFT.
    Power is then summed into `n_bands` log-spaced bands from `fmin` to Nyquist and returned
    in dB relative to full scale (a full-scale sine is about 0 dB), rounded to 0.1 dB.
    """
    edges = np.geomspace(fmin, sr / 2, n_bands + 1)
    freqs = np.fft.rfftfreq(nfft, 1 / sr)
    band_of = np.searchsorted(edges, freqs, side="right") - 1
    valid = (band_of >= 0) & (band_of < n_bands)
    win = np.hanning(nfft)
    norm = (win.sum() / 2) ** 2  # full-scale sine peak bin -> power 1
    n_frames = int(min(max_frames, max(1, n // (nfft // 2)))) if n else 0
    db: list[list[float]] = []
    times: list[float] = []
    for i in range(n_frames):
        a, b = i * n / n_frames, (i + 1) * n / n_frames
        k = max(1, min(windows_per_frame, int((b - a) // (nfft // 2)) or 1))
        starts = np.linspace(a, max(a, b - nfft), k).astype(int)
        power = np.zeros(len(freqs))
        for s in starts:
            power += np.abs(np.fft.rfft(read(int(s), nfft) * win)) ** 2
        power /= k * norm
        bands = np.bincount(band_of[valid], weights=power[valid], minlength=n_bands)
        db.append([round(float(10 * np.log10(v + 1e-12)), 1) for v in bands])
        times.append(round(float((a + b) / 2 / sr), 4))
    return {
        "sample_rate": sr,
        "frame_times_s": times,
        "band_edges_hz": [round(float(f), 2) for f in edges],
        "db": db,
        "db_floor": -120.0,
        "method": f"mean power of <= {windows_per_frame} Hann windows (nfft={nfft}) per column, "
        f"{n_bands} log-spaced bands",
    }

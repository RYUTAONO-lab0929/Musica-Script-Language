"""Sample analysis: measured, explainable descriptors for registered audio assets.

Everything here is plain numpy/scipy DSP (no librosa/Essentia/CLAP, see ADR-0006). Each
descriptor has one exact definition, documented in `docs/SAMPLE_ANALYSIS.md` and in the
helpers below. Results are stored in the *local* registry (`sample_analysis` table); they
contain no paths.

Work is bounded in bytes on disk *and* in decoded memory: files larger than
`MAX_FILE_BYTES` are not read; sample rates outside [`MIN_ANALYSIS_SR`, `MAX_FILE_SR`] and
more than `MAX_CHANNELS` channels are rejected; files are decoded block-wise (at most
`READ_BLOCK_SAMPLES` samples per block) into a mono buffer of at most `MAX_ANALYSIS_FRAMES`
frames and `MAX_ANALYSIS_SECONDS` seconds (the rest is reported as `truncated`); resampling
uses a rational approximation with a bounded denominator, so the FIR length is bounded.
A file that cannot be read produces an `error` record instead of stopping the batch.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import soundfile as sf
from scipy.ndimage import gaussian_filter1d
from scipy.signal import resample_poly

from .config import load_roots
from .loader import verify_asset_path
from .registry import list_assets
from .scanner import open_regular

ANALYSIS_VERSION = 2

# ---- resource bounds
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_ANALYSIS_SECONDS = 60.0
MAX_ANALYSIS_FRAMES = 8_000_000  # decoded mono frames kept (64 MB as float64)
READ_BLOCK_SAMPLES = 1 << 20  # frames x channels decoded per block
MAX_CHANNELS = 256
MIN_ANALYSIS_SR = 8000
MAX_FILE_SR = 384000
MAX_ANALYSIS_SR = 48000  # higher rates are resampled down to ~48 kHz
MAX_RESAMPLE_DEN = 256  # bounds the polyphase FIR length (~20 * 256 taps)

# ---- framing (in samples at the analysis rate)
FRAME = 2048  # envelope frames
HOP = 512
SPEC_FRAME = 8192  # spectral frames: resolves partials down to ~25 Hz spacing at 48 kHz
SPEC_HOP = 2048
ONSET_FRAME = 1024
ONSET_HOP = 256

# ---- pitch (YIN) search range and decision thresholds
F0_MIN = 40.0
F0_MAX = 2000.0
YIN_WINDOW = 2048
YIN_VOICED = 0.25  # frame is voiced if its CMND minimum is below this
PITCH_MIN_CONFIDENCE = 0.5  # below this the sample is reported as "unpitched"
MAX_PITCH_FRAMES = 200

# ---- onset / tempo
ONSET_RISE_DB = 9.0  # energy rise vs the minimum of the previous 50 ms
ONSET_FLOOR_DB = 50.0  # ignore frames more than this below the loudest frame
ONSET_MIN_GAP_S = 0.05
TEMPO_MIN_BPM = 50.0
TEMPO_MAX_BPM = 220.0
TEMPO_MIN_ONSETS = 4
TEMPO_MIN_CONFIDENCE = 0.3
TEMPO_SMOOTH_S = 0.01  # Gaussian smoothing of the onset-strength curve (sigma)
TEMPO_PEAK_TOLERANCE = 0.85  # prefer the shortest lag whose AC is within this of the best

ACTIVE_DB = 40.0  # frames within 40 dB of the loudest frame are "active" for spectra
SOUNDING_DB = 60.0  # frames within 60 dB of the loudest are "sounding" (envelope span)
SUSTAIN_DB = 12.0  # sustain_ratio counts sounding frames within 12 dB of the loudest
DECAY_DB = 20.0
SILENCE_PEAK = 1e-7  # below this peak (after DC removal) the sample has no audible content

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sample_analysis (
    id             TEXT PRIMARY KEY,
    version        INTEGER NOT NULL,
    file_size      INTEGER NOT NULL,
    file_mtime_ns  INTEGER NOT NULL,
    analyzed_at    REAL NOT NULL,
    features_json  TEXT,
    error          TEXT
);
"""

Array = npt.NDArray[np.float64]


def _db(power: Array | float, floor: float = -120.0) -> Any:
    return np.maximum(10.0 * np.log10(np.maximum(power, 1e-30)), floor)


def _frames(x: Array, size: int, hop: int) -> Array:
    """Frames starting at 0, hop apart; the tail is zero-padded to a full frame."""
    n = max(1, 1 + math.ceil(max(0, len(x) - size) / hop))
    pad = (n - 1) * hop + size - len(x)
    xp = np.pad(x, (0, max(0, pad)))
    return np.lib.stride_tricks.sliding_window_view(xp, size)[::hop][:n]


def _round(v: float | None, nd: int = 4) -> float | None:
    if v is None or not math.isfinite(v):
        return None
    return round(float(v), nd)


def _check_rate(sr: float) -> None:
    if not (MIN_ANALYSIS_SR <= sr <= MAX_FILE_SR):
        raise ValueError(
            f"sample rate {sr:g} Hz outside the analysable range "
            f"{MIN_ANALYSIS_SR}..{MAX_FILE_SR} Hz"
        )


def _to_analysis_rate(mono: Array, sr: float) -> tuple[Array, float]:
    """Resample to ~48 kHz if above it. The ratio is approximated by a fraction with
    denominator <= 256, so the polyphase FIR stays short even for odd/prime rates; the exact
    resulting rate is returned (and reported as `analysis_sr`)."""
    if sr <= MAX_ANALYSIS_SR:
        return mono, sr
    frac = Fraction(MAX_ANALYSIS_SR / sr).limit_denominator(MAX_RESAMPLE_DEN)
    up, down = frac.numerator, frac.denominator
    out = resample_poly(mono, up, down)
    return np.asarray(out, dtype=np.float64), sr * up / down


# --------------------------------------------------------------------------- descriptors


def _dynamics(peak: float, rms: float, frame_db: Array) -> dict[str, Any]:
    """peak/rms over all channels (dBFS, raw signal incl. any DC); crest = peak - rms;
    dynamic range = p95 - p10 of the frame RMS levels (DC removed) of sounding frames
    (within 60 dB of the loudest frame)."""
    sounding = frame_db[frame_db >= frame_db.max() - SOUNDING_DB]
    dr = float(np.percentile(sounding, 95) - np.percentile(sounding, 10))
    peak_db = 20 * math.log10(peak) if peak > 0 else None
    rms_db = 20 * math.log10(rms) if rms > 0 else None
    crest = peak_db - rms_db if peak_db is not None and rms_db is not None else None
    return {
        "peak_dbfs": _round(peak_db, 2),
        "rms_dbfs": _round(rms_db, 2),
        "crest_db": _round(crest, 2),
        "dynamic_range_db": _round(dr, 2),
    }


def _envelope_shape(mono: Array, sr: float, frame_db: Array) -> dict[str, Any]:
    """attack_s: 10% -> 90% rise time of a 20 ms RMS envelope (hop 5 ms), relative to its 99th
    percentile (a robust peak). decay_s: time from the loudest frame until the frame level is
    20 dB below it (None if it never gets there within the analysed span). sustain_ratio:
    fraction of the sounding span (first..last frame within 60 dB of the loudest) whose level
    is within 12 dB of the loudest frame."""
    win, hop = max(1, int(0.02 * sr)), max(1, int(0.005 * sr))
    env = np.sqrt(np.mean(_frames(mono, win, hop) ** 2, axis=1))
    ref = float(np.percentile(env, 99))
    attack = None
    if ref > 0:
        i10 = int(np.argmax(env >= 0.1 * ref))
        i90 = int(np.argmax(env >= 0.9 * ref))
        attack = max(0, i90 - i10) * hop / sr

    imax = int(np.argmax(frame_db))
    top = frame_db[imax]
    after = np.nonzero(frame_db[imax:] < top - DECAY_DB)[0]
    decay = float(after[0] * HOP / sr) if len(after) else None
    sounding = np.nonzero(frame_db >= top - SOUNDING_DB)[0]
    span = frame_db[sounding[0] : sounding[-1] + 1]
    sustain = float(np.mean(span >= top - SUSTAIN_DB))
    return {
        "attack_s": _round(attack),
        "decay_s": _round(decay),
        "sustain_ratio": _round(sustain, 3),
    }


def _tempo(strength: Array, fps: float) -> tuple[float, float | None]:
    """(confidence, bpm) from the autocorrelation of the onset-strength curve."""
    lo = max(1, int(math.floor(fps * 60.0 / TEMPO_MAX_BPM)))
    hi = int(math.ceil(fps * 60.0 / TEMPO_MIN_BPM))
    if hi - lo < 2 or len(strength) <= hi + 2 or not np.any(strength):
        return 0.0, None
    n = 1 << int(math.ceil(math.log2(2 * len(strength))))
    f = np.fft.rfft(strength, n)
    ac = np.fft.irfft(f * np.conj(f), n)[: hi + 2]
    if ac[0] <= 0:
        return 0.0, None
    seg = ac[lo : hi + 1]
    best = float(seg.max())
    if best <= 0:
        return 0.0, None
    # local maxima of the AC; take the shortest lag that is (nearly) as strong as the best,
    # which avoids reporting 1/2 or 1/3 of the tempo when the pulse is regular
    peaks = [
        lo + i
        for i in range(len(seg))
        if seg[i] >= TEMPO_PEAK_TOLERANCE * best
        and (i == 0 or seg[i] >= seg[i - 1])
        and (i == len(seg) - 1 or seg[i] >= seg[i + 1])
    ]
    k = peaks[0] if peaks else lo + int(np.argmax(seg))
    conf = float(min(1.0, max(0.0, ac[k] / ac[0])))
    a, b, c = ac[k - 1], ac[k], ac[k + 1]
    denom = a - 2 * b + c
    shift = 0.5 * (a - c) / denom if denom != 0 else 0.0
    lag = k + float(np.clip(shift, -0.5, 0.5))
    return conf, 60.0 * fps / lag


def _onset_energy_db(mono: Array) -> Array:
    """dB energy of the 1024/256 onset frames of `mono` preceded by one frame of silence.
    Computed in chunks of frames so memory stays bounded for long material (each row's mean
    is independent of the chunking, so the values do not depend on it)."""
    xp = np.concatenate([np.zeros(ONSET_FRAME), mono])
    frames = _frames(xp, ONSET_FRAME, ONSET_HOP)
    step = 4096
    e = np.concatenate(
        [np.mean(frames[i : i + step] ** 2, axis=1) for i in range(0, len(frames), step)]
    )
    return np.asarray(_db(e), dtype=np.float64)


def _onset_frames(mono: Array, sr: float) -> tuple[list[int], Array, Array]:
    """Onset frame indices (see `_onsets_and_tempo`), the frame energies in dB and the mask of
    frames within ONSET_FLOOR_DB of the loudest. Frame i covers mono[i*HOP - FRAME : i*HOP]."""
    lookback = max(1, int(round(ONSET_MIN_GAP_S * sr / ONSET_HOP)))
    e_db = _onset_energy_db(mono)
    loud = e_db >= e_db.max() - ONSET_FLOOR_DB
    onsets: list[int] = []
    rising_prev = False
    for i in range(1, len(e_db)):
        prev_min = e_db[max(0, i - lookback) : i].min()
        rising = bool(loud[i] and e_db[i] - prev_min >= ONSET_RISE_DB)
        # only the first frame of a rise counts (a slow attack is one onset, not several)
        if rising and not rising_prev and (not onsets or (i - onsets[-1]) >= lookback):
            onsets.append(i)
        rising_prev = rising
    return onsets, e_db, loud


# sample-accurate refinement of an onset frame (used for slicing, not for the descriptors)
REFINE_FRAME = 32
REFINE_HOP = 8


def _refine_onset(mono: Array, frame: int, lo: int, floor_db: float) -> int:
    """Sample position of the rise inside onset frame `frame` (which covers
    mono[frame*HOP - FRAME : frame*HOP]): the start of the first 32-sample sub-frame (hop 8)
    whose energy is >= ONSET_RISE_DB above the lowest sub-frame energy before it in that
    window and within ONSET_FLOOR_DB of the loudest onset frame. Sub-frames start no earlier
    than `lo` (the previous onset). Falls back to the frame centre if no sub-frame rises."""
    end = frame * ONSET_HOP
    a = max(lo, end - ONSET_FRAME - REFINE_FRAME)
    seg = mono[a:end]
    if len(seg) < 2 * REFINE_FRAME:
        return max(lo, end - ONSET_FRAME // 2)
    sub = _frames(seg, REFINE_FRAME, REFINE_HOP)
    e = _db(np.mean(sub**2, axis=1))
    run_min = np.minimum.accumulate(e)
    ok = np.flatnonzero((e[1:] - run_min[:-1] >= ONSET_RISE_DB) & (e[1:] >= floor_db)) + 1
    if len(ok) == 0:
        return max(lo, end - ONSET_FRAME // 2)
    return int(a + ok[0] * REFINE_HOP)


def detect_onsets(mono: Array, sr: float) -> npt.NDArray[np.int64]:
    """Onset positions (sample indices at `sr`, ascending) of a mono signal.

    Uses exactly the onset detector of the `onset_count` descriptor (1024/256 frames rising
    >= 9 dB above the minimum of the previous 50 ms, within 50 dB of the loudest frame,
    >= 50 ms apart, signal preceded by silence; DC removed; rates above 48 kHz are analysed
    at ~48 kHz), then refines each onset frame to the sample where the energy rise starts
    (`_refine_onset`; tested on synthetic bursts to within 1 ms). Deterministic."""
    _check_rate(sr)
    x = np.asarray(mono, dtype=np.float64)
    if len(x) == 0 or not np.all(np.isfinite(x)):
        return np.zeros(0, dtype=np.int64)
    xa, asr = _to_analysis_rate(x, sr)
    xa = xa - float(xa.mean())
    if float(np.max(np.abs(xa))) <= SILENCE_PEAK:
        return np.zeros(0, dtype=np.int64)
    frames, e_db, _ = _onset_frames(xa, asr)
    floor_db = float(e_db.max()) - ONSET_FLOOR_DB
    out: list[int] = []
    lo = 0
    for f in frames:
        pos = _refine_onset(xa, f, lo, floor_db)
        out.append(pos)
        lo = pos + 1
    scale = sr / asr
    res = np.unique(np.clip(np.round(np.array(out, dtype=np.float64) * scale), 0, len(x) - 1))
    return res.astype(np.int64)


def _onsets_and_tempo(mono: Array, sr: float, duration: float) -> dict[str, Any]:
    """Onsets: frames (1024/256) whose energy rises >= 9 dB above the minimum of the previous
    50 ms and are within 50 dB of the loudest frame; only the first frame of each such rise
    counts, and onsets are >= 50 ms apart.
    The signal is preceded by silence, so a sound starting at t=0 has an onset.

    Tempo: autocorrelation of the onset-strength curve (half-wave rectified frame-to-frame dB
    rise, Gaussian-smoothed with sigma max(10 ms, 1 frame), mean removed) over lags for
    50-220 BPM. Among the local maxima whose value is >= 0.85 x the best one, the shortest
    lag is taken.
    tempo_confidence is the autocorrelation at that lag divided by the zero-lag value (in
    [0, 1]); tempo_bpm is only reported when there are >= 4 onsets and the confidence is
    >= 0.3 (i.e. the material is rhythmic)."""
    onsets, e_db, loud = _onset_frames(mono, sr)
    rate = len(onsets) / duration if duration > 0 else 0.0

    fps = sr / ONSET_HOP
    strength = np.maximum(np.diff(e_db, prepend=e_db[0]), 0.0) * loud
    sigma = max(TEMPO_SMOOTH_S * fps, 1.0)  # at least one frame: onsets jitter by +-1 frame
    strength = gaussian_filter1d(strength, sigma, mode="constant")
    conf, bpm = _tempo(strength - strength.mean(), fps)
    rhythmic = len(onsets) >= TEMPO_MIN_ONSETS and conf >= TEMPO_MIN_CONFIDENCE
    return {
        "onset_count": len(onsets),
        "onset_rate_hz": _round(rate, 3),
        "tempo_bpm": _round(bpm, 2) if rhythmic else None,
        "tempo_confidence": _round(conf, 3),
        "rhythmic": rhythmic,
    }


def _spectral(mono: Array, sr: float) -> tuple[Array, dict[str, Any]]:
    """Hann-windowed 8192/2048 power spectra of active frames (within 40 dB of the loudest).

    centroid / bandwidth (standard deviation around the centroid) / rolloff (frequency below
    which 85% of the power lies) are computed on the mean power spectrum of active frames.
    flatness is the mean over active frames of the Wiener entropy (geometric / arithmetic mean
    of power) restricted to the frame's occupied band (from the frequency below which 5% of
    its power lies to the one below which 95% lies, at least 8 bins, never below 20 Hz), so
    that band-limited noise still reads as noise-like (~0.5) while sinusoids/partials read
    near 0."""
    frames = _frames(mono, SPEC_FRAME, SPEC_HOP)
    fdb = _db(np.mean(frames**2, axis=1))
    active = fdb >= fdb.max() - ACTIVE_DB
    spec = np.abs(np.fft.rfft(frames[active] * np.hanning(SPEC_FRAME), axis=1)) ** 2
    freqs = np.fft.rfftfreq(SPEC_FRAME, 1.0 / sr)
    mean = spec.mean(axis=0)
    total = mean.sum()
    centroid = float((freqs * mean).sum() / total)
    bandwidth = float(np.sqrt(((freqs - centroid) ** 2 * mean).sum() / total))
    rolloff = float(freqs[int(np.searchsorted(np.cumsum(mean), 0.85 * total))])

    flat = []
    lo_bin = int(np.searchsorted(freqs, 20.0))
    cums = np.cumsum(spec, axis=1)
    for row, cum in zip(spec, cums, strict=True):
        b0 = max(lo_bin, int(np.searchsorted(cum, 0.05 * cum[-1])))
        b1 = max(b0 + 8, int(np.searchsorted(cum, 0.95 * cum[-1])) + 1)
        band = row[b0:b1] + 1e-12 * row.max() + 1e-30
        flat.append(float(np.exp(np.mean(np.log(band))) / np.mean(band)))
    return mean, {
        "spectral_centroid_hz": _round(centroid, 1),
        "spectral_bandwidth_hz": _round(bandwidth, 1),
        "spectral_rolloff_hz": _round(rolloff, 1),
        "spectral_flatness": _round(float(np.mean(flat)), 4),
    }


def _inharmonicity(mean_spec: Array, sr: float, f0: float | None) -> dict[str, Any]:
    """Spectral inharmonicity of the mean active spectrum (8192-point, Hann).

    Peaks: local maxima >= 40 Hz within 30 dB of the strongest one (Hann sidelobes are at
    -31 dB), at least 3 bins apart, the 12 strongest at most, refined by parabolic
    interpolation of log power. Reference f0: the lowest peak, unless the sample is pitched and
    that peak lies within 3% of an integer multiple of the YIN f0 (e.g. a missing
    fundamental), in which case the YIN f0.

    inharmonicity = 2 * power-weighted mean over the other peaks of |f/f0 - round(f/f0)|
    (0 = all peaks on harmonics; ~0.5 for random peak positions; 1 = every peak halfway
    between harmonics). With fewer than two peaks: 0 if the sample is pitched (a single
    partial), else None."""
    freqs = np.fft.rfftfreq(SPEC_FRAME, 1.0 / sr)
    p = mean_spec
    logp = _db(p)
    cand = np.nonzero((logp[1:-1] > logp[:-2]) & (logp[1:-1] >= logp[2:]))[0] + 1
    cand = cand[(freqs[cand] >= 40.0) & (logp[cand] >= logp.max() - 30.0)]
    cand = cand[np.argsort(p[cand])[::-1]]
    peaks: list[int] = []
    for c in cand:
        if all(abs(int(c) - q) >= 3 for q in peaks):
            peaks.append(int(c))
        if len(peaks) == 12:
            break
    if len(peaks) < 2:  # a single pitched partial is trivially harmonic
        return {"inharmonicity": 0.0 if f0 else None, "spectral_peaks": len(peaks)}
    pf, pw = [], []
    for k in peaks:
        a, b, c = logp[k - 1], logp[k], logp[k + 1]
        den = a - 2 * b + c
        shift = 0.5 * (a - c) / den if den != 0 else 0.0
        pf.append(float(freqs[k] + shift * sr / SPEC_FRAME))
        pw.append(float(p[k]))
    pfa, pwa = np.array(pf), np.array(pw)
    ref = float(pfa.min())
    if f0 and abs(ref / f0 - round(ref / f0)) <= 0.03 * round(ref / f0) and ref / f0 > 0.5:
        ref = f0  # lowest peak is (close to) a harmonic of the YIN f0, e.g. missing fundamental
    ratio = pfa / ref
    keep = np.abs(ratio - 1.0) > 0.03  # the reference peak itself carries no information
    if not keep.any():
        return {"inharmonicity": 0.0, "spectral_peaks": len(peaks)}
    dev = np.abs(ratio - np.round(ratio))[keep]
    inh = 2.0 * float(np.sum(dev * pwa[keep]) / np.sum(pwa[keep]))
    return {"inharmonicity": _round(inh, 3), "spectral_peaks": len(peaks)}


def _pitch(mono: Array, sr: float, frame_db: Array) -> dict[str, Any]:
    """YIN (de Cheveigne & Kawahara 2002, steps 1-4 + parabolic refinement) on up to 200
    active frames, search range 40-2000 Hz, integration window 2048 samples.

    Per frame, d' = minimum of the cumulative-mean-normalised difference function (0 = exactly
    periodic, ~1 = noise). Frames with (near) zero energy, or whose difference function is
    zero everywhere, are unvoiced with d' = 1. harmonicity = 1 - median(d') over active
    frames, clipped to [0, 1]; hnr_db = 10*log10(h / (1 - h)) clipped to [-20, 40] dB.
    A frame is voiced when d' < 0.25.
    pitch_confidence = (fraction of voiced active frames) * (1 - median d' of voiced frames).
    f0_hz is the median f0 of voiced frames, reported only if pitch_confidence >= 0.5;
    otherwise the sample is "unpitched". f0_midi uses A4 = 440 Hz purely as a numeric scale
    (no tuning system is implied)."""
    w = YIN_WINDOW
    tau_min = max(2, int(sr / F0_MAX))
    tau_max = int(sr / F0_MIN)
    if tau_max <= tau_min + 1:  # cannot happen for sr >= MIN_ANALYSIS_SR; defensive
        raise ValueError(f"sample rate {sr:g} Hz too low for pitch analysis")
    seg = w + tau_max + 1
    starts = np.arange(len(frame_db)) * HOP
    active = np.nonzero((frame_db >= frame_db.max() - ACTIVE_DB) & (starts + seg <= len(mono)))[0]
    if len(active) == 0:  # short sample: analyse one zero-padded segment
        active = np.array([0])
    if len(active) > MAX_PITCH_FRAMES:
        active = active[np.linspace(0, len(active) - 1, MAX_PITCH_FRAMES).astype(int)]
    xp = np.pad(mono, (0, seg))
    segs = np.stack([xp[s : s + seg] for s in starts[active]])
    n = 1 << int(math.ceil(math.log2(2 * seg)))
    a = np.fft.rfft(segs[:, :w], n, axis=1)
    b = np.fft.rfft(segs, n, axis=1)
    corr = np.fft.irfft(np.conj(a) * b, n, axis=1)[:, : tau_max + 1]
    sq = np.concatenate([np.zeros((len(segs), 1)), np.cumsum(segs**2, axis=1)], axis=1)
    e0 = sq[:, w]
    taus = np.arange(tau_max + 1)
    e_tau = sq[:, taus + w] - sq[:, taus]
    d = np.maximum(e0[:, None] + e_tau - 2 * corr, 0.0)
    cum = np.cumsum(d[:, 1:], axis=1)
    cmnd = np.ones_like(d)
    cmnd[:, 1:] = d[:, 1:] * taus[1:] / np.maximum(cum, 1e-30)
    # energy-less frames and all-zero difference functions carry no periodicity evidence
    no_energy = e0 <= 1e-8 * max(float(e0.max()), 1e-30)
    dead = no_energy | (cum[:, -1] <= 1e-12 * np.maximum(e0, 1e-30))

    dmins, f0s = [], []
    for row, is_dead in zip(cmnd, dead, strict=True):
        if is_dead:
            dmins.append(1.0)
            f0s.append(float("nan"))
            continue
        r = row[tau_min : tau_max + 1]
        below = np.nonzero(r < YIN_VOICED)[0]
        if len(below):  # first dip below threshold, then walk to its local minimum
            k = int(below[0])
            while k + 1 < len(r) and r[k + 1] < r[k]:
                k += 1
        else:
            k = int(np.argmin(r))
        t = k + tau_min
        shift = 0.0
        if 1 <= t < tau_max:
            p, q, s = row[t - 1], row[t], row[t + 1]
            den = p - 2 * q + s
            shift = float(np.clip(0.5 * (p - s) / den, -0.5, 0.5)) if den != 0 else 0.0
        dmins.append(float(min(1.0, row[t])))
        f0s.append(sr / (t + shift))
    dm = np.array(dmins)
    f0 = np.array(f0s)
    h = float(np.clip(1.0 - np.median(dm), 0.0, 1.0))
    hnr = 10 * math.log10(max(h, 1e-6) / max(1 - h, 1e-6))
    voiced = dm < YIN_VOICED
    conf = float(voiced.mean() * (1.0 - np.median(dm[voiced]))) if voiced.any() else 0.0
    pitched = conf >= PITCH_MIN_CONFIDENCE
    f0_hz = float(np.median(f0[voiced])) if pitched else None
    return {
        "pitch": "pitched" if pitched else "unpitched",
        "f0_hz": _round(f0_hz, 2),
        "f0_midi": _round(69 + 12 * math.log2(f0_hz / 440.0), 2) if f0_hz else None,
        "pitch_confidence": _round(conf, 3),
        "harmonicity": _round(h, 3),
        "hnr_db": _round(float(np.clip(hnr, -20.0, 40.0)), 2),
    }


def _analyze_mono(
    mono: Array, sr: float, peak: float, rms: float, info: dict[str, Any]
) -> dict[str, Any]:
    """Descriptors from a mono buffer at `sr` plus all-channel peak/RMS of the raw signal."""
    mono, asr = _to_analysis_rate(mono, sr)
    dc = float(mono.mean()) if len(mono) else 0.0
    mono = mono - dc  # DC offset carries no pitch/spectral information
    duration = len(mono) / asr
    out: dict[str, Any] = {
        "analysis_sr": _round(asr, 3),
        "analyzed_s": _round(duration, 3),
        **info,
        "dc_offset": _round(dc, 6),
    }
    if len(mono) == 0 or float(np.max(np.abs(mono))) <= SILENCE_PEAK:
        out["silent"] = True
        out["peak_dbfs"] = _round(20 * math.log10(peak), 2) if peak > 0 else None
        out["rms_dbfs"] = _round(20 * math.log10(rms), 2) if rms > 0 else None
        return out
    frame_db = _db(np.mean(_frames(mono, FRAME, HOP) ** 2, axis=1))
    out["silent"] = False
    out |= _dynamics(peak, rms, frame_db)
    out |= _envelope_shape(mono, asr, frame_db)
    out |= _onsets_and_tempo(mono, asr, duration)
    mean_spec, spectral = _spectral(mono, asr)
    out |= spectral
    out |= _pitch(mono, asr, frame_db)
    out |= _inharmonicity(mean_spec, asr, out["f0_hz"])
    return out


def _mono_source(mono_energy: float, ch_energy: float, channels: int) -> str:
    """'mix' normally; 'channel0' when the channel average (nearly) cancels out, e.g. a
    phase-inverted stereo pair, so that the content is still analysed."""
    if channels > 1 and ch_energy > 0 and mono_energy <= 1e-6 * ch_energy:
        return "channel0"
    return "mix"


def analyze_signal(x: Array, sr: float) -> dict[str, Any]:
    """Descriptors of a (frames,) or (frames, channels) float signal at `sr`.

    Raises ValueError for non-finite samples or a sample rate outside the analysable range.
    File-level fields (duration in the file, channels, truncation) come from `analyze_file`."""
    _check_rate(sr)
    x2d = np.asarray(x[:, None] if x.ndim == 1 else x, dtype=np.float64)
    if not np.all(np.isfinite(x2d)):
        raise ValueError("non-finite samples (NaN/Inf)")
    peak = float(np.max(np.abs(x2d))) if x2d.size else 0.0
    rms = float(np.sqrt(np.mean(x2d**2))) if x2d.size else 0.0
    mono = x2d.mean(axis=1)
    src = _mono_source(float(np.sum(mono**2)), float(np.mean(np.sum(x2d**2, axis=0))), x2d.shape[1])
    if src == "channel0":
        mono = x2d[:, 0]
    return _analyze_mono(np.array(mono, dtype=np.float64), sr, peak, rms, {"mono_source": src})


def analyze_file(root: Path, path: Path) -> dict[str, Any]:
    """Read (bounded, block-wise) and analyse one audio file inside `root`.

    Raises on read errors, unsupported rates/channel counts and non-finite samples."""
    with open_regular(root, path) as fh:
        size = os.fstat(fh.fileno()).st_size
        if size > MAX_FILE_BYTES:
            raise ValueError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MiB")
        with sf.SoundFile(fh, mode="r") as f:
            sr, channels, frames = int(f.samplerate), int(f.channels), int(f.frames)
            _check_rate(sr)
            if not (1 <= channels <= MAX_CHANNELS):
                raise ValueError(f"unsupported channel count {channels}")
            n = max(0, min(frames, int(MAX_ANALYSIS_SECONDS * sr), MAX_ANALYSIS_FRAMES))
            mono: Array = np.zeros(n, dtype=np.float64)
            ch0 = np.zeros(n if channels > 1 else 0, dtype=np.float32)
            block = max(1024, READ_BLOCK_SAMPLES // channels)
            pos, peak, sumsq, ch_sumsq = 0, 0.0, 0.0, 0.0
            while pos < n:
                x = f.read(frames=min(block, n - pos), dtype="float64", always_2d=True)
                if len(x) == 0:
                    break
                if not np.all(np.isfinite(x)):
                    raise ValueError("non-finite samples (NaN/Inf)")
                peak = max(peak, float(np.max(np.abs(x))))
                sq = float(np.sum(x**2))
                sumsq += sq
                ch_sumsq += sq / channels
                mono[pos : pos + len(x)] = x.mean(axis=1)
                if channels > 1:
                    ch0[pos : pos + len(x)] = x[:, 0]
                pos += len(x)
    mono = mono[:pos]
    rms = math.sqrt(sumsq / (pos * channels)) if pos else 0.0
    src = _mono_source(float(np.sum(mono**2)), ch_sumsq, channels)
    if src == "channel0":
        mono = ch0[:pos].astype(np.float64)
    info = {
        "duration_s": _round(frames / sr, 3),
        "sample_rate": sr,
        "channels": channels,
        "truncated": frames > pos,
        "mono_source": src,
    }
    return _analyze_mono(mono, sr, peak, rms, info)


# --------------------------------------------------------------------------- registry store


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(_SCHEMA)


@dataclass
class AnalyzeSummary:
    analyzed: int = 0
    skipped: int = 0  # already analysed with the same version, size and mtime
    errors: int = 0

    def to_dict(self) -> dict[str, int]:
        return {"analyzed": self.analyzed, "skipped": self.skipped, "errors": self.errors}


def analyze_registry(
    con: sqlite3.Connection,
    *,
    force: bool = False,
    asset_ids: list[str] | None = None,
    limit: int | None = None,
) -> AnalyzeSummary:
    """Analyse registered audio assets and store the descriptors in the local registry.

    Each file's result is committed on its own, so an interrupted run keeps what it finished
    and the write lock is not held for the whole batch. Any per-file exception (unreadable,
    oversized, unsupported or vanished file, or a bug in a descriptor) is recorded as that
    file's `error` and the batch continues; KeyboardInterrupt / SystemExit still stop it.
    Paths are verified against the allow-listed roots exactly as the sample loader does."""
    ensure_schema(con)
    # drop results of assets that are no longer registered (removed by a rescan)
    con.execute("DELETE FROM sample_analysis WHERE id NOT IN (SELECT id FROM assets)")
    con.commit()
    roots = {r.label: r.path for r in load_roots()}
    summary = AnalyzeSummary()
    items = list_assets(con, "audio")
    if asset_ids is not None:
        wanted = set(asset_ids)
        items = [a for a in items if a["id"] in wanted]
    done = 0
    for asset in items:
        if limit is not None and done >= limit:
            break
        size, mtime, err, feats = 0, 0, None, None
        try:
            root, real = verify_asset_path(asset, roots)
            st = real.stat()
            size, mtime = int(st.st_size), int(st.st_mtime_ns)
            prev = con.execute(
                "SELECT version, file_size, file_mtime_ns, error FROM sample_analysis WHERE id=?",
                (asset["id"],),
            ).fetchone()
            if (
                not force
                and prev is not None
                and tuple(prev[:3]) == (ANALYSIS_VERSION, size, mtime)
                and prev[3] is None
            ):
                summary.skipped += 1
                continue
            feats = analyze_file(root, real)
        except Exception as e:  # noqa: BLE001 - recorded per file, never fatal for the batch
            # the message never contains the path (file name at most)
            msg = f"{type(e).__name__}: {e}"
            err = msg.replace(str(asset.get("abs_path", "")), "<path>")[:500]
            feats = None
        done += 1
        con.execute(
            """INSERT INTO sample_analysis
                   (id, version, file_size, file_mtime_ns, analyzed_at, features_json, error)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET version=excluded.version,
                   file_size=excluded.file_size, file_mtime_ns=excluded.file_mtime_ns,
                   analyzed_at=excluded.analyzed_at, features_json=excluded.features_json,
                   error=excluded.error""",
            (
                asset["id"],
                ANALYSIS_VERSION,
                size,
                mtime,
                time.time(),
                json.dumps(feats) if feats is not None else None,
                err,
            ),
        )
        con.commit()
        if err is None:
            summary.analyzed += 1
        else:
            summary.errors += 1
    return summary


def get_analysis(con: sqlite3.Connection, asset_id: str) -> dict[str, Any] | None:
    ensure_schema(con)
    r = con.execute(
        "SELECT version, features_json, error FROM sample_analysis WHERE id = ?", (asset_id,)
    ).fetchone()
    if r is None:
        return None
    return {
        "version": r[0],
        "features": json.loads(r[1]) if r[1] else None,
        "error": r[2],
    }


def analysed_assets(con: sqlite3.Connection) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(asset, features) for every registered audio asset with a successful analysis."""
    ensure_schema(con)
    feats = {
        r[0]: json.loads(r[1])
        for r in con.execute(
            "SELECT id, features_json FROM sample_analysis "
            "WHERE error IS NULL AND features_json IS NOT NULL AND version = ?",
            (ANALYSIS_VERSION,),
        )
    }
    return [(a, feats[a["id"]]) for a in list_assets(con, "audio") if a["id"] in feats]

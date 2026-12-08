"""Sample analysis: measured, explainable descriptors for registered audio assets.

Everything here is plain numpy/scipy DSP (no librosa/Essentia/CLAP, see ADR-0006). Each
descriptor has one exact definition, documented in `docs/SAMPLE_ANALYSIS.md` and in the
helpers below. Results are stored in the *local* registry (`sample_analysis` table); they
contain no paths.

Work is bounded: files larger than `MAX_FILE_BYTES` are not read, at most
`MAX_ANALYSIS_SECONDS` of audio are analysed (the rest is reported as `truncated`), and a
file that cannot be read produces an `error` record instead of stopping the batch.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import soundfile as sf
from scipy.signal import resample_poly

from .config import load_roots
from .loader import AssetError, verify_asset_path
from .registry import list_assets
from .scanner import open_regular

ANALYSIS_VERSION = 1
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_ANALYSIS_SECONDS = 60.0
MAX_ANALYSIS_SR = 48000

# framing (in samples at the analysis rate)
FRAME = 2048  # spectral / envelope frames
HOP = 512
ONSET_FRAME = 1024
ONSET_HOP = 256

# pitch (YIN) search range and decision thresholds
F0_MIN = 40.0
F0_MAX = 2000.0
YIN_VOICED = 0.25  # frame is voiced if its CMND minimum is below this
PITCH_MIN_CONFIDENCE = 0.5  # below this the sample is reported as "unpitched"
MAX_PITCH_FRAMES = 200

# onset / tempo
ONSET_RISE_DB = 9.0  # energy rise vs the minimum of the previous 50 ms
ONSET_FLOOR_DB = 50.0  # ignore frames more than this below the loudest frame
ONSET_MIN_GAP_S = 0.05
TEMPO_MIN_BPM = 50.0
TEMPO_MAX_BPM = 220.0
TEMPO_MIN_ONSETS = 4
TEMPO_MIN_CONFIDENCE = 0.3

ACTIVE_DB = 40.0  # frames within 40 dB of the loudest frame are "active" for spectra
SOUNDING_DB = 60.0  # frames within 60 dB of the loudest are "sounding" (envelope span)
SUSTAIN_DB = 12.0  # sustain_ratio counts sounding frames within 12 dB of the loudest
DECAY_DB = 20.0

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


# --------------------------------------------------------------------------- descriptors


def _dynamics(x2d: Array, mono: Array, frame_db: Array) -> dict[str, Any]:
    """peak/rms over all channels (dBFS); crest = peak - rms; dynamic range = p95 - p10 of
    the frame RMS levels of sounding frames (within 60 dB of the loudest frame)."""
    peak = float(np.max(np.abs(x2d))) if x2d.size else 0.0
    rms = float(np.sqrt(np.mean(x2d**2))) if x2d.size else 0.0
    sounding = frame_db[frame_db >= frame_db.max() - SOUNDING_DB]
    dr = float(np.percentile(sounding, 95) - np.percentile(sounding, 10))
    peak_db = 20 * math.log10(peak) if peak > 0 else None
    rms_db = 20 * math.log10(rms) if rms > 0 else None
    return {
        "peak_dbfs": _round(peak_db, 2),
        "rms_dbfs": _round(rms_db, 2),
        "crest_db": _round(peak_db - rms_db, 2) if peak_db and rms_db else None,
        "dynamic_range_db": _round(dr, 2),
    }


def _envelope_shape(mono: Array, sr: int, frame_db: Array) -> dict[str, Any]:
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


def _onsets_and_tempo(mono: Array, sr: int, duration: float) -> dict[str, Any]:
    """Onsets: frames (1024/256) whose energy rises >= 9 dB above the minimum of the previous
    50 ms and are within 50 dB of the loudest frame; only the first frame of each such rise
    counts, and onsets are >= 50 ms apart.
    The signal is preceded by silence, so a sound starting at t=0 has an onset.

    Tempo: autocorrelation of the onset-strength curve (half-wave rectified frame-to-frame dB
    rise, mean removed) over lags for 50-220 BPM. tempo_confidence is the autocorrelation at
    the best lag divided by the zero-lag value (in [0, 1]); tempo_bpm is only reported when
    there are >= 4 onsets and the confidence is >= 0.3 (i.e. the material is rhythmic)."""
    lookback = max(1, int(round(ONSET_MIN_GAP_S * sr / ONSET_HOP)))
    xp = np.concatenate([np.zeros(ONSET_FRAME), mono])
    e_db = _db(np.mean(_frames(xp, ONSET_FRAME, ONSET_HOP) ** 2, axis=1))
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
    rate = len(onsets) / duration if duration > 0 else 0.0

    strength = np.maximum(np.diff(e_db, prepend=e_db[0]), 0.0) * loud
    strength = strength - strength.mean()
    conf, bpm = 0.0, None
    fps = sr / ONSET_HOP
    lo = int(math.floor(fps * 60.0 / TEMPO_MAX_BPM))
    hi = int(math.ceil(fps * 60.0 / TEMPO_MIN_BPM))
    if len(strength) > hi + 2 and np.any(strength):
        n = 1 << int(math.ceil(math.log2(2 * len(strength))))
        f = np.fft.rfft(strength, n)
        ac = np.fft.irfft(f * np.conj(f), n)[: hi + 2]
        if ac[0] > 0:
            k = lo + int(np.argmax(ac[lo : hi + 1]))
            conf = float(max(0.0, ac[k] / ac[0]))
            # parabolic interpolation of the peak lag
            a, b, c = ac[k - 1], ac[k], ac[k + 1]
            denom = a - 2 * b + c
            shift = 0.5 * (a - c) / denom if denom != 0 else 0.0
            lag = k + float(np.clip(shift, -0.5, 0.5))
            bpm = 60.0 * fps / lag
    rhythmic = len(onsets) >= TEMPO_MIN_ONSETS and conf >= TEMPO_MIN_CONFIDENCE
    return {
        "onset_count": len(onsets),
        "onset_rate_hz": _round(rate, 3),
        "tempo_bpm": _round(bpm, 2) if rhythmic else None,
        "tempo_confidence": _round(conf, 3),
        "rhythmic": rhythmic,
    }


def _spectral(mono: Array, sr: int, frame_db: Array) -> tuple[Array, dict[str, Any]]:
    """Hann-windowed 2048/512 power spectra of active frames (within 40 dB of the loudest).

    centroid / bandwidth (standard deviation around the centroid) / rolloff (frequency below
    which 85% of the power lies) are computed on the mean power spectrum of active frames.
    flatness is the mean over active frames of the Wiener entropy (geometric / arithmetic mean
    of power) restricted to the frame's occupied band (from the frequency below which 5% of
    its power lies to the one below which 95% lies, at least 8 bins, never below 20 Hz), so
    that band-limited noise still reads as noise-like (~0.5) while sinusoids/partials read
    near 0."""
    frames = _frames(mono, FRAME, HOP)
    active = frame_db >= frame_db.max() - ACTIVE_DB
    spec = np.abs(np.fft.rfft(frames[active] * np.hanning(FRAME), axis=1)) ** 2
    freqs = np.fft.rfftfreq(FRAME, 1.0 / sr)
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


def _inharmonicity(mean_spec: Array, sr: int, f0: float | None) -> dict[str, Any]:
    """Spectral inharmonicity of the mean active spectrum (2048-point, Hann).

    Peaks: local maxima >= 40 Hz within 30 dB of the strongest one (Hann sidelobes are at
    -31 dB), at least 3 bins apart, the 12 strongest at most, refined by parabolic
    interpolation of log power. Reference f0: the lowest peak, unless the sample is pitched and
    that peak lies within 3% of an integer multiple of the YIN f0 (e.g. a missing
    fundamental), in which case the YIN f0.

    inharmonicity = 2 * power-weighted mean over the other peaks of |f/f0 - round(f/f0)|
    (0 = all peaks on harmonics; ~0.5 for random peak positions; 1 = every peak halfway
    between harmonics). With fewer than two peaks: 0 if the sample is pitched (a single
    partial), else None."""
    freqs = np.fft.rfftfreq(FRAME, 1.0 / sr)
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
        pf.append(float(freqs[k] + shift * sr / FRAME))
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


def _pitch(mono: Array, sr: int, frame_db: Array) -> dict[str, Any]:
    """YIN (de Cheveigne & Kawahara 2002, steps 1-4 + parabolic refinement) on up to 200
    active frames, search range 40-2000 Hz, integration window 2048 samples.

    Per frame, d' = minimum of the cumulative-mean-normalised difference function (0 = exactly
    periodic, ~1 = noise). harmonicity = 1 - median(d') over active frames, clipped to [0, 1];
    hnr_db = 10*log10(h / (1 - h)) clipped to [-20, 40] dB. A frame is voiced when d' < 0.25.
    pitch_confidence = (fraction of voiced active frames) * (1 - median d' of voiced frames).
    f0_hz is the median f0 of voiced frames, reported only if pitch_confidence >= 0.5;
    otherwise the sample is "unpitched". f0_midi uses A4 = 440 Hz purely as a numeric scale
    (no tuning system is implied)."""
    w = 2048
    tau_min = max(2, int(sr / F0_MAX))
    tau_max = int(sr / F0_MIN)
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
    e0 = sq[:, w : w + 1]
    taus = np.arange(tau_max + 1)
    e_tau = sq[:, taus + w] - sq[:, taus]
    d = np.maximum(e0 + e_tau - 2 * corr, 0.0)
    cum = np.cumsum(d[:, 1:], axis=1)
    cmnd = np.ones_like(d)
    cmnd[:, 1:] = d[:, 1:] * taus[1:] / np.maximum(cum, 1e-30)

    dmins, f0s = [], []
    for row in cmnd:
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


def analyze_signal(x: Array, sr: int) -> dict[str, Any]:
    """Descriptors of a (frames,) or (frames, channels) float signal at `sr`.

    Only analysis-domain descriptors are returned; file-level fields (duration in the file,
    channels, truncation) are added by `analyze_file`."""
    x2d = x[:, None] if x.ndim == 1 else x
    mono = np.asarray(x2d.mean(axis=1), dtype=np.float64)
    if sr > MAX_ANALYSIS_SR:
        target = 44100 if sr % 44100 == 0 else MAX_ANALYSIS_SR
        g = math.gcd(sr, target)
        mono = resample_poly(mono, target // g, sr // g)
        sr = target
    duration = len(mono) / sr
    out: dict[str, Any] = {"analysis_sr": sr, "analyzed_s": _round(duration, 3)}
    if len(mono) == 0 or not np.any(mono):
        out["silent"] = True
        return out
    frame_db = _db(np.mean(_frames(mono, FRAME, HOP) ** 2, axis=1))
    out["silent"] = False
    out |= _dynamics(x2d, mono, frame_db)
    out |= _envelope_shape(mono, sr, frame_db)
    out |= _onsets_and_tempo(mono, sr, duration)
    mean_spec, spectral = _spectral(mono, sr, frame_db)
    out |= spectral
    out |= _pitch(mono, sr, frame_db)
    out |= _inharmonicity(mean_spec, sr, out["f0_hz"])
    return out


def analyze_file(root: Path, path: Path) -> dict[str, Any]:
    """Read (bounded) and analyse one audio file inside `root`. Raises on read errors."""
    with open_regular(root, path) as fh:
        size = os.fstat(fh.fileno()).st_size
        if size > MAX_FILE_BYTES:
            raise ValueError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MiB")
        with sf.SoundFile(fh, mode="r") as f:
            sr, channels, frames = int(f.samplerate), int(f.channels), int(f.frames)
            if sr <= 0 or channels <= 0:
                raise ValueError("invalid sample rate or channel count")
            n = min(frames, int(MAX_ANALYSIS_SECONDS * sr))
            x = f.read(frames=n, dtype="float64", always_2d=True)
    out = {
        "duration_s": _round(frames / sr, 3),
        "sample_rate": sr,
        "channels": channels,
        "truncated": frames > n,
    }
    out |= analyze_signal(np.nan_to_num(x), sr)
    return out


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

    Unreadable / oversized / vanished files are recorded with an `error` (no features) and
    the batch continues. Paths are verified against the allow-listed roots exactly as the
    sample loader does."""
    ensure_schema(con)
    # drop results of assets that are no longer registered (removed by a rescan)
    con.execute("DELETE FROM sample_analysis WHERE id NOT IN (SELECT id FROM assets)")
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
        except (AssetError, OSError, RuntimeError, ValueError, TypeError, MemoryError) as e:
            # recorded, not fatal; the message never contains the path (file name at most)
            err = f"{type(e).__name__}: {e}".replace(str(asset.get("abs_path", "")), "<path>")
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

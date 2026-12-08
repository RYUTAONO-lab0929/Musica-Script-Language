"""Audio material processing for `AudioEvent` (Music IR 0.4.0): region, slicing, reverse,
crossfaded loops, varispeed, phase-vocoder time-stretch and pitch-shift, fades and gain.

Processing chain of one event (all steps deterministic, no random numbers):

1. region   `[offset, offset + length)` of the asset (mono, at the render rate);
2. slice    one slice of the region: at detected onsets (`assets.analysis.detect_onsets`, the
            detector of the sample-analysis descriptors), into `count` equal parts, or at
            explicit `times`;
3. reverse  the slice is played backwards;
4. loop     the material repeats forever with a crossfaded loop point (see `_Source`);
5. varispeed (tape-style resampling by `rate * 2**(pitch/1200)`, cubic Catmull-Rom
            interpolation, zero-phase 8th-order Butterworth anti-alias low-pass before
            reading faster than real time);
6. stretch  phase vocoder with identity phase locking by the factor `stretch * 2**(pitch/1200)`,
            so pitch-shift = resample + stretch and the two transforms are independent;
7. envelope `fade_in` / `fade_out` (equal-power or linear), `velocity * 10**(gain_db/20)`.

Phase vocoder (Flanagan & Golden, "Phase Vocoder", Bell System Technical Journal 45(9),
1966), in the FFT analysis/resynthesis form used for time-scale modification (Portnoff,
IEEE Trans. ASSP 24(3), 1976; Dolson, "The phase vocoder: a tutorial", Computer Music
Journal 10(4), 1986) with analysis hop Ha = Hs / alpha and synthesis hop Hs; phases are
propagated from the
instantaneous frequency of each peak bin and the other bins are locked to their peak
("identity phase locking", Laroche & Dolson, "Improved phase vocoder time-scale modification
of audio", IEEE Trans. Speech and Audio Processing 7(3), 1999). Regions of influence end at
the midpoint between adjacent peaks (one of the paper's two options; the other is the
lowest-amplitude bin between them).
Known artefacts: transients are smeared over about one analysis window (43 ms at 48 kHz),
and noisy or dense material can sound "phasy"; there is no transient detection.

Memory: the stretch runs frame by frame and reads its input through lazy readers, so a long
looped or stretched event never materialises more than the source region, the loop body and
the event output. The phase vocoder additionally holds two float64 buffers of the output
length (about 460 MB each for 600 s at 96 kHz).
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
from numpy.typing import NDArray
from scipy.signal import butter, sosfiltfilt
from scipy.signal.windows import hann

from musicascript.assets.analysis import detect_onsets
from musicascript.ir.models import AudioEvent

from . import dsp

F = NDArray[np.float64]
AssetLoader = Callable[[str, int], np.ndarray]
Reader = Callable[[int, int], F]

MIN_VARISPEED = 1 / 16  # rate * pitch ratio
MAX_VARISPEED = 16.0
CACHE_MAX_BYTES = 256 * 1024 * 1024  # per-track cache of loaded assets
ANTIALIAS_ORDER = 8
ANTIALIAS_FRACTION = 0.9  # low-pass at 0.9 x the new Nyquist frequency


class MaterialError(RuntimeError):
    """An audio event cannot be rendered (bad region / slice, missing loader...)."""


class MaterialCache:
    """Loaded assets and detected onsets, shared by the audio events of one track render."""

    def __init__(self, load_asset: AssetLoader | None, sr: int) -> None:
        self._load = load_asset
        self.sr = sr
        self._assets: dict[str, F] = {}
        self._bytes = 0
        self._onsets: dict[tuple[str, int, int], NDArray[np.int64]] = {}

    def asset(self, asset_id: str) -> F:
        hit = self._assets.get(asset_id)
        if hit is not None:
            return hit
        if self._load is None:
            raise MaterialError(
                f"audio asset '{asset_id}' needs an asset loader (see musicascript.assets)"
            )
        x = np.asarray(self._load(asset_id, self.sr), dtype=np.float64)
        if x.ndim != 1:
            x = x.reshape(len(x), -1).mean(axis=1)
        if not np.all(np.isfinite(x)):
            raise MaterialError(f"audio asset '{asset_id}' contains NaN/Inf")
        if self._bytes + x.nbytes <= CACHE_MAX_BYTES:
            self._assets[asset_id] = x
            self._bytes += x.nbytes
        return x

    def onsets(self, asset_id: str, a: int, b: int, region: F) -> NDArray[np.int64]:
        key = (asset_id, a, b)
        hit = self._onsets.get(key)
        if hit is None:
            hit = detect_onsets(region, float(self.sr))
            self._onsets[key] = hit
        return hit


# ---------------------------------------------------------------- envelopes
def fade_curves(n: int, shape: str) -> tuple[F, F]:
    """Fade-in and fade-out gains over n samples, evaluated at sample centres: they sum to 1
    (linear) or their squares sum to 1 (equal power) at every sample, so an overlap of one
    event's fade-out with another's fade-in of the same length is a crossfade."""
    u = (np.arange(n) + 0.5) / max(n, 1)
    if shape == "linear":
        return u, 1.0 - u
    return np.sin(0.5 * np.pi * u), np.cos(0.5 * np.pi * u)


# ---------------------------------------------------------------- readers
class _Source:
    """The (sliced, reversed) material as a lazily readable stream.

    Looping with crossfade X: the first X samples are played once as an intro, then the
    body `x[X:]` repeats, whose last X samples are crossfaded with `x[:X]` (fade-out of the
    tail, fade-in of the head). The end of the body therefore runs into `x[X-1]`, whose
    successor is the body's first sample `x[X]`: the loop point is continuous whenever the
    material itself is. X is clamped to half the material length."""

    def __init__(self, x: F, loop: bool, xfade: int, shape: str) -> None:
        self.x = x
        self.loop = loop and len(x) > 1
        self.length: int | None = None if self.loop else len(x)
        if self.loop:
            xf = max(0, min(xfade, len(x) // 2))
            body = x[xf:].copy()
            if xf > 0:
                fin, fout = fade_curves(xf, shape)
                body[-xf:] = body[-xf:] * fout + x[:xf] * fin
            self.xf = xf
            self.body = body

    def read(self, start: int, n: int) -> F:
        idx = start + np.arange(n)
        out = np.zeros(n)
        if not self.loop:
            ok = (idx >= 0) & (idx < len(self.x))
            out[ok] = self.x[idx[ok]]
            return out
        intro = (idx >= 0) & (idx < self.xf)
        out[intro] = self.x[idx[intro]]
        rest = idx >= self.xf
        out[rest] = self.body[(idx[rest] - self.xf) % len(self.body)]
        return out


def _varispeed(read: Reader, ratio: float) -> Reader:
    """Read `read` at `ratio` times its speed (out[j] = in(j * ratio)) with 4-point
    Catmull-Rom interpolation. The input must already be band-limited for ratio > 1."""

    def out(start: int, n: int) -> F:
        pos = (start + np.arange(n)) * ratio
        i = np.floor(pos).astype(np.int64)
        f = pos - i
        lo = int(i[0]) - 1
        buf = read(lo, int(i[-1]) - lo + 3)
        k = i - lo
        p0, p1, p2, p3 = buf[k - 1], buf[k], buf[k + 1], buf[k + 2]
        return np.asarray(
            p1
            + 0.5
            * f
            * (p2 - p0 + f * (2 * p0 - 5 * p1 + 4 * p2 - p3 + f * (3 * (p1 - p2) + p3 - p0))),
            dtype=np.float64,
        )

    return out


def _antialias(x: F, ratio: float) -> F:
    """Zero-phase low-pass before reading `ratio` (> 1) times faster."""
    if len(x) < 2:
        return x
    sos = butter(ANTIALIAS_ORDER, ANTIALIAS_FRACTION / ratio, output="sos")
    padlen = min(3 * (2 * len(sos) + 1), len(x) - 1)
    return np.asarray(sosfiltfilt(sos, x, padlen=padlen), dtype=np.float64)


# ---------------------------------------------------------------- phase vocoder
def pv_frame_size(sr: int) -> int:
    """Analysis window: 2048 samples up to 48 kHz (43 ms at 48 kHz), 4096 above."""
    return 2048 if sr <= 48000 else 4096


def _peaks(mag: F) -> NDArray[np.int64]:
    """Bins larger than their two neighbours on each side (Laroche & Dolson's peak rule)."""
    m = np.pad(mag, 2, constant_values=-1.0)
    c = m[2:-2]
    is_peak = (c > m[1:-3]) & (c > m[:-4]) & (c >= m[3:-1]) & (c >= m[4:]) & (c > 0)
    return np.flatnonzero(is_peak)


def phase_vocoder(
    read: Reader, alpha: float, n_out: int, sr: int, deadline: float | None = None
) -> F:
    """Time-scale the stream `read` by `alpha` (output duration = alpha x input duration,
    pitch unchanged); returns `n_out` samples. Frames are centred: output frame m is centred
    at m*Hs and reads input centred at round(m*Hs/alpha), so output time t maps to input
    time t/alpha to within half a sample (no cumulative drift)."""
    if n_out <= 0:
        return np.zeros(0)
    nfft = pv_frame_size(sr)
    half = nfft // 2
    # Synthesis hop N/4; smaller when compressing so that the analysis hop stays <= N/4 and
    # the phase increments of peak bins can still be unwrapped unambiguously.
    hs = nfft // 4 if alpha >= 1 else max(nfft // 32, int(nfft // 4 * alpha))
    win = hann(nfft, sym=False)
    omega = 2 * np.pi * np.arange(half + 1) / nfft
    bins = np.arange(half + 1)
    out = np.zeros(n_out + nfft)
    wsum = np.zeros(n_out + nfft)
    w2 = win * win
    n_frames = (n_out + half) // hs + 2
    prev_pos = 0
    prev_ph: F = np.zeros(half + 1)
    syn: F = np.zeros(half + 1)
    for m in range(n_frames):
        if m % 256 == 0:
            dsp.check_deadline(deadline)
        pos = int(round(m * hs / alpha))
        spec = np.fft.rfft(read(pos - half, nfft) * win)
        mag = np.abs(spec)
        ph: F = np.asarray(np.angle(spec), dtype=np.float64)
        if m == 0:
            syn = ph.copy()
        else:
            ha = pos - prev_pos
            inst: F
            if ha > 0:
                dphi = ph - prev_ph - omega * ha
                dphi = np.mod(dphi + np.pi, 2 * np.pi) - np.pi
                inst = omega + dphi / ha
            else:
                inst = omega
            pk = _peaks(mag)
            if len(pk) == 0:
                syn = syn + inst * hs
            else:
                syn_pk = syn[pk] + inst[pk] * hs
                owner = np.searchsorted((pk[:-1] + pk[1:]) / 2.0, bins, side="left")
                syn = syn_pk[owner] + (ph - ph[pk][owner])
            syn = np.mod(syn, 2 * np.pi)
        frame = np.fft.irfft(mag * np.exp(1j * syn), nfft) * win
        o = m * hs - half
        a = max(0, -o)
        if o + a < len(out):
            e = min(nfft, len(out) - o)
            out[o + a : o + e] += frame[a:e]
            wsum[o + a : o + e] += w2[a:e]
        prev_pos, prev_ph = pos, ph
    y = out[:n_out] / np.maximum(wsum[:n_out], 1e-6)
    return np.asarray(y, dtype=np.float64)


# ---------------------------------------------------------------- events
def _slice_bounds(
    ev: AudioEvent, region: F, a: int, b: int, sr: int, cache: MaterialCache
) -> tuple[int, int]:
    """Slice of the region [0, len) selected by `ev.slice`, in region samples."""
    n = len(region)
    sl = ev.slice
    if sl is None:
        return 0, n
    where = f"audio event at {ev.start:g}s ({ev.asset})"
    if sl.by == "count":
        assert sl.count is not None
        return round(sl.index * n / sl.count), round((sl.index + 1) * n / sl.count)
    if sl.by == "times":
        cuts = [round(t * sr) for t in sl.times]
        if cuts[-1] >= n:
            raise MaterialError(
                f"{where}: slice time {sl.times[-1]:g}s is beyond the region ({n / sr:.3f}s)"
            )
        bounds = [0, *cuts, n]
        return bounds[sl.index], bounds[sl.index + 1]
    ons = cache.onsets(ev.asset, a, b, region)
    if sl.index >= len(ons):
        raise MaterialError(
            f"{where}: onset slice {sl.index} requested but {len(ons)} onsets were detected"
        )
    end = int(ons[sl.index + 1]) if sl.index + 1 < len(ons) else n
    return int(ons[sl.index]), end


def render_audio_event(
    ev: AudioEvent,
    sr: int,
    cache: MaterialCache,
    max_len: int | None = None,
    deadline: float | None = None,
) -> F:
    """Mono samples of one audio event (at most `dur` long, and at most `max_len`)."""
    where = f"audio event at {ev.start:g}s ({ev.asset})"
    x = cache.asset(ev.asset)
    a = int(round(ev.offset * sr))
    if a >= len(x):
        raise MaterialError(
            f"{where}: offset {ev.offset:g}s is at or beyond the asset end ({len(x) / sr:.3f}s)"
        )
    b = len(x) if ev.length is None else min(len(x), a + max(1, int(round(ev.length * sr))))
    region = x[a:b]
    s0, s1 = _slice_bounds(ev, region, a, b, sr, cache)
    if s1 <= s0:
        raise MaterialError(
            f"{where}: the selected slice is empty ({s1 - s0} samples at {sr} Hz; region "
            f"{len(region) / sr:.6f}s)"
        )
    seg = region[s0:s1]
    n_req = max(1, int(round(ev.dur * sr)))
    if max_len is not None:
        n_req = min(n_req, max_len)
    if n_req <= 0:
        return np.zeros(0)

    p_ratio = 2.0 ** (ev.pitch / 1200.0)
    ratio = ev.rate * p_ratio  # varispeed: pitch and speed together
    alpha = ev.stretch * p_ratio  # phase-vocoder stretch restoring the requested duration
    if not MIN_VARISPEED <= ratio <= MAX_VARISPEED:
        raise MaterialError(
            f"{where}: rate x pitch ratio {ratio:.4g} outside {MIN_VARISPEED:g}..{MAX_VARISPEED:g}"
        )
    if ratio > 1.0:
        seg = _antialias(seg, ratio)
    if ev.reverse:
        seg = seg[::-1]
    src = _Source(seg, ev.loop, int(round(ev.loop_xfade * sr)), ev.fade_shape)
    read: Reader = src.read if ratio == 1.0 else _varispeed(src.read, ratio)
    if src.length is None:
        n = n_req
    else:
        n = min(n_req, math.ceil(src.length / ratio * alpha))
    if alpha == 1.0:
        y = read(0, n)
    else:
        y = phase_vocoder(read, alpha, n, sr, deadline)

    fi = min(int(round(ev.fade_in * sr)), n // 2)
    fo = min(int(round(ev.fade_out * sr)), n // 2)
    if fi > 0:
        y[:fi] *= fade_curves(fi, ev.fade_shape)[0]
    if fo > 0:
        y[n - fo :] *= fade_curves(fo, ev.fade_shape)[1]
    return np.asarray(y * (ev.velocity * 10 ** (ev.gain_db / 20)), dtype=np.float64)

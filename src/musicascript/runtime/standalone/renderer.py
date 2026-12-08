"""Standalone runtime: Music IR -> multichannel audio, using only numpy/scipy DSP.

Signal flow: voice -> track (gain/pan/azimuth curves) -> bus FX chain -> master -> safety ceiling.
Works without any DAW or commercial plugin.

Continuous parameter control (Music IR 0.2.0): control curves on the parameters listed in
`CONTINUOUS_PARAMS` are rendered per sample (vectorised `np.interp`) over each voice's span
(instrument params) or over the whole piece (bus effect params). Values that enter sample-wise
arithmetic are applied per sample; recursive filter coefficients are updated per
`dsp.CONTROL_BLOCK` samples (see dsp.py). Other instrument params are sampled at note onset.
"""

from __future__ import annotations

import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf

from musicascript.ir.models import Bus, ControlCurve, DeviceDef, MusicIR, Track

from . import dsp

ENGINE_ID = "musicascript-standalone/0.1.0"
CEILING_DBFS = -1.0
MAX_RENDER_SECONDS_WALL = 600.0

AssetLoader = Callable[[str, int], np.ndarray]

# Parameters this runtime modulates continuously. Must equal the `continuous=True` flags of
# the language stdlib (checked by tests; the runtime does not import the language).
CONTINUOUS_PARAMS: dict[str, frozenset[str]] = {
    "synth.subtractive": frozenset({"cutoff", "resonance"}),
    "synth.fm": frozenset({"ratio", "index"}),
    "synth.noise": frozenset({"cutoff"}),
    "synth.granular": frozenset({"grain", "density", "jitter", "spread"}),
    "fx.reverb": frozenset({"size", "damp", "mix"}),
    "fx.delay": frozenset({"feedback", "mix"}),
    "fx.gain": frozenset({"level"}),
    "fx.lowpass": frozenset({"cutoff"}),
    "fx.highpass": frozenset({"cutoff"}),
    "fx.saturate": frozenset({"drive", "mix"}),
}


class RenderError(RuntimeError):
    pass


@dataclass
class RenderResult:
    sr: int
    mix: np.ndarray  # (n, channels)
    stems: dict[str, np.ndarray]
    report: dict[str, object] = field(default_factory=dict)


# ---------------------------------------------------------------- curves
def curve_values(c: ControlCurve, n: int, sr: int, start: int = 0) -> np.ndarray:
    """Per-sample values of `c` for samples start .. start+n-1 (absolute sample index)."""
    t = (start + np.arange(n)) / sr
    ts = np.array([p[0] for p in c.points])
    vs = np.array([p[1] for p in c.points])
    if len(ts) == 1:
        return np.full(n, vs[0])
    if c.interp == "step":
        idx = np.clip(np.searchsorted(ts, t, side="right") - 1, 0, len(vs) - 1)
        return vs[idx]
    if c.interp == "exp" and np.all(vs > 0):
        return np.exp(np.interp(t, ts, np.log(vs)))
    out = np.interp(t, ts, vs)
    if c.interp == "smooth":
        idx = np.clip(np.searchsorted(ts, t, side="right") - 1, 0, len(ts) - 2)
        span = np.maximum(ts[idx + 1] - ts[idx], 1e-9)
        u = np.clip((t - ts[idx]) / span, 0, 1)
        u = u * u * (3 - 2 * u)
        out = vs[idx] + (vs[idx + 1] - vs[idx]) * u
    return out


def curve_at(c: ControlCurve, t: float) -> float:
    """Value of a curve at a single time t (seconds); O(points), no sample buffer."""
    ts = [p[0] for p in c.points]
    vs = [p[1] for p in c.points]
    if len(ts) == 1 or t <= ts[0]:
        return float(vs[0])
    if t >= ts[-1]:
        return float(vs[-1])
    i = int(np.searchsorted(ts, t, side="right")) - 1
    if c.interp == "step":
        return float(vs[i])
    u = (t - ts[i]) / max(ts[i + 1] - ts[i], 1e-12)
    if c.interp == "smooth":
        u = u * u * (3 - 2 * u)
    if c.interp == "exp" and vs[i] > 0 and vs[i + 1] > 0:
        return float(np.exp(np.log(vs[i]) + (np.log(vs[i + 1]) - np.log(vs[i])) * u))
    return float(vs[i] + (vs[i + 1] - vs[i]) * u)


def _spatialize(
    mono: np.ndarray, channels: int, pan: np.ndarray, azimuth: np.ndarray | None
) -> np.ndarray:
    n = len(mono)
    out = np.zeros((n, channels))
    if channels == 1:
        out[:, 0] = mono
    elif channels == 2:
        theta = (np.clip(pan, -1, 1) + 1) * np.pi / 4
        out[:, 0] = mono * np.cos(theta)
        out[:, 1] = mono * np.sin(theta)
    else:
        az = (azimuth if azimuth is not None else np.zeros(n)) % 360.0
        pos = az / 360.0 * channels
        lo = np.floor(pos).astype(int) % channels
        hi = (lo + 1) % channels
        frac = pos - np.floor(pos)
        g_lo, g_hi = np.cos(frac * np.pi / 2), np.sin(frac * np.pi / 2)
        rows = np.arange(n)
        out[rows, lo] += mono * g_lo
        out[rows, hi] += mono * g_hi
    return out


# ---------------------------------------------------------------- voices
def _voice(
    dev: DeviceDef,
    freq: float | None,
    dur: float,
    vel: float,
    sr: int,
    rng: np.random.Generator,
    load_asset: AssetLoader | None,
    max_len: int | None = None,
    mods: dict[str, ControlCurve] | None = None,
    start: int = 0,
) -> np.ndarray:
    """One voice. `mods` maps continuous params to curves; they are rendered per sample over
    this voice's absolute span (start .. start+n)."""
    p = dev.params
    attack = _num(p, "attack", 0.01)
    release = _num(p, "release", 0.3)
    n_sus = max(1, int(dur * sr))
    n = n_sus + int(release * sr)
    if max_len is not None:  # never synthesise past the end of the piece
        n = max(1, min(n, max_len))
        n_sus = min(n_sus, n)
    f = freq or 220.0
    k = dev.kind
    curves = mods or {}

    def pv(key: str, default: float) -> dsp.P:
        c = curves.get(key)
        if c is None:
            return _num(p, key, default)
        return curve_values(c, n, sr, start)

    if k == "synth.sine":
        x = dsp.sine(f, n, sr)
    elif k == "synth.additive":
        x = dsp.additive(f, n, sr, _partials(p), _num(p, "inharmonicity", 0))
        dec = _num(p, "decay", 0)
        if dec > 0:
            x *= np.exp(-np.arange(n) / sr / dec * 6.9)
    elif k == "synth.subtractive":
        x = dsp.oscillator(str(p.get("wave", "saw")), f, n, sr)
        x = dsp.resonant_lowpass(x, sr, pv("cutoff", 2000), pv("resonance", 0.2))
        x /= max(1.0, float(np.max(np.abs(x))))
    elif k == "synth.fm":
        x = dsp.fm(
            f,
            n,
            sr,
            pv("ratio", 2),
            pv("index", 2),
            _num(p, "index_decay", 0),
        )
    elif k == "synth.noise":
        x = dsp.noise(str(p.get("color", "white")), n, rng)
        cut = pv("cutoff", 20000)
        if dsp.is_varying(cut) or dsp.scalar(cut) < sr / 2 * 0.9:
            x = dsp.butter(x, sr, cut, "lowpass")
    elif k == "synth.pluck":
        x = dsp.pluck(f, n, sr, _num(p, "decay", 2), _num(p, "brightness", 0.5), rng)
    elif k == "synth.granular":
        src = str(p.get("source", "sine"))
        material = None
        if src not in ("sine", "noise"):
            if load_asset is None:
                raise RenderError(f"granular source asset '{src}' needs an asset loader")
            material = load_asset(src, sr)
        st = dsp.granular(
            freq,
            n,
            sr,
            pv("grain", 0.06),
            pv("density", 40),
            pv("jitter", 0.3),
            pv("spread", 0.5),
            src,
            rng,
            material,
        )
        env = dsp.envelope(n_sus, n, sr, attack, release)
        return st * env[:, None] * vel
    elif k == "sampler":
        if load_asset is None:
            raise RenderError("sampler needs an asset loader (see musicascript.assets)")
        mat = load_asset(str(p["asset"]), sr)
        ratio = f / _num(p, "root", 261.6256)
        idx = np.arange(n) * ratio
        x = np.interp(idx, np.arange(len(mat)), mat, right=0.0)
    else:
        raise RenderError(f"standalone runtime has no implementation for '{k}'")
    env = dsp.envelope(n_sus, n, sr, attack, release)
    return x * env * vel


def _num(p: dict[str, float | str | list[float]], key: str, default: float) -> float:
    v = p.get(key, default)
    return float(v) if isinstance(v, int | float | str) else default


def _partials(p: dict[str, float | str | list[float]]) -> list[float]:
    v = p.get("partials", [1.0])
    return list(v) if isinstance(v, list) else [1.0]


def _seed(seed: int, name: str) -> int:
    return (seed * 1_000_003 + zlib.crc32(name.encode())) & 0x7FFFFFFF


# ---------------------------------------------------------------- tracks & buses
def _render_track(
    ir: MusicIR,
    tr: Track,
    sr: int,
    n: int,
    load_asset: AssetLoader | None,
    deadline: float | None = None,
) -> np.ndarray:
    dev = next(i for i in ir.instruments if i.id == tr.instrument)
    if dev.kind.startswith("plugin."):
        raise RenderError(f"'{dev.kind}' needs the plugin runtime (musicascript.runtime.plugin)")
    rng = np.random.default_rng(_seed(ir.seed, tr.id))
    mono = np.zeros(n)
    stereo_direct = np.zeros((n, 2))
    ctrl = {c.target: c for c in tr.controls}
    continuous = CONTINUOUS_PARAMS.get(dev.kind, frozenset())
    cont_ctrl = [k for k in ctrl if k in continuous]
    for ev in tr.events:
        s = int(ev.start * sr)
        if s >= n:
            continue
        freq = getattr(ev, "freq", None)
        params_dev = dev
        # non-continuous instrument params are sampled at note onset
        overrides = {
            k: curve_at(c, s / sr)
            for k, c in ctrl.items()
            if k in dev.params and k not in continuous
        }
        if overrides:
            params_dev = dev.model_copy(update={"params": {**dev.params, **overrides}})
        mods = {k: ctrl[k] for k in cont_ctrl}
        v = _voice(
            params_dev,
            freq,
            ev.dur,
            ev.velocity,
            sr,
            rng,
            load_asset,
            max_len=n - s,
            mods=mods,
            start=s,
        )
        if deadline is not None and time.monotonic() > deadline:
            raise RenderError("render exceeded wall-clock limit")
        e = min(s + len(v), n)
        if v.ndim == 2:
            stereo_direct[s:e] += v[: e - s]
        else:
            mono[s:e] += v[: e - s]
    gain = 10 ** (curve_values(ctrl["gain"], n, sr) / 20) if "gain" in ctrl else np.ones(n)
    pan = curve_values(ctrl["pan"], n, sr) if "pan" in ctrl else np.zeros(n)
    az = curve_values(ctrl["azimuth"], n, sr) if "azimuth" in ctrl else None
    out = _spatialize(mono * gain, ir.channels, pan, az)
    if np.any(stereo_direct):
        if ir.channels == 2:
            out += stereo_direct * gain[:, None]
        else:
            out += _spatialize(stereo_direct.mean(axis=1) * gain, ir.channels, pan, az)
    return out


def _apply_fx(
    x: np.ndarray, fx: DeviceDef, sr: int, curves: dict[str, ControlCurve] | None = None
) -> np.ndarray:
    """Apply one bus effect. `curves` (param -> curve) are rendered per sample from t = 0."""
    p = fx.params
    k = fx.kind
    n = x.shape[0]
    cs = curves or {}
    unknown = set(cs) - CONTINUOUS_PARAMS.get(k, frozenset())
    if unknown:
        raise RenderError(f"effect '{k}' cannot be controlled continuously: {sorted(unknown)}")

    def pv(key: str) -> dsp.P:
        c = cs.get(key)
        return curve_values(c, n, sr) if c is not None else _num(p, key, 0.0)

    if k == "fx.reverb":
        return dsp.reverb(x, sr, pv("size"), pv("damp"), pv("mix"))
    if k == "fx.delay":
        return dsp.delay(x, sr, _num(p, "time", 0.0), pv("feedback"), pv("mix"))
    if k == "fx.gain":
        return dsp.gain(x, pv("level"))
    if k == "fx.lowpass":
        return dsp.butter(x, sr, pv("cutoff"), "lowpass")
    if k == "fx.highpass":
        return dsp.butter(x, sr, pv("cutoff"), "highpass")
    if k == "fx.saturate":
        return dsp.saturate(x, pv("drive"), pv("mix"))
    raise RenderError(f"standalone runtime has no implementation for effect '{k}'")


def _bus_chain(x: np.ndarray, bus: Bus, sr: int) -> np.ndarray:
    """Bus effect chain (with its effect-parameter curves) followed by the bus gain."""
    by_dev: dict[str, dict[str, ControlCurve]] = {}
    for c in bus.controls:
        by_dev.setdefault(c.device or "", {})[c.target] = c
    for fx in bus.effects:
        x = _apply_fx(x, fx, sr, by_dev.get(fx.id))
    return x * 10 ** (bus.gain_db / 20)


def render(ir: MusicIR, sr: int = 48000, load_asset: AssetLoader | None = None) -> RenderResult:
    if sr not in (22050, 44100, 48000, 96000):
        raise RenderError("sample rate must be one of 22050, 44100, 48000, 96000")
    t0 = time.monotonic()
    n = int(np.ceil(ir.duration * sr))
    buses = {b.id: b for b in ir.buses}
    bus_in: dict[str | None, np.ndarray] = {}
    stems: dict[str, np.ndarray] = {}
    for tr in ir.tracks:
        x = _render_track(ir, tr, sr, n, load_asset, t0 + MAX_RENDER_SECONDS_WALL)
        bus_in[tr.bus] = bus_in.get(tr.bus, np.zeros_like(x)) + x
        # Stems are "solo-through-bus" renders: the track alone through its bus chain and
        # bus gain. For linear bus chains they sum exactly to the mix; for non-linear chains
        # (e.g. fx.saturate) they cannot, by definition.
        stem = x
        if tr.bus is not None:
            stem = _bus_chain(stem, buses[tr.bus], sr)
        stems[tr.id] = stem
        if time.monotonic() - t0 > MAX_RENDER_SECONDS_WALL:
            raise RenderError("render exceeded wall-clock limit")
    mix = np.zeros((n, ir.channels))
    for bid, x in bus_in.items():
        if bid is not None:
            x = _bus_chain(x, buses[bid], sr)
        mix += x
    if not np.all(np.isfinite(mix)):
        raise RenderError("render produced NaN/Inf")
    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    ceiling = 10 ** (CEILING_DBFS / 20)
    safety_gain = ceiling / peak if peak > ceiling else 1.0
    mix *= safety_gain
    for k in stems:
        stems[k] = stems[k] * safety_gain
    report = {
        "engine": ENGINE_ID,
        "sample_rate": sr,
        "channels": ir.channels,
        "duration_s": n / sr,
        "pre_ceiling_peak_dbfs": 20 * np.log10(peak) if peak > 0 else None,
        "safety_gain_db": 20 * np.log10(safety_gain),
        "tracks": [t.id for t in ir.tracks],
        "render_seconds": round(time.monotonic() - t0, 3),
        "midi_used": False,
    }
    return RenderResult(sr, mix, stems, report)


def write_wav(path: Path, audio: np.ndarray, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), audio, sr, subtype="PCM_24")


def export(result: RenderResult, out: Path, stems_dir: Path | None = None) -> list[Path]:
    written = [out]
    write_wav(out, result.mix, result.sr)
    if stems_dir is not None:
        for name, x in result.stems.items():
            p = stems_dir / f"{name}.wav"
            write_wav(p, x, result.sr)
            written.append(p)
    return written

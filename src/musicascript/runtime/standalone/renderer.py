"""Standalone runtime: Music IR -> multichannel audio, using only numpy/scipy DSP.

Signal flow: voice -> track (gain/pan/azimuth curves) -> bus FX chain -> master -> safety ceiling.
Works without any DAW or commercial plugin.

Audio events (Music IR 0.4.0) play their registered asset through `material.py` (region,
slicing, reverse, crossfaded loops, varispeed, phase-vocoder stretch / pitch-shift, fades);
their mono output is mixed into the track like a voice, so it is panned / spatialised and
goes through the bus chain and the -1 dBFS ceiling like everything else.

Spatial (Music IR 0.3.0): with `MusicIR.speakers` set, each track is panned onto that layout
by pairwise 2-D VBAP from its `azimuth` curve, attenuated by its `distance` curve (see
spatial.py and `layout_spatialize`). Without a layout the legacy panning is used unchanged.

Continuous parameter control (Music IR 0.2.0): control curves on the parameters listed in
`CONTINUOUS_PARAMS` are rendered per sample (vectorised `np.interp`) over each voice's span
(instrument params) or over the whole piece (bus effect params). Values that enter sample-wise
arithmetic are applied per sample; recursive filter coefficients are updated per
`dsp.CONTROL_BLOCK` samples (see dsp.py). Other instrument params are sampled at note onset.
"""

from __future__ import annotations

import re
import time
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf

from musicascript.echo import shorten
from musicascript.export.result import ExportError, safe_write_with
from musicascript.ir.models import (
    NAME_ID_PATTERN,
    Bus,
    ControlCurve,
    DeviceDef,
    MusicIR,
    Track,
    is_reserved_name,
    is_trajectory,
)

from . import dsp, material, spatial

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
# Of those, the ones that only enter recursive-filter coefficients: evaluated at control-block
# centres (dsp.CONTROL_BLOCK), never materialised per sample.
BLOCK_RATE_PARAMS: dict[str, frozenset[str]] = {
    "synth.subtractive": frozenset({"cutoff", "resonance"}),
    "synth.noise": frozenset({"cutoff"}),
    "fx.reverb": frozenset({"damp"}),
    "fx.lowpass": frozenset({"cutoff"}),
    "fx.highpass": frozenset({"cutoff"}),
}
# Resource caps on the bus graph (each curved effect costs a full pass over the piece).
MAX_FX_PER_BUS = 16
MAX_CONTROLS_PER_BUS = 64


# #188: memory budget of one render, checked from the IR alone before any audio buffer is
# allocated (see estimate_render_bytes). Configurable by the caller of `render` only: the CLI
# (`musica render --max-render-gib`) and the API server (`Settings.max_render_bytes`,
# `musica serve --max-render-gib`), never by a request body or an IR document.
# 8 GiB: the largest demo (06, 63 s x 8 ch x 7 tracks at 48 kHz) is estimated at 4.0 GiB
# (measured tracemalloc peak 3.4 GiB); a 1200 s stereo piece with 4 tracks at 48 kHz (15.7 GiB)
# needs a raised limit.
DEFAULT_MAX_RENDER_BYTES = 8 * 1024**3
# Full-length float64 buffers the estimate allows for besides the retained ones: per output
# channel (the spatialiser's output and gain matrix, a bus effect's working copy) and mono (a
# track's mono/stereo sums, gain/pan/azimuth/distance curves and their time grid, a voice
# that lasts the whole piece and its DSP temporaries).
_SCRATCH_MULTICHANNEL = 2
_SCRATCH_MONO = 16


class RenderError(RuntimeError):
    pass


def estimate_render_bytes(ir: MusicIR, sr: int, stems: bool = True, analysis: bool = False) -> int:
    """Conservative estimate of the peak float64 audio memory of rendering `ir` at `sr` (#188).

    With n = ceil(duration x sr) frames and c output channels, a render holds at once:
    each track's output (n x c), with stems also its ceiling-scaled stem copy (n x c); each
    bus's input and output and the unbussed sum (2 x buses + 1, n x c each); the mix (n x c);
    plus the scratch buffers above. Audio asset material is not counted (it is bounded by
    the asset files the local registry holds, not by the IR).

    `analysis=True`: the caller then runs `analyze` / `evaluate` on the mix while the result
    (mix and stems) is still alive, as the API worker, the CLI and the agent do. The estimate
    is then the larger of the render peak and that analysis peak (`analysis_peak_bytes`)."""
    n = int(np.ceil(ir.duration * sr))
    c = ir.channels
    per_track = 2 if stems else 1
    multichannel = per_track * len(ir.tracks) + 2 * len(ir.buses) + 1 + 1 + _SCRATCH_MULTICHANNEL
    need = n * 8 * (c * multichannel + _SCRATCH_MONO)
    if analysis:
        from musicascript.analysis import analysis_peak_bytes

        held = n * 8 * c * (1 + (len(ir.tracks) if stems else 0))  # the mix and the stems
        need = max(need, held + analysis_peak_bytes(n, c))
    return need


def _size(b: int) -> str:
    if b >= 1024**3:
        return f"{b / 1024**3:.1f} GiB"
    return f"{b / 1024**2:.1f} MiB" if b >= 1024**2 else f"{b} bytes"


def check_render_budget(
    ir: MusicIR,
    sr: int,
    stems: bool = True,
    max_bytes: int = DEFAULT_MAX_RENDER_BYTES,
    analysis: bool = False,
) -> None:
    """Raise RenderError if rendering `ir` (and, with `analysis`, analysing its mix) would
    need more than `max_bytes` (#188). Allocates nothing; call it before rendering."""
    need = estimate_render_bytes(ir, sr, stems, analysis)
    if need > max_bytes:
        raise RenderError(
            f"render would need about {_size(need)} of audio buffers "
            f"({ir.duration:g} s x {ir.channels} ch at {sr} Hz, {len(ir.tracks)} tracks, "
            f"{len(ir.buses)} buses{', with stems' if stems else ''}"
            f"{', with analysis' if analysis else ''}); the limit is {_size(max(max_bytes, 0))}. "
            "Shorten the piece, use fewer tracks, channels or a lower sample rate, or raise "
            "the limit (musica render / serve --max-render-gib)"
        )


@dataclass
class RenderResult:
    sr: int
    mix: np.ndarray  # (n, channels)
    stems: dict[str, np.ndarray]
    report: dict[str, object] = field(default_factory=dict)

    @property
    def nbytes(self) -> int:
        """Bytes held by the mix and the stems (#188: the agent counts the results it keeps
        against the budget of its next render)."""
        return int(self.mix.nbytes + sum(s.nbytes for s in self.stems.values()))


# Nyquist guard (#137). The IR allows pitches up to 24 kHz at every sample rate, so at 22.05
# or 44.1 kHz a pitch can lie at or above the Nyquist frequency sr/2, where a sampled
# oscillator aliases to a wrong, lower pitch. Voices of these kinds whose fundamental is at or
# above sr/2 are not synthesised, and an FM modulator at or above sr/2 is removed (the carrier
# plays unmodulated where it would alias). `synth.additive` drops each partial at or above
# sr/2 (dsp.additive_partials), and a voice none of whose partials is left is not synthesised.
# All are counted in `report["warnings"]`. The threshold is sr/2 itself for every synth (#147;
# additive used 0.95 x sr/2): sr/2 is where a sampled sine starts to alias, and a pitch below it
# is reproduced at its own frequency, so a margin would silence correct pitches. Filter cutoffs
# stay clipped to 0.95 x sr/2 for another reason: the bilinear transform's prewarping
# (tan(pi fc / sr)) diverges at sr/2. Not guarded: FM sidebands above sr/2 (FM is not
# band-limited), granular sine grains, the sampler's resampling and the pluck string (its delay
# line is at least 2 samples long). At 48 and 96 kHz no IR pitch (< 24000 Hz) reaches sr/2, so
# only an FM modulator (pitch x ratio, ratio up to 32) can trigger the guard there.
NYQUIST_GUARDED = frozenset({"synth.sine", "synth.fm", "synth.subtractive"})
# Where an FM ratio curve crosses sr/2, the modulation index fades to 0 over this many seconds
# before the crossing (and back in after it) instead of switching off. Switching the sidebands
# off within one sample spreads energy over the spectrum, a click: measured with ratio stepping
# 2.7 -> 2.8 on a 4 kHz carrier at 22.05 kHz (256-sample Hann frames, bins quiet in both steady
# states), the worst frame held -29.8 dB re the peak bin with the switch, -46.0 dB with this
# 10 ms linear fade (#147; tests/test_audio.py checks the same measure).
FM_GUARD_FADE = 0.01


@dataclass
class AliasLog:
    """What the Nyquist guard left out during one render."""

    silent: dict[str, int] = field(default_factory=dict)  # kind -> voices not synthesised
    fm_modulator: int = 0  # FM voices whose modulator was removed (wholly or in part)

    def warnings(self, sr: int) -> list[str]:
        ny = f"{sr / 2:g} Hz at {sr} Hz"
        out = [
            f"{k} voice(s) of {kind} at or above the Nyquist frequency ({ny}) were not "
            "synthesised (they would alias to a wrong pitch)"
            for kind, k in sorted(self.silent.items())
        ]
        if self.fm_modulator:
            out.append(
                f"{self.fm_modulator} synth.fm voice(s) had a modulator (pitch x ratio) at or "
                f"above the Nyquist frequency ({ny}); the carrier plays unmodulated there"
            )
        return out


# ---------------------------------------------------------------- curves
def curve_values(c: ControlCurve, n: int, sr: int, start: int = 0) -> np.ndarray:
    """Per-sample values of `c` for samples start .. start+n-1 (absolute sample index)."""
    return curve_at_times(c, (start + np.arange(n)) / sr)


def param_signal(
    c: ControlCurve, n: int, sr: int, start: int = 0, block_rate: bool = False
) -> dsp.PB:
    """A curve as a DSP parameter over samples start .. start+n-1.

    A curve that is constant over the span collapses to a float (so it renders exactly like
    the static parameter). Block-rate parameters are evaluated at control-block centres only.
    """
    if block_rate:
        vals = curve_at_times(c, (start + dsp.block_centres(n)) / sr)
        return float(vals[0]) if np.ptp(vals) == 0 else dsp.BlockCurve(vals)
    v = curve_values(c, n, sr, start)
    return float(v[0]) if np.ptp(v) == 0 else v


def curve_at_times(c: ControlCurve, t: np.ndarray) -> np.ndarray:
    """Values of `c` at the times `t` (seconds)."""
    n = len(t)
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
    deadline: float | None = None,
    aliasing: AliasLog | None = None,
) -> np.ndarray:
    """One voice. `mods` maps continuous params to curves; they are rendered per sample over
    this voice's absolute span (start .. start+n). An FM modulator at or above sr/2 is removed
    and counted in `aliasing` (see NYQUIST_GUARDED)."""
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
    block_rate = BLOCK_RATE_PARAMS.get(k, frozenset())

    def pv(key: str, default: float) -> dsp.PB:
        c = curves.get(key)
        if c is None:
            return _num(p, key, default)
        return param_signal(c, n, sr, start, key in block_rate)

    def ps(key: str, default: float) -> dsp.P:
        v = pv(key, default)
        assert not isinstance(v, dsp.BlockCurve)
        return v

    if k == "synth.sine":
        x = dsp.sine(f, n, sr)
    elif k == "synth.additive":
        x = dsp.additive(f, n, sr, _partials(p), _num(p, "inharmonicity", 0))
        dec = _num(p, "decay", 0)
        if dec > 0:
            x *= np.exp(-np.arange(n) / sr / dec * 6.9)
    elif k == "synth.subtractive":
        x = dsp.oscillator(str(p.get("wave", "saw")), f, n, sr)
        x = dsp.resonant_lowpass(x, sr, pv("cutoff", 2000), pv("resonance", 0.2), deadline)
        x /= max(1.0, float(np.max(np.abs(x))))
    elif k == "synth.fm":
        ratio, index = ps("ratio", 2), ps("index", 2)
        above = np.asarray(ratio) * f >= sr / 2  # the modulator would alias (#137)
        if np.any(above):
            if isinstance(ratio, np.ndarray):  # fade, not switch: a jump in index clicks (#147)
                index = index * dsp.fade_gate(above, round(FM_GUARD_FADE * sr))
            else:
                index = 0.0
            if aliasing is not None:
                aliasing.fm_modulator += 1
        x = dsp.fm(f, n, sr, ratio, index, _num(p, "index_decay", 0))
    elif k == "synth.noise":
        x = dsp.noise(str(p.get("color", "white")), n, rng)
        cut = pv("cutoff", 20000)
        if dsp.is_varying(cut) or dsp.scalar(cut) < sr / 2 * 0.9:
            x = dsp.butter(x, sr, cut, "lowpass", deadline)
    elif k == "synth.pluck":
        x = dsp.pluck(f, n, sr, _num(p, "decay", 2), _num(p, "brightness", 0.5), rng)
    elif k == "synth.granular":
        src = str(p.get("source", "sine"))
        grain_src = None
        if src not in ("sine", "noise"):
            if load_asset is None:
                raise RenderError(f"granular source asset '{src}' needs an asset loader")
            grain_src = load_asset(src, sr)
        st = dsp.granular(
            freq,
            n,
            sr,
            ps("grain", 0.06),
            ps("density", 40),
            ps("jitter", 0.3),
            ps("spread", 0.5),
            src,
            rng,
            grain_src,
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


def _additive_aliases(p: dict[str, float | str | list[float]], freq: float, sr: int) -> bool:
    """True if a `synth.additive` voice has sounding partials but all of them lie at or above
    sr/2, so the voice would be silent (#147)."""
    partials = _partials(p)
    inharm = _num(p, "inharmonicity", 0)
    return any(a != 0 for a in partials) and not dsp.additive_partials(freq, sr, partials, inharm)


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
    aliasing: AliasLog | None = None,
) -> np.ndarray:
    dev = next(i for i in ir.instruments if i.id == tr.instrument)
    if dev.kind.startswith("plugin."):
        raise RenderError(f"'{dev.kind}' needs the plugin runtime (musicascript.runtime.plugin)")
    rng = np.random.default_rng(_seed(ir.seed, tr.id))
    mono = np.zeros(n)
    stereo_direct = np.zeros((n, 2))
    # instrument params and legacy mixer targets; the layout trajectory is read separately
    ctrl = {c.target: c for c in tr.controls if not is_trajectory(c)}
    continuous = CONTINUOUS_PARAMS.get(dev.kind, frozenset())
    cont_ctrl = [k for k in ctrl if k in continuous]
    mat = material.MaterialCache(load_asset, sr)
    for ev in tr.events:
        s = int(ev.start * sr)
        if s >= n:
            continue
        if ev.kind == "audio":
            try:
                v = material.render_audio_event(ev, sr, mat, max_len=n - s, deadline=deadline)
            except material.MaterialError as err:
                raise RenderError(f"track {tr.id}: {err}") from None
            mono[s : s + len(v)] += v
            continue
        freq = getattr(ev, "freq", None)
        if dev.kind in NYQUIST_GUARDED and freq is not None and freq >= sr / 2:
            if aliasing is not None:  # would alias (#137): not synthesised
                aliasing.silent[dev.kind] = aliasing.silent.get(dev.kind, 0) + 1
            continue
        params_dev = dev
        # non-continuous instrument params are sampled at note onset
        overrides = {
            k: curve_at(c, s / sr)
            for k, c in ctrl.items()
            if k in dev.params and k not in continuous
        }
        if overrides:
            params_dev = dev.model_copy(update={"params": {**dev.params, **overrides}})
        if (
            dev.kind == "synth.additive"
            and freq is not None
            and _additive_aliases(params_dev.params, freq, sr)
        ):
            if aliasing is not None:  # every partial would alias (#147): nothing to synthesise
                aliasing.silent[dev.kind] = aliasing.silent.get(dev.kind, 0) + 1
            continue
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
            deadline=deadline,
            aliasing=aliasing,
        )
        if deadline is not None and time.monotonic() > deadline:
            raise RenderError("render exceeded wall-clock limit")
        e = min(s + len(v), n)
        if v.ndim == 2:
            stereo_direct[s:e] += v[: e - s]
        else:
            mono[s:e] += v[: e - s]
    gain = 10 ** (curve_values(ctrl["gain"], n, sr) / 20) if "gain" in ctrl else np.ones(n)
    az = curve_values(ctrl["azimuth"], n, sr) if "azimuth" in ctrl else None
    if ir.speakers is not None:
        # layout path: granular stereo voices are folded to mono, then panned like the rest
        src = mono + stereo_direct.mean(axis=1) if np.any(stereo_direct) else mono
        return layout_spatialize(ir, tr, src * gain, sr)
    pan = curve_values(ctrl["pan"], n, sr) if "pan" in ctrl else np.zeros(n)
    out = _spatialize(mono * gain, ir.channels, pan, az)
    if np.any(stereo_direct):
        if ir.channels == 2:
            out += stereo_direct * gain[:, None]
        else:
            out += _spatialize(stereo_direct.mean(axis=1) * gain, ir.channels, pan, az)
    return out


def _apply_fx(
    x: np.ndarray,
    fx: DeviceDef,
    sr: int,
    curves: dict[str, ControlCurve] | None = None,
    deadline: float | None = None,
) -> np.ndarray:
    """Apply one bus effect. `curves` (param -> curve) are evaluated from t = 0."""
    p = fx.params
    k = fx.kind
    n = x.shape[0]
    cs = curves or {}
    unknown = set(cs) - CONTINUOUS_PARAMS.get(k, frozenset())
    if unknown:
        raise RenderError(f"effect '{k}' cannot be controlled continuously: {sorted(unknown)}")
    block_rate = BLOCK_RATE_PARAMS.get(k, frozenset())

    def pv(key: str) -> dsp.PB:
        c = cs.get(key)
        if c is None:
            return _num(p, key, 0.0)
        return param_signal(c, n, sr, 0, key in block_rate)

    def ps(key: str) -> dsp.P:
        v = pv(key)
        assert not isinstance(v, dsp.BlockCurve)
        return v

    dsp.check_deadline(deadline)
    if k == "fx.reverb":
        return dsp.reverb(x, sr, ps("size"), pv("damp"), ps("mix"), deadline)
    if k == "fx.delay":
        return dsp.delay(x, sr, _num(p, "time", 0.0), ps("feedback"), ps("mix"), deadline)
    if k == "fx.gain":
        return dsp.gain(x, ps("level"))
    if k == "fx.lowpass":
        return dsp.butter(x, sr, pv("cutoff"), "lowpass", deadline)
    if k == "fx.highpass":
        return dsp.butter(x, sr, pv("cutoff"), "highpass", deadline)
    if k == "fx.saturate":
        return dsp.saturate(x, ps("drive"), ps("mix"))
    raise RenderError(f"standalone runtime has no implementation for effect '{k}'")


def _bus_chain(x: np.ndarray, bus: Bus, sr: int, deadline: float | None = None) -> np.ndarray:
    """Bus effect chain (with its effect-parameter curves) followed by the bus gain."""
    if len(bus.effects) > MAX_FX_PER_BUS or len(bus.controls) > MAX_CONTROLS_PER_BUS:
        raise RenderError(
            f"bus {bus.id}: at most {MAX_FX_PER_BUS} effects and {MAX_CONTROLS_PER_BUS} controls"
        )
    by_dev: dict[str, dict[str, ControlCurve]] = {}
    for c in bus.controls:
        by_dev.setdefault(c.device or "", {})[c.target] = c
    for fx in bus.effects:
        x = _apply_fx(x, fx, sr, by_dev.get(fx.id), deadline)
    return x * 10 ** (bus.gain_db / 20)


def render(
    ir: MusicIR,
    sr: int = 48000,
    load_asset: AssetLoader | None = None,
    stems: bool = True,
    max_bytes: int = DEFAULT_MAX_RENDER_BYTES,
) -> RenderResult:
    """Render the IR. `stems=False` skips the per-track solo-through-bus renders (each costs a
    full pass of its bus chain); `RenderResult.stems` is then empty. Every stage, including
    bus chains, is bounded by MAX_RENDER_SECONDS_WALL; the audio buffers by `max_bytes`
    (checked before anything is allocated, see check_render_budget)."""
    if sr not in (22050, 44100, 48000, 96000):
        raise RenderError("sample rate must be one of 22050, 44100, 48000, 96000")
    check_render_budget(ir, sr, stems, max_bytes)
    try:
        return _render(ir, sr, load_asset, stems)
    except dsp.DeadlineExceeded as e:
        raise RenderError(str(e)) from None


def _render(ir: MusicIR, sr: int, load_asset: AssetLoader | None, want_stems: bool) -> RenderResult:
    t0 = time.monotonic()
    deadline = t0 + MAX_RENDER_SECONDS_WALL
    n = int(np.ceil(ir.duration * sr))
    buses = {b.id: b for b in ir.buses}
    bus_in: dict[str | None, np.ndarray] = {}
    track_out: dict[str, np.ndarray] = {}
    aliasing = AliasLog()
    for tr in ir.tracks:
        x = _render_track(ir, tr, sr, n, load_asset, deadline, aliasing)
        bus_in[tr.bus] = bus_in.get(tr.bus, np.zeros_like(x)) + x
        if want_stems:
            track_out[tr.id] = x
        dsp.check_deadline(deadline)
    mix = np.zeros((n, ir.channels))
    bus_out: dict[str | None, np.ndarray] = {}
    for bid, x in bus_in.items():
        if bid is not None:
            x = _bus_chain(x, buses[bid], sr, deadline)
        bus_out[bid] = x
        mix += x
    # Stems are "solo-through-bus" renders: the track alone through its bus chain and bus
    # gain. For linear bus chains they sum exactly to the mix; for non-linear chains (e.g.
    # fx.saturate) they cannot, by definition. A track alone on its bus reuses the bus output.
    stems: dict[str, np.ndarray] = {}
    per_bus = {b: sum(1 for t in ir.tracks if t.bus == b) for b in bus_in}
    for tr in ir.tracks if want_stems else []:
        x = track_out[tr.id]
        if tr.bus is not None:
            x = (
                bus_out[tr.bus]
                if per_bus[tr.bus] == 1
                else _bus_chain(x, buses[tr.bus], sr, deadline)
            )
        stems[tr.id] = x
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
        "audio_events": sum(1 for t in ir.tracks for e in t.events if e.kind == "audio"),
        "speakers": speaker_report(ir),
        "render_seconds": round(time.monotonic() - t0, 3),
        "midi_used": False,
    }
    warnings = aliasing.warnings(sr)
    if warnings:  # only then, so reports of renders without them are unchanged
        report["warnings"] = warnings
    return RenderResult(sr, mix, stems, report)


def layout_spatialize(ir: MusicIR, tr: Track, mono: np.ndarray, sr: int) -> np.ndarray:
    """Pan a track's (already gain-scaled) mono signal onto `ir.speakers` from its
    `azimuth` / `distance` curves. Shared with the plugin runtime."""
    if ir.speakers is None:
        raise RenderError("layout_spatialize needs a speaker layout")
    n = len(mono)
    ctrl = {c.target: c for c in tr.controls if c.device is None}
    az = curve_values(ctrl["azimuth"], n, sr) if "azimuth" in ctrl else None
    dist = curve_values(ctrl["distance"], n, sr) if "distance" in ctrl else None
    spk = [s.azimuth for s in ir.speakers.speakers]
    return spatial.spatialize(mono, spk, az, dist)


def speaker_report(ir: MusicIR) -> dict[str, object] | None:
    if ir.speakers is None:
        return None
    return {
        "layout": ir.speakers.name,
        "azimuths_deg": [sp.azimuth for sp in ir.speakers.speakers],
        "panning": "vbap-2d-pairwise-constant-power",
        "distance_law": "inverse-distance, unity within 1 m",
        # horizontal layouts: elevation is carried in the IR but does not change the gains
        "elevation_ignored_tracks": [
            # only the trajectory: a device-qualified `elevation` is a plugin parameter
            t.id
            for t in ir.tracks
            if any(is_trajectory(c) and c.target == "elevation" for c in t.controls)
        ],
    }


def write_wav(path: Path, audio: np.ndarray, sr: int) -> None:
    """Write a 24-bit WAV atomically, refusing to follow a symlink at `path` (#187)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        safe_write_with(path, lambda f: sf.write(f, audio, sr, subtype="PCM_24", format="WAV"))
    except ExportError as e:
        raise RenderError(str(e)) from e


def stem_paths(names: Iterable[str], stems_dir: Path) -> dict[str, Path]:
    """The file of each stem: `<stems_dir>/<name>.wav`, checked before anything is written.

    #187: a stem name is a track id. The IR schema already restricts it to a NAME, but a
    `RenderResult` can come from any runtime, so this checks again: each name must be a
    NAME, the file must sit directly in `stems_dir` (also not through a symlink), and no two
    names may differ only in case (they would be one file on a case-insensitive filesystem).
    #198: a Windows reserved name (`CON`, `nul`, `COM1`, ...) is refused as well.
    """
    root = stems_dir.resolve()
    seen: dict[str, str] = {}
    out: dict[str, Path] = {}
    for name in names:
        if not isinstance(name, str) or re.fullmatch(NAME_ID_PATTERN, name) is None:
            raise RenderError(f"stem name {shorten(str(name))!r} is not a valid track id")
        if is_reserved_name(name):  # #198: `CON.wav`, `nul.wav`, ... are devices on Windows
            raise RenderError(f"stem name {name!r} is a reserved file name on Windows")
        key = name.casefold()
        if key in seen:
            raise RenderError(
                f"stems {shorten(seen[key])!r} and {shorten(name)!r} would be the same file "
                "on a case-insensitive filesystem"
            )
        seen[key] = name
        path = stems_dir / f"{name}.wav"
        if path.resolve().parent != root:
            raise RenderError(f"stem {shorten(name)!r} would be written outside the stems dir")
        out[name] = path
    return out


def export(result: RenderResult, out: Path, stems_dir: Path | None = None) -> list[Path]:
    """Write the mix to `out` and, with `stems_dir`, one `<track id>.wav` per stem there.
    Every stem name is checked before any file is written (`stem_paths`)."""
    paths: dict[str, Path] = {}
    if stems_dir is not None:
        stems_dir.mkdir(parents=True, exist_ok=True)
        paths = stem_paths(result.stems, stems_dir)
    written = [out]
    write_wav(out, result.mix, result.sr)
    for name, path in paths.items():
        write_wav(path, result.stems[name], result.sr)
        written.append(path)
    return written

"""Plugin runtime: Music IR -> audio, with VST3/AU instruments and effects.

Tracks whose instrument is `plugin.<registry id>` are rendered by the real plugin (MIDI is
used only as the internal transport to it). Bus effects `plugin.<registry id>` process the
bus audio through the real plugin. Everything else is rendered by the standalone runtime,
and the mix gets the same -1 dBFS ceiling, sample-rate whitelist and wall-clock limit.

Unavailable plugins never pass silently: by default rendering fails with a diagnostic; with
`fallback="standalone"` the instrument is replaced by `synth.sine` (effects are bypassed)
and every substitution is listed in `report["fallbacks"]` and as a `report["warnings"]` line.
Overlapping microtonal notes on a plugin instrument need a multitimbral or MPE-capable
instrument; the plugin entry says so (`requires`) and a warning repeats it.
"""

from __future__ import annotations

import time
from typing import Literal

import numpy as np

from musicascript.ir.models import Bus, DeviceDef, MusicIR, Track
from musicascript.runtime.standalone.renderer import (
    CEILING_DBFS,
    DEFAULT_MAX_RENDER_BYTES,
    MAX_RENDER_SECONDS_WALL,
    AliasLog,
    AssetLoader,
    RenderError,
    RenderResult,
    _apply_fx,
    _render_track,
    _spatialize,
    check_render_budget,
    curve_values,
    layout_spatialize,
    speaker_report,
)

from . import untrusted
from .base import PluginError, PluginParamError, PluginUnavailableError, Role
from .executor import Executor, Job, JobResult, SubprocessExecutor
from .midi import BEND_RANGE_SEMITONES, NoteSpec, plan_midi
from .params import is_mixer_control
from .resolve import PLUGIN_KIND_PREFIX, record_parameters, registry_id, resolve_spec

ENGINE_ID = "musicascript-plugin/0.1.0"
SAMPLE_RATES = (22050, 44100, 48000, 96000)
# Plugin audio crosses process boundaries as float32 files: 600 s at 96 kHz stereo = 440 MB.
MAX_PLUGIN_AUDIO_SECONDS = 600.0
# One plugin job (load + render) may take at most this long; a hung plugin is killed then,
# leaving time for the fallback and the rest of the render.
PLUGIN_JOB_TIMEOUT_S = 60.0
FALLBACK_INSTRUMENT = "synth.sine"
Fallback = Literal["error", "standalone"]
MULTICHANNEL_REQUIREMENT = "multitimbral or MPE-capable instrument"


def is_plugin(dev: DeviceDef) -> bool:
    return dev.kind.startswith(PLUGIN_KIND_PREFIX)


def uses_plugins(ir: MusicIR) -> bool:
    return any(is_plugin(d) for d in ir.instruments) or any(
        is_plugin(fx) for b in ir.buses for fx in b.effects
    )


class _Ctx:
    def __init__(self, ir: MusicIR, sr: int, executor: Executor, fallback: Fallback) -> None:
        self.ir, self.sr, self.executor, self.fallback = ir, sr, executor, fallback
        self.n = int(np.ceil(ir.duration * sr))
        self.t0 = time.monotonic()
        self.plugins: list[dict[str, object]] = []
        self.fallbacks: list[dict[str, str]] = []
        self.dead: dict[str, PluginUnavailableError] = {}  # device id -> why
        self.aliasing = AliasLog()  # standalone voices left out above Nyquist (#137)
        self.warnings: list[str] = []  # plugin fallbacks and requirements, in render order

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:  # e.g. one instrument played by several tracks
            self.warnings.append(msg)

    def remaining(self) -> float:
        left = MAX_RENDER_SECONDS_WALL - (time.monotonic() - self.t0)
        if left <= 0:
            raise RenderError("render exceeded wall-clock limit")
        return left

    def job_timeout(self) -> float:
        """Per-job limit; keeps a reserve of the wall-clock budget for fallback and mixing."""
        left = self.remaining()
        return max(0.1, min(PLUGIN_JOB_TIMEOUT_S, left - min(5.0, 0.25 * left)))

    def run(self, dev: DeviceDef, role: Role, **kw: object) -> JobResult:
        if dev.id in self.dead:  # e.g. a stem re-render: never relaunch a failed plugin
            raise self.dead[dev.id]
        comp = dev.params.get("component")
        if comp is not None and not isinstance(comp, str):
            raise PluginParamError(f"{dev.id}: component must be a string")
        try:
            spec = resolve_spec(registry_id(dev.kind), role, comp)
            job = Job(spec=spec, role=role, device=dev.id, params=dict(dev.params), sr=self.sr,
                      n=self.n, **kw)  # type: ignore[arg-type]  # fmt: skip
            res = self.executor.run(job, self.job_timeout())
        except PluginUnavailableError as e:
            self.dead[dev.id] = e
            raise
        record_parameters(spec, res.parameters)
        entry: dict[str, object] = {
            "device": dev.id,
            "role": role,
            "asset_id": spec.asset_id,
            "format": spec.format,
            "backend": res.backend,
            "parameters_reported": len(res.parameters),
            "parameters_set": sorted(k for k in dev.params if k != "component"),
            "automated": res.automated,
            "seconds": round(res.seconds, 3),
        }
        entry.update(untrusted.host_info(res.host_info))  # allow-listed keys only
        if res.automated:
            entry["automation_step_frames"] = res.automation_step
        if role == "instrument":
            entry.update(res.midi)
            # The plan is deterministic, so the parent recomputes this count itself and
            # never reports the worker's (allow-listed, validated) value (#205, #212).
            entry.pop("dropped_notes", None)
            notes: list[NoteSpec] = kw.get("notes") or []  # type: ignore[assignment]
            plan = plan_midi(notes, self.sr, self.n)
            dropped = plan.dropped_notes
            if dropped:
                entry["dropped_notes"] = dropped
                self.warn(
                    f"plugin instrument '{dev.id}': {dropped} note(s) were not sent as notes of "
                    "their own: more notes with different pitch bends started at the same time "
                    "than there are MIDI channels for them (14), or a note repeated the same key "
                    "starting at the same time (merged into one note)"
                )
            if res.midi.get("microtonal_notes"):
                entry["pitch_bend_range_semitones_assumed"] = BEND_RANGE_SEMITONES
            overlapping = int(res.midi.get("overlapping_bent_notes") or 0)
            if overlapping:
                entry["requires"] = MULTICHANNEL_REQUIREMENT
                chans = ", ".join(str(c) for c in res.midi.get("channels_used") or [])
                self.warn(
                    f"plugin instrument '{dev.id}': {overlapping} overlapping microtonal note(s) "
                    "need their own MIDI channels, so every note was sent on a channel other "
                    f"than 1 (channels used: {chans}) and channel 1 carries no notes and no pitch "
                    "bend (it can be an MPE lower-zone master channel); they sound at the "
                    f"written pitch only on a {MULTICHANNEL_REQUIREMENT} that receives on "
                    "every channel (no MPE configuration message is sent; set the instrument "
                    "to MPE or multi-channel mode)"
                )
            if plan.shared_notes:  # recomputed here too, like dropped_notes
                entry["shared_notes"] = plan.shared_notes
                self.warn(
                    f"plugin instrument '{dev.id}': {plan.shared_notes} note(s) share a MIDI "
                    "channel with another sounding note at the same pitch bend (free member "
                    "channels ran short or were kept for microtonal notes); their pitch is right, "
                    "but MPE synths that play each member channel monophonically cut the earlier "
                    "note when the next one starts"
                )
        self.plugins.append(entry)
        return res

    def unavailable(self, dev: DeviceDef, role: str, e: PluginUnavailableError) -> None:
        why = untrusted.message(e)  # may quote what a plugin worker reported
        if self.fallback != "standalone":
            raise RenderError(f"plugin {role} '{dev.id}' unavailable: {why}") from e
        if any(f["device"] == dev.id for f in self.fallbacks):
            return
        sub = FALLBACK_INSTRUMENT if role == "instrument" else "bypass"
        self.fallbacks.append({"device": dev.id, "role": role, "reason": why, "substitute": sub})
        what = f"replaced by {sub}" if role == "instrument" else "bypassed"
        self.warn(f"plugin {role} '{dev.id}' unavailable, {what} (fallback): {why}")


def _notes(tr: Track) -> list[NoteSpec]:
    out = []
    for ev in tr.events:
        if ev.kind == "audio":
            raise RenderError(
                f"track {tr.id}: audio events cannot be played by a plugin instrument"
            )
        if ev.freq is None:
            raise RenderError(
                f"track {tr.id}: a plugin instrument needs a pitch for every event "
                f"(event at {ev.start:g} s has none)"
            )
        out.append(NoteSpec(ev.start, ev.dur, ev.freq, ev.velocity))
    return out


def _to_bus_channels(stereo: np.ndarray, tr: Track, ir: MusicIR, sr: int) -> np.ndarray:
    """Apply the track's mixer controls to plugin stereo output.

    Stereo pieces: gain, and `pan` as a balance control (left gain min(1, 1 - pan), right
    gain min(1, 1 + pan); centre is unity). `azimuth` only applies to pieces with more than
    two channels, as in the standalone runtime. Other channel counts: downmix + spatialise.
    With a speaker layout (IR 0.3.0) the plugin output is folded to mono and panned by VBAP
    with distance attenuation, exactly like a standalone track (see `layout_spatialize`).
    """
    n = len(stereo)
    stereo = np.asarray(stereo, dtype=np.float64)
    ctrl = {c.target: c for c in tr.controls}
    gain = 10 ** (curve_values(ctrl["gain"], n, sr) / 20) if "gain" in ctrl else np.ones(n)
    if ir.speakers is not None:
        return layout_spatialize(ir, tr, stereo.mean(axis=1) * gain, sr)
    pan = np.clip(curve_values(ctrl["pan"], n, sr), -1, 1) if "pan" in ctrl else np.zeros(n)
    if ir.channels == 2:
        bal = np.stack([np.minimum(1.0, 1.0 - pan), np.minimum(1.0, 1.0 + pan)], axis=1)
        return stereo * gain[:, None] * bal
    az = curve_values(ctrl["azimuth"], n, sr) if "azimuth" in ctrl else None
    return _spatialize(stereo.mean(axis=1) * gain, ir.channels, pan, az)


def _plugin_track(
    ctx: _Ctx, tr: Track, dev: DeviceDef, load_asset: AssetLoader | None
) -> np.ndarray:
    try:
        notes = _notes(tr)
        curves = [c for c in tr.controls if not is_mixer_control(c)]
        res = ctx.run(dev, "instrument", notes=notes, curves=curves)
        assert res.audio is not None
        return _to_bus_channels(res.audio, tr, ctx.ir, ctx.sr)
    except PluginUnavailableError as e:
        ctx.unavailable(dev, "instrument", e)
    sub = DeviceDef(id=dev.id, kind=FALLBACK_INSTRUMENT)
    ir2 = ctx.ir.model_copy(update={"instruments": [sub]})
    tr2 = tr.model_copy(update={"controls": [c for c in tr.controls if is_mixer_control(c)]})
    deadline = ctx.t0 + MAX_RENDER_SECONDS_WALL
    return _render_track(ir2, tr2, ctx.sr, ctx.n, load_asset, deadline, ctx.aliasing)


def _plugin_fx(ctx: _Ctx, x: np.ndarray, fx: DeviceDef) -> np.ndarray:
    ch = x.shape[1]
    if ch > 2:
        raise RenderError(f"plugin effect '{fx.id}' supports 1- or 2-channel pieces only")
    stereo = np.repeat(x, 2, axis=1) if ch == 1 else x
    try:
        res = ctx.run(fx, "effect", audio=stereo, curves=[])
    except PluginUnavailableError as e:
        ctx.unavailable(fx, "effect", e)
        return x
    assert res.audio is not None
    y = np.asarray(res.audio, dtype=np.float64)
    return y.mean(axis=1, keepdims=True) if ch == 1 else y


def _bus_chain(ctx: _Ctx, x: np.ndarray, bus: Bus) -> np.ndarray:
    for fx in bus.effects:
        x = _plugin_fx(ctx, x, fx) if is_plugin(fx) else _apply_fx(x, fx, ctx.sr)
        ctx.remaining()
    return x * 10 ** (bus.gain_db / 20)


def render(
    ir: MusicIR,
    sr: int = 48000,
    load_asset: AssetLoader | None = None,
    executor: Executor | None = None,
    fallback: Fallback = "error",
    stems: bool = True,
    max_bytes: int = DEFAULT_MAX_RENDER_BYTES,
) -> RenderResult:
    """Render with plugins. `stems=False` skips the solo-through-bus stems, which would
    otherwise run each plugin bus effect once more per track. `max_bytes` bounds the audio
    buffers as in the standalone runtime (#188)."""
    if sr not in SAMPLE_RATES:
        raise RenderError("sample rate must be one of 22050, 44100, 48000, 96000")
    if ir.duration > MAX_PLUGIN_AUDIO_SECONDS:
        raise RenderError(f"plugin rendering is limited to {MAX_PLUGIN_AUDIO_SECONDS:g} s")
    check_render_budget(ir, sr, stems, max_bytes)
    ctx = _Ctx(ir, sr, executor or SubprocessExecutor(), fallback)
    devs = {d.id: d for d in ir.instruments}
    buses = {b.id: b for b in ir.buses}
    deadline = ctx.t0 + MAX_RENDER_SECONDS_WALL
    try:
        bus_in: dict[str | None, np.ndarray] = {}
        dry: dict[str, np.ndarray] = {}
        for tr in ir.tracks:
            dev = devs[tr.instrument]
            if is_plugin(dev):
                x = _plugin_track(ctx, tr, dev, load_asset)
            else:
                x = _render_track(ir, tr, sr, ctx.n, load_asset, deadline, ctx.aliasing)
            ctx.remaining()
            bus_in[tr.bus] = bus_in.get(tr.bus, np.zeros_like(x)) + x
            dry[tr.id] = x
        mix = np.zeros((ctx.n, ir.channels))
        bus_out: dict[str, np.ndarray] = {}
        for bid, x in bus_in.items():
            if bid is None:
                mix += x
            else:
                bus_out[bid] = _bus_chain(ctx, x, buses[bid])
                mix += bus_out[bid]
        # Stems are solo-through-bus renders, as in the standalone runtime. A track alone on
        # its bus reuses the bus output instead of running the plugin chain again.
        out_stems: dict[str, np.ndarray] = {}
        per_bus = {b: sum(t.bus == b for t in ir.tracks) for b in bus_out}
        for tr in ir.tracks if stems else []:
            if tr.bus is None:
                out_stems[tr.id] = dry[tr.id]
            elif per_bus[tr.bus] == 1:
                out_stems[tr.id] = bus_out[tr.bus]
            else:
                out_stems[tr.id] = _bus_chain(ctx, dry[tr.id], buses[tr.bus])
    except PluginParamError as e:
        raise RenderError(str(e)) from e
    except PluginError as e:
        raise RenderError(f"plugin runtime: {e}") from e
    if not np.all(np.isfinite(mix)):
        raise RenderError("render produced NaN/Inf")
    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    ceiling = 10 ** (CEILING_DBFS / 20)
    safety_gain = ceiling / peak if peak > ceiling else 1.0
    mix *= safety_gain
    for k in out_stems:
        out_stems[k] = out_stems[k] * safety_gain
    report: dict[str, object] = {
        "engine": ENGINE_ID,
        "sample_rate": sr,
        "channels": ir.channels,
        "duration_s": ctx.n / sr,
        "pre_ceiling_peak_dbfs": 20 * np.log10(peak) if peak > 0 else None,
        "safety_gain_db": 20 * np.log10(safety_gain),
        "tracks": [t.id for t in ir.tracks],
        "speakers": speaker_report(ir),
        "render_seconds": round(time.monotonic() - ctx.t0, 3),
        "plugins": ctx.plugins,
        "fallbacks": ctx.fallbacks,
        "plugin_isolation": str(getattr(ctx.executor, "isolation", "unknown")),
        "midi_used": any(p["role"] == "instrument" for p in ctx.plugins),
        "midi_role": "internal transport to plugin instruments only",
    }
    warnings = ctx.aliasing.warnings(sr) + ctx.warnings
    if warnings:  # as in the standalone report: only when there are some
        report["warnings"] = warnings
    return RenderResult(sr, mix, out_stems, report)

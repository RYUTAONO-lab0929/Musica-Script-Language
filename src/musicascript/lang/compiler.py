"""Compiler: AST -> Music IR, with semantic/type checking.

Deterministic and side-effect free: no file, network or clock access. Resource limits guard
against runaway programs (e.g. ones written by an LLM).
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field

from musicascript import tuning as T
from musicascript.ir import models as IR

from . import ast as A
from .diagnostics import Diagnostic, MusicaError
from .parser import parse
from .stdlib import DEVICES, EFFECT_KINDS, INSTRUMENT_KINDS, TRACK_CONTROLS, Param

COMPILER_ID = "musicascript-compiler/0.1.0"
MAX_EVENTS = 50_000
MAX_DURATION_S = 1200.0
MAX_REPEAT = 2_000
MAX_LET_DEPTH = 32
MAX_FX_PER_BUS = 16  # same caps as the standalone runtime (each curved effect is a full pass)
MAX_CONTROLS_PER_BUS = 64
DEFAULT_TAIL_S = 2.0


# ---------------------------------------------------------------- time
class TempoMap:
    """Piecewise tempo: optional linear ramp from bpm0 to bpm1 over `ramp_beats`, then constant."""

    def __init__(self, bpm0: float, bpm1: float | None = None, ramp_beats: float = 0.0):
        self.bpm0 = bpm0
        self.bpm1 = bpm1 if bpm1 is not None else bpm0
        self.ramp = ramp_beats if bpm1 is not None and bpm1 != bpm0 else 0.0

    def __repr__(self) -> str:
        return f"TempoMap(bpm0={self.bpm0!r}, bpm1={self.bpm1!r}, ramp_beats={self.ramp!r})"

    def seconds(self, beat: float) -> float:
        if self.ramp <= 0:
            return beat * 60.0 / self.bpm0
        k = (self.bpm1 - self.bpm0) / self.ramp
        b = min(beat, self.ramp)
        # log1p/expm1 keep full precision when bpm1 is close to bpm0 (k -> 0)
        t = 60.0 / k * math.log1p(k * b / self.bpm0)
        if beat > self.ramp:
            t += (beat - self.ramp) * 60.0 / self.bpm1
        return t

    def beats(self, seconds: float) -> float:
        if self.ramp <= 0:
            return seconds * self.bpm0 / 60.0
        k = (self.bpm1 - self.bpm0) / self.ramp
        t_ramp = self.seconds(self.ramp)
        if seconds <= t_ramp:
            return self.bpm0 * math.expm1(k * seconds / 60.0) / k
        return self.ramp + (seconds - t_ramp) * self.bpm1 / 60.0

    def segments(self) -> list[IR.TempoSegment]:
        if self.ramp <= 0:
            return [IR.TempoSegment(start_beat=0, start_time=0, bpm=self.bpm0, bpm_end=self.bpm0)]
        return [
            IR.TempoSegment(
                start_beat=0, start_time=0, bpm=self.bpm0, bpm_end=self.bpm1, end_beat=self.ramp
            ),
            IR.TempoSegment(
                start_beat=self.ramp,
                start_time=self.seconds(self.ramp),
                bpm=self.bpm1,
                bpm_end=self.bpm1,
            ),
        ]


# ---------------------------------------------------------------- intermediate musical values
@dataclass(frozen=True)
class _Note:
    freq: float | None  # None = rest
    dur: A.Quantity
    label: str | None = None
    chord: tuple[float, ...] = ()
    line: int = 0


@dataclass
class _Ctx:
    tuning: IR.Tuning
    tempo: TempoMap
    lets: dict[str, A.Expr]
    diags: list[Diagnostic] = field(default_factory=list)
    n_events: int = 0
    speakers: str | None = None  # declared speaker layout name (spatial checks)

    def err(self, code: str, msg: str, span: A.Span = (0, 0), hint: str | None = None) -> None:
        self.diags.append(Diagnostic(code, "error", msg, span[0], span[1], hint))

    def warn(self, code: str, msg: str, span: A.Span = (0, 0), hint: str | None = None) -> None:
        self.diags.append(Diagnostic(code, "warning", msg, span[0], span[1], hint))


# ---------------------------------------------------------------- public API
def compile_source(source: str) -> tuple[IR.MusicIR, list[Diagnostic]]:
    """Parse + check + compile. Raises MusicaError if any error diagnostic is produced."""
    piece = parse(source)
    return compile_piece(piece, source)


def check_source(source: str) -> list[Diagnostic]:
    """Return all diagnostics (never raises for musical/semantic errors)."""
    try:
        _, diags = compile_source(source)
        return diags
    except MusicaError as e:
        return e.diagnostics


def compile_piece(piece: A.Piece, source: str = "") -> tuple[IR.MusicIR, list[Diagnostic]]:
    diags: list[Diagnostic] = []
    tuning = _tuning(piece.tuning, diags)
    tempo = _tempo(piece.tempo, diags)
    lets: dict[str, A.Expr] = {}
    for let in piece.lets:
        if let.name in lets:
            diags.append(Diagnostic("MS201", "error", f"'{let.name}' defined twice", *let.span))
        lets[let.name] = let.expr
    ctx = _Ctx(tuning, tempo, lets, diags)
    ctx.speakers = piece.speakers.name if piece.speakers is not None else None

    instruments: list[IR.DeviceDef] = []
    inst_ids: set[str] = set()
    for inst in piece.instruments:
        if inst.name in inst_ids:
            ctx.err("MS201", f"instrument '{inst.name}' defined twice", inst.span)
        inst_ids.add(inst.name)
        dev = _device(inst.name, inst.call, ctx, instrument=True)
        if dev:
            instruments.append(dev)

    buses: list[IR.Bus] = []
    for bus in piece.buses:
        fx = [
            d for i, c in enumerate(bus.chain) if (d := _device(f"{bus.name}.{i}", c, ctx, False))
        ]
        controls = _bus_controls(bus, fx, ctx)
        if len(bus.chain) > MAX_FX_PER_BUS or len(bus.controls) > MAX_CONTROLS_PER_BUS:
            ctx.err(
                "MS905",
                f"bus '{bus.name}': at most {MAX_FX_PER_BUS} effects and "
                f"{MAX_CONTROLS_PER_BUS} controls",
                bus.span,
            )
        buses.append(IR.Bus(id=bus.name, effects=fx, controls=controls))
    bus_ids = {b.id for b in buses}

    tracks: list[IR.Track] = []
    seen_parts: set[str] = set()
    for part in piece.parts:
        if part.name in seen_parts:
            ctx.err("MS201", f"part '{part.name}' defined twice", part.span)
        seen_parts.add(part.name)
        if part.instrument not in inst_ids:
            ctx.err(
                "MS202",
                f"part '{part.name}' uses unknown instrument '{part.instrument}'",
                part.span,
                f"declared instruments: {', '.join(sorted(inst_ids)) or '(none)'}",
            )
            continue
        if part.route is not None and part.route not in bus_ids:
            ctx.err("MS203", f"part '{part.name}' routes to unknown bus '{part.route}'", part.span)
            continue
        inst_dev = next((i for i in instruments if i.id == part.instrument), None)
        if inst_dev is None:  # instrument declaration itself was invalid (already reported)
            continue
        tracks.append(_track(part, inst_dev, ctx))

    if ctx.n_events > MAX_EVENTS:
        ctx.err("MS901", f"too many events ({ctx.n_events} > {MAX_EVENTS})")

    end = max(
        [e.start + e.dur for t in tracks for e in t.events]
        + [p[0] for t in tracks for c in t.controls for p in c.points]
        + [p[0] for b in buses for c in b.controls for p in c.points]
        + [0.0]
    )
    if piece.length is not None:
        duration = _to_seconds_abs(piece.length, ctx, piece.length.span)
        if end > duration + 1e-6:
            ctx.warn(
                "MS301",
                f"material ends at {end:.2f}s, after declared length {duration:.2f}s (truncated)",
                piece.length.span,
            )
    else:
        duration = end + DEFAULT_TAIL_S
    if duration > MAX_DURATION_S:
        ctx.err("MS902", f"piece too long ({duration:.0f}s > {MAX_DURATION_S:.0f}s)")
    if not any(t.events for t in tracks):
        ctx.err("MS302", "piece contains no sound events", piece.span, "add a part with 'at'")

    channels = piece.channels
    if not 1 <= channels <= 16:
        ctx.err("MS204", f"channels must be 1..16, got {channels}")
    speakers = _speakers(piece, ctx)
    if channels > 2:
        # the plugin runtime feeds effects 1 or 2 channels; fail at compile, not at render
        for bus_decl in piece.buses:
            for call in bus_decl.chain:
                if call.func.startswith("plugin."):
                    ctx.err(
                        "MS208",
                        f"plugin effect '{call.func}' supports 1- or 2-channel pieces only "
                        f"(this piece has {channels})",
                        call.span,
                        "use built-in fx.* effects on multichannel pieces",
                    )

    errors = [d for d in ctx.diags if d.severity == "error"]
    if errors:
        raise MusicaError(ctx.diags)

    meta: dict[str, IR.ParamValue] = {}
    seed = 0
    for k, v in piece.meta.items():
        pv = _plain(v)
        if k == "seed" and isinstance(pv, float):
            seed = int(pv)
        elif pv is not None:
            meta[k] = pv
    profile = meta.get("profile")
    ir = IR.MusicIR(
        title=piece.title,
        seed=seed,
        duration=max(duration, 0.01),
        channels=channels,
        speakers=speakers,
        meter=piece.meter,
        tempo=tempo.segments(),
        tuning=tuning,
        instruments=instruments,
        buses=buses,
        tracks=tracks,
        meta=meta,
        provenance=IR.Provenance(
            compiler=COMPILER_ID,
            source_sha256=hashlib.sha256(source.encode()).hexdigest(),
            profile=profile if isinstance(profile, str) else None,
        ),
    )
    return ir, ctx.diags


# ---------------------------------------------------------------- declarations
def _tuning(call: A.Call | None, diags: list[Diagnostic]) -> IR.Tuning:
    if call is None:
        return IR.Tuning(kind="edo", divisions=12, reference_hz=440.0)
    pos = [a.value for a in call.args if a.name is None]
    kw = {a.name: a.value for a in call.args if a.name is not None}
    ref = kw.get("a4")
    ref_hz = ref.value if isinstance(ref, A.Quantity) and ref.unit == "hz" else 440.0
    tonic = kw.get("tonic")
    tonic_hz: float | None = None
    if isinstance(tonic, A.Quantity) and tonic.unit == "hz":
        tonic_hz = tonic.value
    elif isinstance(tonic, A.NotePitch):
        tonic_hz = None  # resolved after tuning exists
    fn = call.func
    try:
        if fn == "edo":
            n = int(pos[0].value) if pos and isinstance(pos[0], A.Number) else 12
            if not 1 <= n <= 400:
                raise ValueError("edo divisions must be 1..400")
            t = IR.Tuning(kind="edo", divisions=n, reference_hz=ref_hz)
        elif fn in ("ratios", "cents"):
            if not pos or not isinstance(pos[0], A.ListValue):
                raise ValueError(f"{fn}() needs a list of steps as first argument")
            steps = [float(x.value) for x in pos[0].items if isinstance(x, A.Number)]
            if len(steps) != len(pos[0].items) or not steps:
                raise ValueError(f"{fn}() steps must be plain numbers")
            first = 1.0 if fn == "ratios" else 0.0
            if abs(steps[0] - first) > 1e-9:
                raise ValueError(f"{fn}() first step must be {first:g}")
            if steps != sorted(steps):
                raise ValueError("steps must ascend")
            t = IR.Tuning(kind=fn, steps=steps, reference_hz=ref_hz)  # type: ignore[arg-type]
        else:
            raise ValueError(f"unknown tuning '{fn}' (use edo, ratios or cents)")
    except (ValueError, IndexError) as e:
        diags.append(Diagnostic("MS210", "error", str(e), *call.span))
        return IR.Tuning(kind="edo", divisions=12, reference_hz=440.0)
    if isinstance(tonic, A.NotePitch):
        try:
            tonic_hz = T.frequency(tonic.name, tonic.cents, t)
        except (ValueError, OverflowError) as e:
            diags.append(Diagnostic("MS210", "error", str(e), *tonic.span))
    if tonic_hz is None:
        try:
            tonic_hz = T.frequency("C4", 0, t)
        except ValueError:
            tonic_hz = ref_hz * 2 ** (-9 / 12)
    return t.model_copy(update={"tonic_hz": tonic_hz})


def _tempo(decl: A.TempoDecl | None, diags: list[Diagnostic]) -> TempoMap:
    if decl is None:
        return TempoMap(60.0)
    for bpm in (decl.bpm, decl.to_bpm):
        if bpm is not None and not 1 <= bpm <= 1000:
            diags.append(
                Diagnostic("MS211", "error", f"tempo {bpm} out of range 1..1000", *decl.span)
            )
            return TempoMap(60.0)
    ramp = 0.0
    if decl.over is not None:
        if decl.over.unit != "b":
            diags.append(
                Diagnostic("MS211", "error", "tempo ramp length must be in beats (b)", *decl.span)
            )
        if decl.over.value <= 0:
            diags.append(
                Diagnostic("MS211", "error", "tempo ramp length must be positive", *decl.span)
            )
            return TempoMap(decl.bpm)
        ramp = decl.over.value
    return TempoMap(decl.bpm, decl.to_bpm, ramp)


def _plain(v: A.Value) -> IR.ParamValue | None:
    if isinstance(v, A.Number | A.Quantity):
        return float(v.value)
    if isinstance(v, A.String):
        return v.value
    if isinstance(v, A.NameRef):
        return v.name
    if isinstance(v, A.ListValue):
        out = [float(x.value) for x in v.items if isinstance(x, A.Number | A.Quantity)]
        return out
    return None


def _device(dev_id: str, call: A.Call, ctx: _Ctx, instrument: bool) -> IR.DeviceDef | None:
    kind = call.func
    if kind.startswith("plugin."):
        # Typed later against the local Asset Registry (runtime.plugin). Keep raw params.
        raw = {
            a.name or f"_{i}": pv
            for i, a in enumerate(call.args)
            if (pv := _plain(a.value)) is not None
        }
        return IR.DeviceDef(id=dev_id, kind=kind, params=raw)
    known = INSTRUMENT_KINDS if instrument else EFFECT_KINDS
    if kind not in known:
        what = "instrument" if instrument else "effect"
        ctx.err(
            "MS220",
            f"unknown {what} '{kind}'",
            call.span,
            f"available: {', '.join(sorted(known))}",
        )
        return None
    schema = DEVICES[kind]
    params: dict[str, IR.ParamValue] = {}
    for a in call.args:
        if a.name is None:
            ctx.err("MS221", f"{kind}: arguments must be named (name: value)", a.span)
            continue
        p = schema.get(a.name)
        if p is None:
            ctx.err(
                "MS222",
                f"{kind} has no parameter '{a.name}'",
                a.span,
                f"parameters: {', '.join(sorted(schema))}",
            )
            continue
        val = _param_value(kind, a.name, p, a.value, ctx, a.span)
        if val is not None:
            params[a.name] = val
    for name, p in schema.items():
        if name not in params and p.default is not None:
            params[name] = p.default
    if kind == "sampler" and "asset" not in params:
        ctx.err("MS223", 'sampler needs asset: "<asset id>"', call.span)
    return IR.DeviceDef(id=dev_id, kind=kind, params=params)


def _param_value(
    kind: str, name: str, p: Param, v: A.Value, ctx: _Ctx, span: A.Span
) -> IR.ParamValue | None:
    label = f"{kind}.{name}"
    if p.type == "str":
        if not isinstance(v, A.String | A.NameRef):
            ctx.err("MS224", f"{label} expects a string", span)
            return None
        s = v.value if isinstance(v, A.String) else v.name
        if p.choices and s not in p.choices:
            ctx.err("MS225", f"{label} must be one of {', '.join(p.choices)}", span)
            return None
        return s
    if p.type == "list":
        if not isinstance(v, A.ListValue) or not all(isinstance(x, A.Number) for x in v.items):
            ctx.err("MS224", f"{label} expects a list of numbers", span)
            return None
        return [float(x.value) for x in v.items if isinstance(x, A.Number)]
    num: float | None = None
    if p.type == "time":
        if isinstance(v, A.Quantity) and v.unit in ("s", "ms", "b"):
            num = _dur_seconds_at(v, 0.0, ctx)
        elif isinstance(v, A.Number):
            num = v.value
        else:
            ctx.err("MS224", f"{label} expects a time (s, ms or b)", span)
    elif p.type == "hz":
        if isinstance(v, A.Quantity) and v.unit == "hz":
            num = v.value
        elif isinstance(v, A.NotePitch):
            num = T.frequency(v.name, v.cents, ctx.tuning)
        elif isinstance(v, A.Number):
            num = v.value
        else:
            ctx.err("MS224", f"{label} expects a frequency (hz) or note", span)
    elif p.type == "db":
        if isinstance(v, A.Quantity) and v.unit == "db" or isinstance(v, A.Number):
            num = v.value
        else:
            ctx.err("MS224", f"{label} expects decibels (dB)", span)
    else:  # num
        if isinstance(v, A.Number):
            num = v.value
        elif isinstance(v, A.Quantity) and v.unit == "%":
            num = v.value / 100.0
        else:
            ctx.err("MS224", f"{label} expects a number", span)
    if num is None:
        return None
    if (p.min is not None and num < p.min) or (p.max is not None and num > p.max):
        ctx.err("MS226", f"{label} = {num:g} outside {p.min:g}..{p.max:g}", span)
        return None
    return num


# ---------------------------------------------------------------- time helpers
def _to_seconds_abs(q: A.Quantity, ctx: _Ctx, span: A.Span) -> float:
    if q.unit == "s":
        return q.value
    if q.unit == "ms":
        return q.value / 1000.0
    if q.unit == "b":
        return ctx.tempo.seconds(q.value)
    ctx.err("MS230", f"expected a time position (s, ms or b), got unit '{q.unit}'", span)
    return 0.0


def _dur_seconds_at(q: A.Quantity, start_s: float, ctx: _Ctx) -> float:
    if q.unit == "s":
        return q.value
    if q.unit == "ms":
        return q.value / 1000.0
    if q.unit == "b":
        b0 = ctx.tempo.beats(start_s)
        return ctx.tempo.seconds(b0 + q.value) - start_s
    ctx.err("MS231", f"expected a duration (s, ms or b), got unit '{q.unit}'", q.span)
    return 0.0


# ---------------------------------------------------------------- pitch helpers
def _freq(p: A.Pitch | A.Quantity, ctx: _Ctx) -> tuple[float | None, str | None]:
    try:
        if isinstance(p, A.NotePitch):
            label = p.name + (f"{p.cents:+g}c" if p.cents else "")
            return T.frequency(p.name, p.cents, ctx.tuning), label
        if isinstance(p, A.HzPitch):
            if not 1.0 <= p.hz < 24000:
                ctx.err("MS240", f"frequency {p.hz}hz out of range", p.span)
                return None, None
            return p.hz, None
        if isinstance(p, A.DegreePitch):
            f = T.degree_frequency(p.degree, ctx.tuning, ctx.tuning.tonic_hz)
            return f * 2 ** (p.cents / 1200), f"^{p.degree}"
        ctx.err("MS241", f"pitch must be a note, ^degree or Hz, got unit '{p.unit}'", p.span)
    except ValueError as e:
        ctx.err("MS242", str(e), p.span)
    except OverflowError:  # e.g. ^100000 in edo(1)
        ctx.err("MS240", "pitch is far outside the audible range", p.span)
    return None, None


# ---------------------------------------------------------------- expressions -> note lists
def _expand(expr: A.Expr | A.Value, ctx: _Ctx, depth: int = 0) -> list[_Note]:
    if depth > MAX_LET_DEPTH:
        ctx.err("MS903", "expression nesting too deep (recursive let?)")
        return []
    if isinstance(expr, A.NameRef):
        if expr.name not in ctx.lets:
            ctx.err("MS250", f"undefined name '{expr.name}'", expr.span)
            return []
        return _expand(ctx.lets[expr.name], ctx, depth + 1)
    if isinstance(expr, A.Seq):
        out: list[_Note] = []
        for it in expr.items:
            if isinstance(it, A.NoteItem):
                f, lab = _freq(it.pitch, ctx)
                if f is not None:
                    out.append(_Note(f, it.dur, lab, line=it.span[0]))
            elif isinstance(it, A.RestItem):
                out.append(_Note(None, it.dur, line=it.span[0]))
            elif isinstance(it, A.ChordItem):
                out.append(_chord(it, ctx))
            else:
                out.extend(_expand(it, ctx, depth + 1))
            if len(out) > MAX_EVENTS:
                ctx.err("MS901", f"sequence expands to more than {MAX_EVENTS} events", expr.span)
                return []
        return out
    if isinstance(expr, A.ChordItem):
        return [_chord(expr, ctx)]
    if isinstance(expr, A.Call):
        return _call(expr, ctx, depth)
    ctx.err(
        "MS251", f"expected a sequence, got {type(expr).__name__}", getattr(expr, "span", (0, 0))
    )
    return []


def _chord(c: A.ChordItem, ctx: _Ctx) -> _Note:
    fs = [f for p in c.pitches if (f := _freq(p, ctx)[0]) is not None]
    return _Note(fs[0] if fs else None, c.dur, None, tuple(fs[1:]), c.span[0])


def _call(c: A.Call, ctx: _Ctx, depth: int) -> list[_Note]:
    pos = [a.value for a in c.args if a.name is None]
    kw = {a.name: a.value for a in c.args if a.name}
    fn = c.func

    def need(i: int, what: str) -> A.Value | None:
        if len(pos) <= i:
            ctx.err("MS260", f"{fn}() missing argument {i + 1} ({what})", c.span)
            return None
        return pos[i]

    if fn in ("transpose", "invert", "augment", "retrograde", "loop"):
        src = need(0, "sequence")
        if src is None:
            return []
        notes = _expand(src, ctx, depth + 1)
        if fn == "retrograde":
            return list(reversed(notes))
        if fn == "transpose":
            iv = need(1, "interval") or kw.get("by")
            if not isinstance(iv, A.Quantity) or iv.unit not in ("st", "c"):
                ctx.err("MS261", "transpose interval must be in st (semitone=100c) or c", c.span)
                return notes
            try:
                ratio = 2 ** ((iv.value * (100 if iv.unit == "st" else 1)) / 1200)
            except OverflowError:
                ctx.err("MS261", f"transpose interval {iv.value:g}{iv.unit} is too large", c.span)
                return []
            return [_scale(n, ratio) for n in notes]
        if fn == "invert":
            ax = need(1, "axis pitch")
            if ax is None:
                return notes
            axis, _ = _freq(ax, ctx)  # type: ignore[arg-type]
            if axis is None:
                return notes
            return [
                _Note(
                    axis * axis / n.freq if n.freq else None,
                    n.dur,
                    None,
                    tuple(axis * axis / f for f in n.chord),
                    n.line,
                )
                for n in notes
            ]
        if fn == "augment":
            fac = need(1, "factor")
            if not isinstance(fac, A.Number) or fac.value <= 0:
                ctx.err("MS262", "augment factor must be a positive number", c.span)
                return notes
            return [
                _Note(
                    n.freq,
                    A.Quantity(n.dur.value * fac.value, n.dur.unit),
                    n.label,
                    n.chord,
                    n.line,
                )
                for n in notes
            ]
        if fn == "loop":
            k = need(1, "times")
            if not isinstance(k, A.Number) or not 1 <= k.value <= MAX_REPEAT:
                ctx.err("MS263", f"loop times must be 1..{MAX_REPEAT}", c.span)
                return notes
            if len(notes) * int(k.value) > MAX_EVENTS:
                ctx.err("MS901", f"loop would create more than {MAX_EVENTS} events", c.span)
                return []
            return notes * int(k.value)
    if fn == "concat":
        out: list[_Note] = []
        for p in pos:
            out.extend(_expand(p, ctx, depth + 1))
            if len(out) > MAX_EVENTS:
                ctx.err("MS901", f"concat would create more than {MAX_EVENTS} events", c.span)
                return []
        return out
    if fn == "audio":
        ctx.err(
            "MS290",
            "audio(...) is an event, not part of a sequence",
            c.span,
            "write it directly after 'at <time>:' or 'repeat ...:'",
        )
        return []
    ctx.err(
        "MS264",
        f"unknown function '{fn}'",
        c.span,
        "functions: transpose, retrograde, invert, augment, concat, loop",
    )
    return []


def _in_ir_range(f: float, ctx: _Ctx, span: A.Span) -> bool:
    """Sounding frequencies must fit the IR (0 < f < 24000 Hz). Transforms (transpose,
    invert) and high degrees can leave that range even when every written pitch is valid;
    report it as a diagnostic instead of failing IR validation."""
    if math.isfinite(f) and 0 < f < 24000:
        return True
    ctx.err(
        "MS240",
        f"resulting frequency {f:g} Hz is outside 0..24000 Hz",
        span,
        "a transpose/invert or scale degree moved this pitch out of range",
    )
    return False


def _scale(n: _Note, ratio: float) -> _Note:
    return _Note(
        n.freq * ratio if n.freq else None, n.dur, None, tuple(f * ratio for f in n.chord), n.line
    )


# ---------------------------------------------------------------- audio events (IR 0.4.0)
AUDIO_ARGS = {
    "asset": "registry asset id (default: the part's sampler asset)",
    "dur": "sounding duration in the piece (s, ms or b)",
    "offset": "start of the region in the asset (s, ms)",
    "length": "length of the region in the asset (s, ms)",
    "onset": "play the n-th onset slice of the region (0-based)",
    "slice": "play the n-th slice of the region (with of: or cuts:)",
    "of": "number of equal slices",
    "cuts": "slice boundaries in seconds from the region start",
    "reverse": "true / false",
    "loop": "true / false: repeat the material until dur",
    "xfade": "loop crossfade (s, ms)",
    "stretch": "time-stretch factor (duration x, pitch kept)",
    "pitch": "pitch shift: cents (c), semitones (st) or a frequency ratio",
    "rate": "varispeed ratio (pitch and speed together)",
    "gain": "gain in dB",
    "fade_in": "fade-in (s, ms)",
    "fade_out": "fade-out (s, ms)",
    "fade": "fade shape: equal_power or linear",
}
_ASSET_ID_RE = re.compile(IR.ASSET_ID_PATTERN)


def _audio_call(expr: A.Expr, ctx: _Ctx) -> A.Call | None:
    """`audio(...)` behind the event expression, following `let` names."""
    for _ in range(MAX_LET_DEPTH):
        if isinstance(expr, A.Call):
            return expr if expr.func == "audio" else None
        if isinstance(expr, A.NameRef) and expr.name in ctx.lets:
            expr = ctx.lets[expr.name]
            continue
        return None
    return None


class _AudioArgs:
    """Typed access to the keyword arguments of one `audio(...)` call (errors: MS290)."""

    def __init__(self, call: A.Call, ctx: _Ctx) -> None:
        self.ctx = ctx
        self.call = call
        self.pos = [a for a in call.args if a.name is None]
        self.kw: dict[str, A.Arg] = {}
        for a in call.args:
            if a.name is None:
                continue
            if a.name not in AUDIO_ARGS:
                ctx.err(
                    "MS290",
                    f"audio() has no argument '{a.name}'",
                    a.span,
                    "arguments: " + ", ".join(AUDIO_ARGS),
                )
            elif a.name in self.kw:
                ctx.err("MS290", f"audio() argument '{a.name}' given twice", a.span)
            self.kw[a.name] = a
        if len(self.pos) > 1 or (self.pos and "asset" in self.kw):
            ctx.err("MS290", "audio() takes at most one positional argument (the asset id)")

    def __contains__(self, name: str) -> bool:
        return name in self.kw

    def value(self, name: str) -> A.Value:
        return self.kw[name].value

    def bad(self, name: str, what: str) -> None:
        self.ctx.err("MS290", f"audio() {name} expects {what}", self.kw[name].span)

    def src_time(self, name: str, default: float, hi: float = MAX_DURATION_S) -> float:
        """A time in the asset (s or ms, or a plain number of seconds)."""
        if name not in self.kw:
            return default
        v = self.kw[name].value
        if isinstance(v, A.Quantity) and v.unit in ("s", "ms"):
            t = v.value / 1000.0 if v.unit == "ms" else v.value
        elif isinstance(v, A.Number):
            t = v.value
        else:
            self.bad(name, "a time in s or ms (asset time, not beats)")
            return default
        if not 0 <= t <= hi:
            self.ctx.err("MS290", f"audio() {name} = {t:g}s outside 0..{hi:g}s", self.kw[name].span)
            return default
        return t

    def number(self, name: str, default: float, lo: float, hi: float) -> float:
        if name not in self.kw:
            return default
        v = self.kw[name].value
        if not isinstance(v, A.Number):
            self.bad(name, "a number")
            return default
        if not lo <= v.value <= hi:
            self.ctx.err(
                "MS290", f"audio() {name} = {v.value:g} outside {lo:g}..{hi:g}", self.kw[name].span
            )
            return default
        return v.value

    def index(self, name: str) -> int | None:
        if name not in self.kw:
            return None
        v = self.kw[name].value
        if not isinstance(v, A.Number) or v.value != int(v.value) or v.value < 0:
            self.bad(name, "a whole number >= 0")
            return None
        if v.value >= IR.MAX_SLICES:
            self.bad(name, f"a number below {IR.MAX_SLICES}")
            return None
        return int(v.value)

    def flag(self, name: str) -> bool:
        if name not in self.kw:
            return False
        v = self.kw[name].value
        if isinstance(v, A.NameRef) and v.name in ("true", "false"):
            return v.name == "true"
        self.bad(name, "true or false")
        return False

    def word(self, name: str, choices: tuple[str, ...], default: str) -> str:
        if name not in self.kw:
            return default
        v = self.kw[name].value
        w = v.name if isinstance(v, A.NameRef) else v.value if isinstance(v, A.String) else ""
        if w in choices:
            return w
        self.bad(name, " or ".join(choices))
        return default


def _audio_asset(args: _AudioArgs, inst: IR.DeviceDef, ctx: _Ctx) -> str | None:
    """Explicit asset id, else the asset of the part's sampler. Registry ids only."""
    span = args.call.span
    av = args.value("asset") if "asset" in args else (args.pos[0].value if args.pos else None)
    asset: str | None = None
    if av is not None:
        if isinstance(av, A.String):
            asset = av.value
        else:
            ctx.err("MS291", 'audio() asset must be a string id, e.g. "audio_0123..."', span)
            return None
    elif inst.kind == "sampler" and isinstance(inst.params.get("asset"), str):
        asset = str(inst.params["asset"])
    else:
        ctx.err("MS291", "audio() needs an asset id (or a part on a sampler instrument)", span)
        return None
    if not _ASSET_ID_RE.match(asset):
        ctx.err(
            "MS291",
            f"'{asset}' is not a registry asset id (paths are not allowed)",
            span,
            "use an id from `musica assets list --kind audio`",
        )
        return None
    return asset


def _audio_pitch(args: _AudioArgs) -> float:
    """Pitch shift in cents: `350c`, `-2st`, or a frequency ratio such as 1.5 or 1.75."""
    if "pitch" not in args:
        return 0.0
    pv = args.value("pitch")
    if isinstance(pv, A.Quantity) and pv.unit in ("c", "st"):
        cents = pv.value * (100.0 if pv.unit == "st" else 1.0)
    elif isinstance(pv, A.Number) and pv.value > 0:
        cents = 1200.0 * math.log2(pv.value)
        if pv.value >= 2 and pv.value == int(pv.value):
            args.ctx.warn(
                "MS297",
                f"pitch: {pv.value:g} is a frequency ratio ({cents:+.1f}c), not semitones",
                args.kw["pitch"].span,
                f"write {pv.value:g}st or {pv.value * 100:g}c for a shift in semitones",
            )
    else:
        args.bad("pitch", "cents (c), semitones (st) or a positive frequency ratio")
        return 0.0
    if not -4800 <= cents <= 4800:
        args.bad("pitch", f"a shift within -4800..4800c (got {cents:.1f}c)")
        return 0.0
    return cents


def _audio_slice(args: _AudioArgs, length: float | None, ctx: _Ctx) -> IR.AudioSlice | None:
    span = args.call.span
    if "onset" in args and "slice" in args:
        ctx.err("MS292", "use either onset: or slice:, not both", span)
        return None
    if "onset" in args:
        if "of" in args or "cuts" in args:
            ctx.err("MS292", "onset: takes no of: or cuts:", span)
            return None
        i = args.index("onset")
        return None if i is None else IR.AudioSlice(by="onsets", index=i)
    if "slice" not in args:
        if "of" in args or "cuts" in args:
            ctx.err("MS292", "of: / cuts: need slice: <n>", span)
        return None
    i = args.index("slice")
    if ("of" in args) == ("cuts" in args):
        ctx.err("MS292", "slice: needs exactly one of of: <count> or cuts: [<s>, ...]", span)
        return None
    if i is None:
        return None
    if "of" in args:
        cnt = args.index("of")
        if cnt is None or cnt == 0:
            return None
        if i >= cnt:
            ctx.err("MS292", f"slice {i} does not exist in {cnt} slices", span)
            return None
        return IR.AudioSlice(by="count", index=i, count=cnt)
    cv = args.value("cuts")
    items = cv.items if isinstance(cv, A.ListValue) else ()
    cuts: list[float] = []
    for it in items:
        if isinstance(it, A.Number):
            cuts.append(it.value)
        elif isinstance(it, A.Quantity) and it.unit in ("s", "ms"):
            cuts.append(it.value / 1000.0 if it.unit == "ms" else it.value)
    cspan = args.kw["cuts"].span
    if not items or len(cuts) != len(items) or len(cuts) >= IR.MAX_SLICES:
        ctx.err("MS292", "cuts: expects a list of times in s or ms", cspan)
    elif any(c <= 0 for c in cuts) or cuts != sorted(set(cuts)):
        ctx.err("MS292", "cuts: must be positive and strictly ascending", cspan)
    elif length is not None and cuts[-1] >= length:
        ctx.err("MS292", "cuts: must lie inside length:", cspan)
    elif i > len(cuts):
        ctx.err("MS292", f"slice {i} does not exist ({len(cuts) + 1} slices)", span)
    else:
        return IR.AudioSlice(by="times", index=i, times=cuts)
    return None


def _audio_clamp_warnings(
    args: _AudioArgs,
    dur: float,
    length: float | None,
    sl: IR.AudioSlice | None,
    loop: bool,
    ctx: _Ctx,
) -> None:
    """MS296 (warning): fades or the loop crossfade that the runtime will shorten. Each fade
    is clamped to half the sounding length (at most `dur`), the loop crossfade to half the
    looped material (known here only for a region `length` without onset slicing)."""
    span = args.call.span
    fi, fo = args.src_time("fade_in", 0.002), args.src_time("fade_out", 0.002)
    if fi > dur / 2 or fo > dur / 2:
        ctx.warn(
            "MS296",
            f"fade_in ({fi:g}s) / fade_out ({fo:g}s) longer than half of dur ({dur:g}s): "
            "each is shortened to half the sounding length",
            span,
        )
    if not loop or "xfade" not in args or length is None:
        return
    material = length
    if sl is not None and sl.by == "count" and sl.count:
        material = length / sl.count
    elif sl is not None and sl.by == "times":
        bounds = [0.0, *sl.times, length]
        material = bounds[sl.index + 1] - bounds[sl.index]
    elif sl is not None:
        return  # onset slices: length known only when rendering
    xf = args.src_time("xfade", 0.01, 10.0)
    if xf > material / 2:
        ctx.warn(
            "MS296",
            f"xfade ({xf:g}s) longer than half the looped material ({material:g}s): "
            "it is shortened to half of it",
            span,
        )


def _audio_event(
    call: A.Call, start: float, vel: float, inst: IR.DeviceDef, ctx: _Ctx
) -> IR.AudioEvent | None:
    """Compile `audio(...)`. Asset-time arguments (offset, length, cuts, fades, xfade) are
    seconds of the asset; `dur` is piece time and may be in beats (measured at the event)."""
    span = call.span
    n_err = len(ctx.diags)
    if inst.kind.startswith("plugin."):
        ctx.err(
            "MS294",
            "audio events cannot be played by a plugin instrument part",
            span,
            "put them on a part whose instrument is e.g. a sampler",
        )
        return None
    args = _AudioArgs(call, ctx)
    asset = _audio_asset(args, inst, ctx)
    offset = args.src_time("offset", 0.0)
    length: float | None = args.src_time("length", 0.0) if "length" in args else None
    if length is not None and length <= 0:
        args.bad("length", "a positive time")
        length = None
    stretch = args.number("stretch", 1.0, 1 / 16, 16)
    rate = args.number("rate", 1.0, 1 / 16, 16)
    cents = _audio_pitch(args)
    if not 1 / 16 <= rate * 2 ** (cents / 1200) <= 16:
        ctx.err("MS290", "audio() rate x pitch ratio must stay within 1/16..16", span)
    gain = 0.0
    if "gain" in args:
        g = args.value("gain")
        if isinstance(g, A.Quantity) and g.unit == "db" or isinstance(g, A.Number):
            gain = g.value
            if not -120 <= gain <= 24:
                args.bad("gain", "a gain within -120..24 dB")
        else:
            args.bad("gain", "decibels (dB)")
    shape = args.word("fade", ("equal_power", "linear"), "equal_power")
    sl = _audio_slice(args, length, ctx)
    loop = args.flag("loop")

    dur: float | None = None
    if "dur" in args:
        dv = args.value("dur")
        if isinstance(dv, A.Quantity) and dv.unit in ("s", "ms", "b"):
            dur = _dur_seconds_at(dv, start, ctx)
        elif isinstance(dv, A.Number):
            dur = dv.value
        else:
            args.bad("dur", "a duration (s, ms or b)")
        if dur is not None and dur <= 0:
            args.bad("dur", "a positive duration")
            dur = None
    elif length is not None and sl is None and not loop:
        dur = length * stretch / rate  # the whole region, time-stretched
    elif not any(d.severity == "error" for d in ctx.diags[n_err:]):
        ctx.err(
            "MS293",
            "audio() needs dur: here (the material length is only known when rendering)",
            span,
            "add dur: <time>, or give length: without slicing or looping",
        )
    if dur is None or asset is None or any(d.severity == "error" for d in ctx.diags[n_err:]):
        return None
    _audio_clamp_warnings(args, dur, length, sl, loop, ctx)
    try:
        return IR.AudioEvent(
            start=start,
            dur=dur,
            asset=asset,
            offset=offset,
            length=length,
            slice=sl,
            reverse=args.flag("reverse"),
            loop=loop,
            loop_xfade=args.src_time("xfade", 0.01, 10.0),
            rate=rate,
            stretch=stretch,
            pitch=cents,
            gain_db=gain,
            fade_in=args.src_time("fade_in", 0.002),
            fade_out=args.src_time("fade_out", 0.002),
            fade_shape="linear" if shape == "linear" else "equal_power",
            velocity=vel,
        )
    except ValueError as e:  # pydantic checks not covered above
        ctx.err("MS290", f"audio(): {e}", span)
        return None


# ---------------------------------------------------------------- parts
def _track(part: A.PartDecl, inst: IR.DeviceDef, ctx: _Ctx) -> IR.Track:
    events: list[IR.NoteEvent | IR.SynthEvent | IR.AudioEvent] = []
    controls: list[IR.ControlCurve] = []
    inst_kind = inst.kind
    pitched = inst_kind not in ("synth.noise",)

    def place(start_q: A.Quantity, ev: A.Event, span: A.Span) -> None:
        start = _to_seconds_abs(start_q, ctx, span)
        vel = 0.8 if ev.velocity is None else ev.velocity
        if not 0 <= vel <= 1:
            ctx.err("MS270", f"velocity {vel} must be within 0..1", span)
            vel = min(max(vel, 0.0), 1.0)
        audio_call = _audio_call(ev.expr, ctx)
        if audio_call is not None:
            aev = _audio_event(audio_call, start, vel, inst, ctx)
            if aev is not None:
                if start + aev.dur > MAX_DURATION_S:
                    ctx.err("MS904", f"event ends after the {MAX_DURATION_S:.0f}s limit", span)
                    return
                ref = IR.SourceRef(line=span[0], beat=round(ctx.tempo.beats(start), 6))
                events.append(aev.model_copy(update={"source": ref}))
                ctx.n_events += 1
            return
        if isinstance(ev.expr, A.Tone):
            dur = _dur_seconds_at(ev.expr.dur, start, ctx)
            f = _freq(ev.expr.pitch, ctx)[0] if ev.expr.pitch is not None else None
            if f is not None and not _in_ir_range(f, ctx, span):
                return
            if start + dur > MAX_DURATION_S:
                ctx.err("MS904", f"event ends after the {MAX_DURATION_S:.0f}s limit", span)
                return
            if dur > 0:
                events.append(
                    IR.SynthEvent(
                        start=start,
                        dur=dur,
                        freq=f,
                        velocity=vel,
                        source=IR.SourceRef(line=span[0]),
                    )
                )
                ctx.n_events += 1
            return
        t = start
        for n in _expand(ev.expr, ctx):
            dur = _dur_seconds_at(n.dur, t, ctx)
            if dur <= 0:
                ctx.err("MS271", "durations must be positive", (n.line, 0))
                continue
            if t + dur > MAX_DURATION_S:
                ctx.err("MS904", f"event ends after the {MAX_DURATION_S:.0f}s limit", span)
                return
            if n.freq is not None:
                beat = ctx.tempo.beats(t)
                for f in (n.freq, *n.chord):
                    if not _in_ir_range(f, ctx, span):
                        continue
                    if pitched:
                        events.append(
                            IR.NoteEvent(
                                start=t,
                                dur=dur,
                                freq=f,
                                label=n.label if f == n.freq else None,
                                velocity=vel,
                                source=IR.SourceRef(line=n.line, beat=round(beat, 6)),
                            )
                        )
                    else:
                        events.append(
                            IR.SynthEvent(
                                start=t,
                                dur=dur,
                                freq=f,
                                velocity=vel,
                                source=IR.SourceRef(line=n.line, beat=round(beat, 6)),
                            )
                        )
                    ctx.n_events += 1
                    if ctx.n_events > MAX_EVENTS:
                        return
            t += dur

    for item in part.items:
        if isinstance(item, A.AtStmt):
            place(item.time, item.event, item.span)
        elif isinstance(item, A.RepeatStmt):
            if not 1 <= item.count <= MAX_REPEAT:
                ctx.err("MS263", f"repeat count must be 1..{MAX_REPEAT}", item.span)
                continue
            q = item.start
            cursor = _to_seconds_abs(q, ctx, item.span)
            for i in range(item.count):
                if item.every.unit != q.unit:
                    # advance in seconds, measuring each step at its own position (tempo ramps)
                    if i > 0:
                        cursor += _dur_seconds_at(item.every, cursor, ctx)
                    place(A.Quantity(cursor, "s"), item.event, item.span)
                else:
                    place(A.Quantity(q.value + i * item.every.value, q.unit), item.event, item.span)
                if ctx.n_events > MAX_EVENTS or cursor > MAX_DURATION_S:
                    break
        elif isinstance(item, A.ControlStmt):
            c = _control(item, inst_kind, part.instrument, ctx)
            if c and any(IR.control_key(o) == IR.control_key(c) for o in controls):
                ctx.err("MS288", f"'{c.target}' is controlled twice", item.span)
            elif c:
                controls.append(c)
    events.sort(key=lambda e: (e.start, getattr(e, "freq", 0) or 0))
    return IR.Track(
        id=part.name, instrument=part.instrument, bus=part.route, events=events, controls=controls
    )


def _speakers(piece: A.Piece, ctx: _Ctx) -> IR.SpeakerLayout | None:
    """Resolve `speakers <layout>` (spatial controls are checked in `_control`)."""
    decl = piece.speakers
    if decl is None:
        return None
    if decl.name not in IR.SPEAKER_PRESETS:
        ctx.err(
            "MS205",
            f"unknown speaker layout '{decl.name}'",
            decl.span,
            "layouts: " + ", ".join(IR.SPEAKER_PRESETS),
        )
        return None
    layout = IR.speaker_layout(decl.name)
    if len(layout.speakers) != piece.channels:
        ctx.err(
            "MS205",
            f"speakers {decl.name} needs channels {len(layout.speakers)}, got {piece.channels}",
            decl.span,
            f"add 'channels {len(layout.speakers)}'",
        )
    return layout


def _control(
    stmt: A.ControlStmt, inst_kind: str, inst_name: str, ctx: _Ctx
) -> IR.ControlCurve | None:
    if "." in stmt.target:
        # <instrument>.<param>: always the instrument parameter, never a track control
        owner, _, param = stmt.target.rpartition(".")
        if owner != inst_name:
            ctx.err(
                "MS280",
                f"'{owner}' is not this part's instrument",
                stmt.span,
                f"use '{inst_name}.<param>' or a bare control name",
            )
            return None
        spec = DEVICES.get(inst_kind, {}).get(param)
        if spec is None and inst_kind.startswith("plugin."):
            spec = Param("num", None)
        if spec is None or spec.type not in ("db", "num", "hz", "time"):
            ctx.err("MS280", f"{inst_kind} has no numeric parameter '{param}'", stmt.span)
            return None
        c = _curve(stmt, param, spec, ctx)
        return c.model_copy(update={"device": inst_name}) if c else None
    if stmt.target in IR.LAYOUT_TARGETS and ctx.speakers is None:
        ctx.err(
            "MS206",
            f"'{stmt.target}' needs a speaker layout",
            stmt.span,
            "declare e.g. 'speakers ring8' with 'channels 8'"
            + (
                f", or write '{inst_name}.{stmt.target}' for the plugin parameter"
                if inst_kind.startswith("plugin.")
                else ""
            ),
        )
        return None
    if stmt.target == "pan" and ctx.speakers is not None:
        ctx.err("MS206", "'pan' is not used with speakers; use azimuth", stmt.span)
        return None
    if stmt.target == "elevation":
        ctx.warn(
            "MS207",
            f"layout '{ctx.speakers}' is horizontal: elevation is kept in the IR but does not "
            "change the standalone render",
            stmt.span,
        )
    spec = TRACK_CONTROLS.get(stmt.target) or DEVICES.get(inst_kind, {}).get(stmt.target)
    if spec is None and inst_kind.startswith("plugin."):
        # plugin parameter: name and range are checked by runtime.plugin against what the
        # real plugin reports (never invented here)
        spec = Param("num", None)
    if spec is None or spec.type not in ("db", "num", "hz", "time"):
        ctx.err(
            "MS280",
            f"'{stmt.target}' is not a controllable parameter of this part",
            stmt.span,
            "track controls: gain, pan, azimuth, elevation, distance; or a numeric parameter "
            "of the instrument",
        )
        return None
    if stmt.target not in TRACK_CONTROLS and not spec.continuous:
        ctx.warn(
            "MS285",
            f"{inst_kind}.{stmt.target} is sampled at each note onset, not continuously",
            stmt.span,
            "continuous: " + ", ".join(_continuous(inst_kind)) if _continuous(inst_kind) else None,
        )
    return _curve(stmt, stmt.target, spec, ctx)


def _continuous(kind: str) -> list[str]:
    return sorted(k for k, p in DEVICES.get(kind, {}).items() if p.continuous)


def _bus_controls(bus: A.BusDecl, effects: list[IR.DeviceDef], ctx: _Ctx) -> list[IR.ControlCurve]:
    """Compile `<effect>.<param>: ...` statements of a bus body into effect-param curves."""
    # selectors: "<short>" if that kind occurs once, and "<short>_<n>" (1-based) always
    selectors: dict[str, IR.DeviceDef] = {}
    counts: dict[str, int] = {}
    for dev in effects:
        if not dev.kind.startswith("fx."):
            continue  # plugin.* params are typed by the registry, not controllable here
        short = dev.kind[3:]
        counts[short] = counts.get(short, 0) + 1
        selectors[f"{short}_{counts[short]}"] = dev
    for short, k in counts.items():
        if k == 1:
            selectors[short] = selectors[f"{short}_1"]
    out: list[IR.ControlCurve] = []
    seen: set[tuple[str, str]] = set()
    for stmt in bus.controls:
        sel, _, param = stmt.target.rpartition(".")
        target_dev = selectors.get(sel)
        if target_dev is None:
            amb = counts.get(sel, 0) > 1
            ctx.err(
                "MS286",
                f"bus '{bus.name}': "
                + (f"'{sel}' is ambiguous" if amb else f"no effect '{sel}' in this bus"),
                stmt.span,
                f"effects here: {', '.join(sorted(selectors)) or '(none)'}",
            )
            continue
        dev = target_dev
        spec = DEVICES[dev.kind].get(param)
        if spec is None:
            ctx.err(
                "MS280",
                f"{dev.kind} has no parameter '{param}'",
                stmt.span,
                f"parameters: {', '.join(sorted(DEVICES[dev.kind]))}",
            )
            continue
        if not spec.continuous:
            ctx.err(
                "MS287",
                f"{dev.kind}.{param} cannot be controlled continuously",
                stmt.span,
                f"continuous: {', '.join(_continuous(dev.kind)) or '(none)'}",
            )
            continue
        if (dev.id, param) in seen:
            ctx.err("MS288", f"'{stmt.target}' is controlled twice", stmt.span)
            continue
        seen.add((dev.id, param))
        c = _curve(stmt, param, spec, ctx)
        if c is not None:
            out.append(c.model_copy(update={"device": dev.id}))
    return out


def _scalar(v: A.Value, spec: Param, ctx: _Ctx) -> float | None:
    """Convert a curve/control value to the parameter's unit, or None if the unit is wrong."""
    if isinstance(v, A.Number):
        return v.value
    if not isinstance(v, A.Quantity):
        return None
    if spec.type == "db" and v.unit == "db" or spec.type == "hz" and v.unit == "hz":
        return v.value
    if spec.type == "time" and v.unit in ("s", "ms", "b"):
        # like device arguments: a beat duration is measured from the start of the piece
        return _dur_seconds_at(v, 0.0, ctx)
    if spec.type == "num" and v.unit == "%":
        return v.value / 100.0
    return None


def _curve(stmt: A.ControlStmt, name: str, spec: Param, ctx: _Ctx) -> IR.ControlCurve | None:
    pts: list[tuple[float, float]] = []
    interp = "linear"
    if isinstance(stmt.value, A.Curve):
        interp = stmt.value.interp
        if interp not in ("linear", "exp", "step", "smooth"):
            ctx.err("MS281", f"unknown interpolation '{interp}'", stmt.span)
            return None
        raw = [(p.time, p.value, p.span) for p in stmt.value.points]
    elif isinstance(stmt.value, A.Number | A.Quantity):
        raw = [(A.Quantity(0.0, "s"), stmt.value, stmt.span)]
    else:
        ctx.err("MS282", "control value must be a number or curve(...)", stmt.span)
        return None
    for tq, vq, span in raw:
        v = _scalar(vq, spec, ctx)
        if v is None:
            unit = {"db": "dB", "hz": "hz", "time": "s, ms or b", "num": "a number or %"}[spec.type]
            ctx.err("MS282", f"{stmt.target} expects {unit}", span)
            return None
        pts.append((_to_seconds_abs(tq, ctx, span), v))
    if [t for t, _ in pts] != sorted(t for t, _ in pts):
        ctx.err("MS283", "curve points must be in ascending time order", stmt.span)
        return None
    lo, hi = spec.min, spec.max
    for _, v in pts:
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            ctx.err("MS284", f"{stmt.target} value {v:g} outside {lo:g}..{hi:g}", stmt.span)
            return None
    ir_unit = {"db": "dB", "hz": "Hz", "time": "s"}.get(spec.type)
    return IR.ControlCurve(target=name, points=pts, interp=interp, unit=ir_unit)  # type: ignore[arg-type]

"""Compiler: AST -> Music IR, with semantic/type checking.

Deterministic and side-effect free: no file, network or clock access. Resource limits guard
against runaway programs (e.g. ones written by an LLM).
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from musicascript import tuning as T
from musicascript.ir import models as IR

from . import ast as A
from .diagnostics import Diagnostic, MusicaError, shorten, shorten_list
from .parser import parse
from .stdlib import DEVICES, EFFECT_KINDS, INSTRUMENT_KINDS, TRACK_CONTROLS, Param

COMPILER_ID = "musicascript-compiler/0.2.0"
# #188: the limits live in the IR model, which enforces them on every document (also IR that
# was not compiled); the compiler reports them early, with a source position.
MAX_EVENTS = IR.MAX_EVENTS
MAX_DURATION_S = IR.MAX_DURATION_S
# Sounding pitches must lie in [MIN_HZ, MAX_HZ) (#144). MIN_HZ is an engineering floor, not a
# perceptual claim: one period of MIN_HZ (1000 s) still fits in the longest piece the compiler
# produces (MAX_DURATION_S), whereas below 1 / MAX_DURATION_S (~0.00083 Hz) no piece can hold
# even one cycle. It also keeps subnormal floats (e.g. 5e-321 Hz) out of the IR and so out of
# the exporters' octave arithmetic. MAX_HZ is the exclusive upper bound of IR `freq`. The IR
# itself keeps `0 < freq` (see MUSIC_IR_SPEC "Events").
MIN_HZ = 1e-3
MAX_HZ = 24000.0
_HZ_RANGE = f"must be >= {MIN_HZ:g} and < {MAX_HZ:g} Hz"
MAX_REPEAT = 2_000
MAX_LET_DEPTH = 32  # chain of let references (catches recursive lets)
# v0.2 evaluation limits. All are counts, never wall-clock time, so a program either always
# compiles or never does, on every machine (a time budget would make output machine-dependent).
MAX_NESTING = 400  # expression nesting depth, function calls included
MAX_CALL_DEPTH = 64  # user function (def) recursion depth
MAX_EVAL_STEPS = 2_000_000  # evaluation steps per compilation (AST nodes + notes copied)
MAX_DEF_PARAMS = 16
MAX_CHOICES = 256  # candidates of one choose(...)
MAX_NOTE_PARAMS = 32  # entries of one per-note parameter map
MAX_PARAM_LIST = 256  # numbers in one per-note list value
MAX_PARAM_TEXT = 256  # UTF-8 bytes of one per-note string or word value
MAX_PARAM_NAME_LEN = 64  # characters of a per-note parameter name, copied into every event (MS213)
MAX_PARAM_UNITS = 200_000  # per-note parameter size summed over all IR events
MAX_CHORD_NOTES = 64  # pitches in one chord
MAX_SEED = 2**53 - 1  # larger written integers are not exact as floats (source numbers)
MAX_METER_TERM = 255  # meter count and unit (MS215); a MIDI time-signature count is one byte
MAX_SECTION_INSTANCES = 2_000  # sections played by the form, repeats included
# #78: size limits on what the IR copies. A section name is written into every `form` instance,
# and an audio `cuts:` list into every event that uses it.
MAX_NAME_LEN = 64  # characters of a section, part, instrument or bus name (MS209)
MAX_SLICE_TIMES = 200_000  # audio `cuts:` entries summed over all IR events (MS298)
BUILTIN_FUNCTIONS = (
    "transpose",
    "retrograde",
    "invert",
    "augment",
    "concat",
    "loop",
    "choose",
    "audio",
)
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
        # before beat 0 the initial tempo holds (keeps negative times defined under a ramp,
        # where the log formula would leave its domain; such positions are reported as MS232)
        if self.ramp <= 0 or beat < 0:
            return beat * 60.0 / self.bpm0
        k = (self.bpm1 - self.bpm0) / self.ramp
        b = min(beat, self.ramp)
        # log1p/expm1 keep full precision when bpm1 is close to bpm0 (k -> 0)
        t = 60.0 / k * math.log1p(k * b / self.bpm0)
        if beat > self.ramp:
            t += (beat - self.ramp) * 60.0 / self.bpm1
        return t

    def beats(self, seconds: float) -> float:
        if self.ramp <= 0 or seconds < 0:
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
    params: tuple[tuple[str, IR.ParamValue], ...] = ()  # v0.2 per-note parameters

    @functools.cached_property
    def param_units(self) -> int:
        return _param_units(self.params)

    @functools.cached_property
    def weight(self) -> int:
        """Work to create or copy this note: itself, its chord members, its parameters."""
        return 1 + len(self.chord) + self.param_units


def _param_units(params: tuple[tuple[str, IR.ParamValue], ...]) -> int:
    """Size of a per-note parameter map: 1 per number, 1 per list element, 1 per 16 bytes
    of text."""
    units = 0
    for _, v in params:
        if isinstance(v, list):
            units += 1 + len(v)
        elif isinstance(v, str):
            units += 1 + len(v.encode("utf-8")) // 16
        else:
            units += 1
    return units


def _work(notes: list[_Note] | tuple[_Note, ...]) -> int:
    return sum(n.weight for n in notes)


@dataclass(frozen=True)
class _Notes:
    """An evaluated sequence (the value of a seq, let, function call ...)."""

    notes: tuple[_Note, ...]


# An evaluated value: literals stay AST nodes; sequences become _Notes; an unresolved bare
# name stays a NameRef (it may be a word such as a per-note parameter value).
RValue = (
    A.Number
    | A.Quantity
    | A.String
    | A.NotePitch
    | A.HzPitch
    | A.DegreePitch
    | A.ListValue
    | A.NameRef
    | A.Tone
    | _Notes
)


class _LimitExceeded(Exception):
    """An evaluation limit was hit: compilation stops with this diagnostic."""

    def __init__(self, diag: Diagnostic):
        self.diag = diag
        super().__init__(diag.message)


@dataclass
class _Ctx:
    tuning: IR.Tuning
    tempo: TempoMap
    lets: dict[str, A.Expr]
    diags: list[Diagnostic] = field(default_factory=list)
    n_events: int = 0
    speakers: str | None = None  # declared speaker layout name (spatial checks)
    # v0.2 evaluation state
    defs: dict[str, A.DefDecl] = field(default_factory=dict)
    seed: int = 0
    choose_sites: dict[A.Span, int] = field(default_factory=dict)  # call site -> ordinal
    draws: dict[int, int] = field(default_factory=dict)  # ordinal -> draws so far
    let_cache: dict[str, list[_Note]] = field(default_factory=dict)
    let_stack: list[str] = field(default_factory=list)
    call_depth: int = 0
    steps: int = 0
    over_duration_reported: bool = False
    param_units: int = 0  # per-note parameter size written to the IR so far
    reported: set[tuple[str, A.Span]] = field(default_factory=set)  # once-per-location diags
    slice_times: int = 0  # audio slice cut times written to the IR so far
    # #78: identical diagnostics (a section played many times by `form` repeats every error
    # of its material) are kept once. The key is (code, severity, message, (line, column)), so
    # a per-call diagnostic must carry its own span: one left at (0, 0) would merge with the
    # same diagnostic from another call. Only `err` / `warn` deduplicate; diagnostics appended
    # straight to `diags` (e.g. limit errors) are kept as they are.
    seen_diags: set[tuple[str, str, str, A.Span]] = field(default_factory=set)
    # errors reported through `err`, duplicates included, so code can ask "did this step
    # report an error?" even when the diagnostic was merged. Diagnostics appended directly to
    # `diags` are not counted.
    n_errors: int = 0
    failed_audio: set[tuple[A.Span, str]] = field(default_factory=set)  # (call site, part inst)

    def tick(self, depth: int, span: A.Span) -> None:
        """Count one evaluation step; stop compilation when a limit is exceeded."""
        self.charge(1, span)
        if depth > MAX_NESTING:
            raise _LimitExceeded(
                Diagnostic(
                    "MS903",
                    "error",
                    f"expression nesting too deep (> {MAX_NESTING})",
                    span[0],
                    span[1],
                )
            )

    def over_duration(self, what: str, span: A.Span) -> None:
        """MS904, reported once per compilation (a long form can overrun with every event)."""
        if not self.over_duration_reported:
            self.over_duration_reported = True
            self.err("MS904", f"{what} ends after the {MAX_DURATION_S:.0f}s limit", span)

    def charge(self, n: int, span: A.Span) -> None:
        """Count `n` steps of work. Every note a sequence operation creates or copies costs
        one step, so the budget bounds real work, not just the number of AST nodes."""
        self.steps += n
        if self.steps > MAX_EVAL_STEPS:
            raise _LimitExceeded(
                Diagnostic(
                    "MS907",
                    "error",
                    f"evaluation step budget exceeded ({MAX_EVAL_STEPS} steps)",
                    span[0],
                    span[1],
                    "a def recursion, choose() or large sequence copies are doing too much "
                    "work; simplify it",
                )
            )

    def err(self, code: str, msg: str, span: A.Span = (0, 0), hint: str | None = None) -> None:
        self.n_errors += 1
        self._add(Diagnostic(code, "error", msg, span[0], span[1], hint))

    def warn(self, code: str, msg: str, span: A.Span = (0, 0), hint: str | None = None) -> None:
        self._add(Diagnostic(code, "warning", msg, span[0], span[1], hint))

    def _add(self, d: Diagnostic) -> None:
        key = (d.code, d.severity, d.message, (d.line, d.column))
        if key not in self.seen_diags:
            self.seen_diags.add(key)
            self.diags.append(d)


# ---------------------------------------------------------------- public API
def compile_source(source: str, seed: int | None = None) -> tuple[IR.MusicIR, list[Diagnostic]]:
    """Parse + check + compile. Raises MusicaError if any error diagnostic is produced.

    `seed` overrides the source's `meta { seed: n }` for `choose(...)`; the same source and
    seed always give byte-identical IR.
    """
    piece = parse(source)
    return compile_piece(piece, source, seed=seed)


def check_source(source: str, seed: int | None = None) -> list[Diagnostic]:
    """Return all diagnostics (never raises for musical/semantic errors)."""
    try:
        _, diags = compile_source(source, seed=seed)
        return diags
    except MusicaError as e:
        return e.diagnostics


def compile_piece(
    piece: A.Piece, source: str = "", seed: int | None = None
) -> tuple[IR.MusicIR, list[Diagnostic]]:
    diags: list[Diagnostic] = []
    tuning = _tuning(piece.tuning, diags)
    tempo = _tempo(piece.tempo, diags)
    meter = _meter(piece.meter, diags)
    lets: dict[str, A.Expr] = {}
    for let in piece.lets:
        if let.name in lets:
            diags.append(
                Diagnostic("MS201", "error", f"'{shorten(let.name)}' defined twice", *let.span)
            )
        lets[let.name] = let.expr
    ctx = _Ctx(tuning, tempo, lets, diags)
    ctx.speakers = piece.speakers.name if piece.speakers is not None else None
    ctx.seed = _seed(piece, seed, ctx)
    ctx.defs = _defs(piece, ctx)
    ctx.choose_sites = _choose_sites(piece)
    _check_names(piece, ctx)

    instruments: list[IR.DeviceDef] = []
    inst_ids: set[str] = set()
    for inst in piece.instruments:
        if inst.name in inst_ids:
            ctx.err("MS201", f"instrument '{shorten(inst.name)}' defined twice", inst.span)
        inst_ids.add(inst.name)
        # an over-long name (MS209, reported) cannot be an IR id: check the call, drop the device
        dev = _device(_ir_name(inst.name), inst.call, ctx, instrument=True)
        if dev and dev.id == inst.name:
            instruments.append(dev)

    buses: list[IR.Bus] = []
    too_long_buses: set[str] = set()
    for bus in piece.buses:
        prefix = _ir_name(bus.name)
        fx = [d for i, c in enumerate(bus.chain) if (d := _device(f"{prefix}.{i}", c, ctx, False))]
        controls = _bus_controls(bus, fx, ctx)
        if len(bus.chain) > MAX_FX_PER_BUS or len(bus.controls) > MAX_CONTROLS_PER_BUS:
            ctx.err(
                "MS905",
                f"bus '{shorten(bus.name)}': at most {MAX_FX_PER_BUS} effects and "
                f"{MAX_CONTROLS_PER_BUS} controls",
                bus.span,
            )
        if prefix == bus.name:
            buses.append(IR.Bus(id=bus.name, effects=fx, controls=controls))
        else:
            too_long_buses.add(bus.name)
    bus_ids = {b.id for b in buses} | too_long_buses

    # parts that compile to tracks (name -> (declaration, instrument kind))
    valid: dict[str, tuple[A.PartDecl, IR.DeviceDef]] = {}
    seen_parts: set[str] = set()
    for part in piece.parts:
        if part.name in seen_parts:
            ctx.err("MS201", f"part '{shorten(part.name)}' defined twice", part.span)
        seen_parts.add(part.name)
        if part.instrument not in inst_ids:
            ctx.err(
                "MS202",
                f"part '{shorten(part.name)}' uses unknown instrument '{shorten(part.instrument)}'",
                part.span,
                f"declared instruments: {shorten_list(sorted(inst_ids)) or '(none)'}",
            )
            continue
        if part.route is not None and part.route not in bus_ids:
            ctx.err(
                "MS203",
                f"part '{shorten(part.name)}' routes to unknown bus '{shorten(part.route)}'",
                part.span,
            )
            continue
        inst_dev = next((i for i in instruments if i.id == part.instrument), None)
        if inst_dev is None:  # instrument declaration itself was invalid (already reported)
            continue
        if part.route in too_long_buses or _ir_name(part.name) != part.name:
            continue  # MS209, already reported: not an IR id
        if IR.is_reserved_name(part.name):
            continue  # MS217, already reported: not a track id
        if part.name not in valid:
            valid[part.name] = (part, inst_dev)

    tracks: list[IR.Track] = []
    form: list[IR.SectionSpan] = []
    try:
        events: dict[str, list[IR.NoteEvent | IR.SynthEvent | IR.AudioEvent]] = {}
        controls_by_part: dict[str, list[IR.ControlCurve]] = {}
        for name, (part, idev) in valid.items():
            events[name], controls_by_part[name] = _part_material(part, idev, ctx)
        form = _form(piece, valid, events, seen_parts, ctx)
        for name, (part, _) in valid.items():
            evs = events[name]
            evs.sort(key=lambda e: (e.start, getattr(e, "freq", 0) or 0))
            tracks.append(
                IR.Track(
                    id=name,
                    instrument=part.instrument,
                    bus=part.route,
                    events=evs,
                    controls=controls_by_part[name],
                )
            )
    except _LimitExceeded as e:
        ctx.diags.append(e.diag)
        raise MusicaError(ctx.diags) from None
    except RecursionError:
        ctx.err("MS903", "expression nesting too deep for the evaluator")
        raise MusicaError(ctx.diags) from None

    if ctx.n_events > MAX_EVENTS:
        ctx.err("MS901", f"too many events ({ctx.n_events} > {MAX_EVENTS})")

    end = max(
        [e.start + e.dur for t in tracks for e in t.events]
        + [p[0] for t in tracks for c in t.controls for p in c.points]
        + [p[0] for b in buses for c in b.controls for p in c.points]
        + [sec.end for sec in form]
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
                        f"plugin effect '{shorten(call.func)}' supports 1- or 2-channel "
                        f"pieces only (this piece has {channels})",
                        call.span,
                        "use built-in fx.* effects on multichannel pieces",
                    )

    meta: dict[str, IR.MetaValue] = {}
    for k, v in piece.meta.items():
        mv = _meta_value(k, v, ctx)
        if k != "seed" and mv is not None:
            meta[k] = mv

    errors = [d for d in ctx.diags if d.severity == "error"]
    if errors:
        raise MusicaError(ctx.diags)

    profile = meta.get("profile")
    ir = IR.MusicIR(
        title=piece.title,
        seed=ctx.seed,
        duration=max(duration, 0.01),
        channels=channels,
        speakers=speakers,
        meter=meter,
        tempo=tempo.segments(),
        tuning=tuning,
        instruments=instruments,
        buses=buses,
        tracks=tracks,
        form=form,
        meta=meta,
        provenance=IR.Provenance(
            compiler=COMPILER_ID,
            source_sha256=hashlib.sha256(source.encode()).hexdigest(),
            profile=profile if isinstance(profile, str) else None,
        ),
    )
    return ir, ctx.diags


# ---------------------------------------------------------------- declarations
def _check_names(piece: A.Piece, ctx: _Ctx) -> None:
    """MS209: section and part names are copied into the IR (a section name into every
    `form` instance), so their length is capped. Instrument and bus names are capped too
    (#187): they become IR ids, which the schema limits to 64 characters like a track id.
    The MS209 message does not repeat the name. A part name (a track id, its stem's file
    name) must not be a Windows reserved file name (MS217, #198; at most 4 characters, so it
    is quoted whole), and a part, instrument or bus name must not differ only in case from
    another of its kind (MS216, #198)."""
    decls: list[tuple[str, A.PartDecl | A.SectionDecl | A.InstrumentDecl | A.BusDecl]] = [
        ("part", p) for p in piece.parts
    ]
    decls += [("section", s) for s in piece.sections]
    decls += [("instrument", i) for i in piece.instruments]
    decls += [("bus", b) for b in piece.buses]
    for kind, decl in decls:
        if len(decl.name) > MAX_NAME_LEN:
            ctx.err(
                "MS209",
                f"{kind} name is {len(decl.name)} characters long (limit {MAX_NAME_LEN})",
                decl.span,
                "use a shorter name",
            )
        elif kind == "part" and IR.is_reserved_name(decl.name):
            ctx.err(
                "MS217",
                f"{kind} name '{decl.name}' is a reserved file name on Windows",
                decl.span,
                "rename it (CON, PRN, AUX, NUL, COM0-9 and LPT0-9 cannot name a stem file)",
            )
    # #198: part, instrument and bus names become IR ids, unique within their kind even
    # after casefolding (a part's stem `<name>.wav` is one file on a case-insensitive
    # filesystem). Exact repeats are MS201.
    first: dict[tuple[str, str], str] = {}
    for kind, decl in decls:
        if kind == "section":
            continue
        prev = first.setdefault((kind, decl.name.casefold()), decl.name)
        if prev != decl.name:
            ctx.err(
                "MS216",
                f"{kind} names '{shorten(prev)}' and '{shorten(decl.name)}' differ only in case",
                decl.span,
                "rename one of them: IR ids of a kind must differ in more than case",
            )


def _ir_name(name: str) -> str:
    """`name` if it can be an IR id, else the placeholder `_`: a name longer than
    MAX_NAME_LEN is an MS209 error, so the compile fails, but its declaration is still
    checked (with the placeholder id) to report the other errors in it."""
    return name if len(name) <= MAX_NAME_LEN else "_"


def _validation_text(e: ValueError) -> str:
    """A diagnostic message for `e` (`IR.validation_text`: `field: reason` items)."""
    return IR.validation_text(e)


def _reference_hz_error(what: str, hz: float) -> str | None:
    """MS210 message for a tuning reference frequency (`a4:`, `tonic:`), or None if valid.

    A reference need not sound itself (note names and degrees are computed from it and are
    checked as pitches, MS240), so it has no upper bound. It must still be finite and at least
    MIN_HZ, like every sounding pitch: that keeps zero, negative and subnormal values (IR
    `Tuning` requires `> 0`) out of the IR.
    """
    if not math.isfinite(hz):
        return f"{what} frequency is too large"
    if hz < MIN_HZ:
        return f"{what} must be >= {MIN_HZ:g} Hz, got {hz:g} Hz"
    return None


def _reference_kind(v: object) -> str:
    """How a wrongly typed `a4:` / `tonic:` value is named in its MS210 message (#160)."""
    if isinstance(v, A.Number):
        return f"a bare number ({v.value:g})"
    if isinstance(v, A.Quantity):
        return f"{v.value:g}{v.unit}"
    if isinstance(v, A.NotePitch):
        return f"the note {v.name}" + (f"{v.cents:+g}c" if v.cents else "")
    if isinstance(v, A.DegreePitch):
        return f"the degree ^{v.degree}"
    if isinstance(v, A.NameRef):
        return f"the name '{shorten(v.name)}'"
    if isinstance(v, A.BinOp | A.IfExpr):
        return "an expression"
    if isinstance(v, A.Call):
        return "a call"
    if isinstance(v, A.Seq):
        return "a sequence"
    return _kind(v)


def _reference_hint(what: str, v: object) -> str:
    """Hint for a wrongly typed tuning reference: a bare number only lacks its unit. That hint
    is given only when adding the unit makes a valid reference (#165): `a4: -440hz` or
    `tonic: 0hz` would be MS210 themselves."""
    if isinstance(v, A.Number) and math.isfinite(v.value) and v.value >= MIN_HZ:
        return f"write the unit: {what}: {v.value:g}hz"
    if what == "a4":
        return "write the frequency of A4, e.g. a4: 432hz"
    return "write a frequency or a note name, e.g. tonic: 261.63hz or tonic: C4"


def _repeated_keywords(args: Iterable[A.Arg]) -> list[A.Arg]:
    """The keyword arguments of one call whose name an earlier argument already used (#165).
    Collecting them into a `{name: value}` dict used to keep the last value silently."""
    seen: set[str] = set()
    out = []
    for a in args:
        if a.name is None:
            continue
        if a.name in seen:
            out.append(a)
        seen.add(a.name)
    return out


def _given_twice(what: str, a: A.Arg) -> str:
    return f"{what} argument '{shorten(a.name or '')}' given twice"


def _tuning(call: A.Call | None, diags: list[Diagnostic]) -> IR.Tuning:
    if call is None:
        return IR.Tuning(kind="edo", divisions=12, reference_hz=440.0)
    for a in _repeated_keywords(call.args):
        msg = _given_twice(f"{shorten(call.func)}()", a)
        diags.append(Diagnostic("MS210", "error", msg, *a.span, "give each argument once"))
    pos = [a.value for a in call.args if a.name is None]
    kw = {a.name: a.value for a in call.args if a.name is not None}

    def bad_reference(what: str, hz: float, span: A.Span) -> bool:
        msg = _reference_hz_error(what, hz)
        if msg is not None:
            diags.append(Diagnostic("MS210", "error", msg, *span))
        return msg is not None

    ref = kw.get("a4")
    ref_hz = 440.0
    if isinstance(ref, A.Quantity) and ref.unit == "hz":
        if not bad_reference("a4", ref.value, ref.span):
            ref_hz = ref.value
    elif ref is not None:  # a bare number, a note, `7st`, ...: used to fall back to 440 Hz (#160)
        diags.append(
            Diagnostic(
                "MS210",
                "error",
                f"a4 expects a frequency in hz, got {_reference_kind(ref)}",
                *ref.span,
                _reference_hint("a4", ref),
            )
        )
    tonic = kw.get("tonic")
    tonic_hz: float | None = None
    if isinstance(tonic, A.Quantity) and tonic.unit == "hz":
        if not bad_reference("tonic", tonic.value, tonic.span):
            tonic_hz = tonic.value
    elif tonic is not None and not isinstance(tonic, A.NotePitch):  # used to fall back to C4
        diags.append(
            Diagnostic(
                "MS210",
                "error",
                f"tonic expects a frequency in hz or a note name, got {_reference_kind(tonic)}",
                *tonic.span,
                _reference_hint("tonic", tonic),
            )
        )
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
            raise ValueError(f"unknown tuning '{shorten(fn)}' (use edo, ratios or cents)")
    except (ValueError, IndexError) as e:
        msg = _validation_text(e) if isinstance(e, ValueError) else str(e)
        diags.append(Diagnostic("MS210", "error", msg, *call.span))
        return IR.Tuning(kind="edo", divisions=12, reference_hz=440.0)
    if isinstance(tonic, A.NotePitch):
        try:
            f = T.frequency(tonic.name, tonic.cents, t)
            if not bad_reference("tonic", f, tonic.span):
                tonic_hz = f
        except ValueError as e:
            diags.append(Diagnostic("MS210", "error", str(e), *tonic.span))
        except OverflowError:
            msg = "tonic is far outside the audible range"
            diags.append(Diagnostic("MS210", "error", msg, *tonic.span))
    if tonic_hz is None:
        try:
            tonic_hz = T.frequency("C4", 0, t)
        except (ValueError, OverflowError):  # e.g. cents([0, 1300000]): 2 ** (c / 1200)
            tonic_hz = ref_hz * 2 ** (-9 / 12)
    # Build a validated model: model_copy(update=...) would skip the `tonic_hz > 0` check.
    try:
        return IR.Tuning(**t.model_dump(exclude={"tonic_hz"}), tonic_hz=tonic_hz)
    except ValueError as e:  # not expected: the default tonic comes from a checked a4
        diags.append(Diagnostic("MS210", "error", _validation_text(e), *call.span))
        return t


def _meter(decl: A.MeterDecl | None, diags: list[Diagnostic]) -> tuple[int, int] | None:
    """`meter n/d` (MS215): both whole numbers in 1..MAX_METER_TERM. The denominator need not
    be a power of two (irrational meters such as 4/3 are kept); exports that cannot write such a
    meter say so (docs/LANGUAGE_SPEC.md, header)."""
    if decl is None:
        return None
    ok = True
    for what, v in (("count", decl.count), ("unit", decl.unit)):
        if v != int(v) or not 1 <= v <= MAX_METER_TERM:
            ok = False
            diags.append(
                Diagnostic(
                    "MS215",
                    "error",
                    f"meter {what} {v:g} must be a whole number in 1..{MAX_METER_TERM}",
                    *decl.span,
                    "e.g. meter 3/4 or meter 7/8",
                )
            )
    return (int(decl.count), int(decl.unit)) if ok else None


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


def _meta_value(key: str, v: A.Value, ctx: _Ctx) -> IR.MetaValue | None:
    """A meta entry as IR data. A list keeps its numbers (`range: [40, 2000]`) or its
    strings / names (`style: ["baroque", "serial"]`, IR 0.6.0); mixing both is MS214, and so
    is any other item kind (a nested list, an expression, a note value, a call), which the IR
    cannot hold (#124: such items used to be dropped silently). A scalar of such a kind
    (`key: C4`) is MS214 as well (#130); `seed` is checked by `_seed` (MS212) instead."""
    if not isinstance(v, A.ListValue):
        pv = _plain(v)
        if pv is None and key != "seed":
            ctx.err(
                "MS214",
                f"meta {shorten(key)}: a value must be a number, a string, a name or a list "
                f"of them, not {_meta_item_kind(v)}",
                v.span,
                _meta_item_hint(v, key, in_list=False),
            )
        return pv
    bad = [x for x in v.items if not isinstance(x, A.Number | A.Quantity | A.String | A.NameRef)]
    for x in bad:
        ctx.err(
            "MS214",
            f"meta {shorten(key)}: a list item must be a number, a string or a name, "
            f"not {_meta_item_kind(x)}",
            x.span if x.span != (0, 0) else v.span,
            _meta_item_hint(x, key, in_list=True),
        )
    if bad:
        return None
    nums = [float(x.value) for x in v.items if isinstance(x, A.Number | A.Quantity)]
    texts = [
        x.value if isinstance(x, A.String) else x.name
        for x in v.items
        if isinstance(x, A.String | A.NameRef)
    ]
    if nums and texts:
        ctx.err(
            "MS214",
            f"meta {shorten(key)}: a list must hold only numbers or only strings, not both",
            v.span,
            'write numbers as strings or split the entry, e.g. style: ["baroque", "serial"]',
        )
        return None
    return texts if texts else nums


def _meta_item_kind(x: A.Value) -> str:
    """A short description of an unsupported meta list item for MS214 (user text shortened)."""
    if isinstance(x, A.ListValue):
        return "a nested list"
    if isinstance(x, A.NotePitch):
        return f"the note value {shorten(x.name)}"
    if isinstance(x, A.BinOp):
        return f"an expression ('{shorten(x.op)}')"
    if isinstance(x, A.IfExpr):
        return "an if expression"
    if isinstance(x, A.Call):
        return f"a call to {shorten(x.func)}"
    if isinstance(x, A.Seq):
        return "a seq"
    return "this kind of value"


def _meta_item_hint(x: A.Value, key: str, *, in_list: bool) -> str:
    """The MS214 hint for an unsupported meta value or list item, fitted to its kind (#130):
    quoting fits a note value (the IR keeps it as text), but not a nested list, an
    expression or a call, which meta never evaluates."""
    k = shorten(key)
    if isinstance(x, A.NotePitch):
        name = shorten(x.name)
        example = f'{k}: ["{name}"]' if in_list else f'{k}: "{name}"'
        return f"write the note as a string, e.g. {example}"
    if isinstance(x, A.ListValue):
        return "meta lists do not nest; flatten the list or split it into several entries"
    if isinstance(x, A.BinOp | A.IfExpr):
        return "meta values are not evaluated; write the result as a number, e.g. 3 for 1+2"
    return "meta values are not evaluated; write a number, a string or a name instead"


def _device(dev_id: str, call: A.Call, ctx: _Ctx, instrument: bool) -> IR.DeviceDef | None:
    kind = call.func
    for a in _repeated_keywords(call.args):
        ctx.err("MS222", _given_twice(shorten(kind), a), a.span, "give each parameter once")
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
            f"unknown {what} '{shorten(kind)}'",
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
                f"{kind} has no parameter '{shorten(a.name)}'",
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
            num = _freq(v, ctx)[0]  # MS240/MS242 instead of OverflowError/ValueError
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
    if isinstance(p, A.Quantity) and p.unit == "hz":
        # a Hz value outside a pitch position (call argument, name): e.g. invert(s, 440hz)
        p = A.HzPitch(p.value, p.span)
    try:
        if isinstance(p, A.NotePitch):
            label = p.name + (f"{p.cents:+g}c" if p.cents else "")
            return T.frequency(p.name, p.cents, ctx.tuning), label
        if isinstance(p, A.HzPitch):
            # the same bound as every other sounding pitch (_in_ir_range)
            if not MIN_HZ <= p.hz < MAX_HZ:
                ctx.err("MS240", f"frequency {p.hz:g} Hz {_HZ_RANGE}", p.span)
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


def _pitch_freq(
    p: A.PitchExpr | A.Quantity, ctx: _Ctx, env: dict[str, RValue], depth: int
) -> tuple[float | None, str | None]:
    """`_freq` for pitch positions that may hold a name or a call (v0.2)."""
    if not isinstance(p, A.NameRef | A.Call):
        return _freq(p, ctx)
    v = _value(p, ctx, env, depth + 1)
    if isinstance(v, A.NotePitch | A.HzPitch | A.DegreePitch | A.Quantity):
        return _freq(v, ctx)
    if isinstance(v, A.NameRef):
        ctx.err("MS250", f"undefined name '{shorten(v.name)}'", v.span)
    else:
        ctx.err("MS241", f"expected a pitch, got {_kind(v)}", p.span)
    return None, None


# ---------------------------------------------------------------- v0.2 declarations
def _seed(piece: A.Piece, override: int | None, ctx: _Ctx) -> int:
    """The effective seed: the compile option if given, else `meta { seed: n }`, else 0.

    Seeds are integers 0..2**53-1: source numbers are read as floats, which are exact only up
    to 2**53, so a larger written seed would silently become another seed.
    """
    if override is not None:
        if not 0 <= override <= MAX_SEED:
            ctx.err("MS212", f"seed must be an integer 0..2^53-1, got {override}")
            return 0
        return override
    v = piece.meta.get("seed")
    if v is None:
        return 0
    if not isinstance(v, A.Number) or not 0 <= v.value <= MAX_SEED or v.value != int(v.value):
        ctx.err("MS212", "meta seed must be an integer 0..2^53-1", getattr(v, "span", piece.span))
        return 0
    return int(v.value)


def _defs(piece: A.Piece, ctx: _Ctx) -> dict[str, A.DefDecl]:
    defs: dict[str, A.DefDecl] = {}
    for d in piece.defs:
        if d.name in defs or d.name in ctx.lets:
            ctx.err("MS201", f"'{shorten(d.name)}' defined twice", d.span)
            continue
        if d.name in BUILTIN_FUNCTIONS:
            ctx.err("MS266", f"def '{shorten(d.name)}' would shadow the built-in function", d.span)
            continue
        if len(set(d.params)) != len(d.params):
            ctx.err("MS266", f"def '{shorten(d.name)}': parameter names must be distinct", d.span)
            continue
        if len(d.params) > MAX_DEF_PARAMS:
            ctx.err(
                "MS266", f"def '{shorten(d.name)}': at most {MAX_DEF_PARAMS} parameters", d.span
            )
            continue
        defs[d.name] = d
    return defs


def _choose_sites(piece: A.Piece) -> dict[A.Span, int]:
    """Number every `choose(...)` call site in source order.

    Draws are keyed by (seed, site ordinal, draw count at that site). Ordinals depend only on
    the order of the `choose` calls in the source, so reformatting never changes a piece;
    adding or removing a `choose` call renumbers the calls after it (see LANGUAGE_SPEC).
    """
    spans: set[A.Span] = set()

    def walk(node: object) -> None:
        if isinstance(node, A.Call) and node.func == "choose":
            spans.add(node.span)
        if dataclasses.is_dataclass(node) and not isinstance(node, type):
            for f in dataclasses.fields(node):
                walk(getattr(node, f.name))
        elif isinstance(node, tuple | list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            for x in node.values():
                walk(x)

    walk(piece)
    return {sp: i for i, sp in enumerate(sorted(spans))}


# ---------------------------------------------------------------- expressions -> note lists
def _expand(
    expr: A.Expr | A.Value | RValue, ctx: _Ctx, depth: int = 0, env: dict[str, RValue] | None = None
) -> list[_Note]:
    """Evaluate `expr` as a sequence of notes."""
    env = env or {}
    ctx.tick(depth, getattr(expr, "span", (0, 0)))
    if isinstance(expr, A.Seq):
        out: list[_Note] = []
        for it in expr.items:
            if isinstance(it, A.NoteItem):
                f, lab = _pitch_freq(it.pitch, ctx, env, depth + 1)
                params = _note_params(it.params, ctx, env, depth + 1)
                if f is not None:
                    out.append(_Note(f, it.dur, lab, line=it.span[0], params=params))
            elif isinstance(it, A.RestItem):
                out.append(_Note(None, it.dur, line=it.span[0]))
            elif isinstance(it, A.ChordItem):
                out.append(_chord(it, ctx, env, depth + 1))
            else:
                out.extend(_expand(it, ctx, depth + 1, env))
            if len(out) > MAX_EVENTS:
                ctx.err("MS901", f"sequence expands to more than {MAX_EVENTS} events", expr.span)
                return []
        return out
    if isinstance(expr, A.ChordItem):
        return [_chord(expr, ctx, env, depth + 1)]
    v = _value(expr, ctx, env, depth + 1)
    if isinstance(v, _Notes):
        ctx.charge(_work(v.notes), getattr(expr, "span", (0, 0)))
        return list(v.notes)
    if isinstance(v, A.NameRef):
        ctx.err("MS250", f"undefined name '{shorten(v.name)}'", v.span)
        return []
    ctx.err("MS251", f"expected a sequence, got {_kind(v)}", getattr(v, "span", (0, 0)))
    return []


def _kind(v: object) -> str:
    return {
        A.Number: "a number",
        A.Quantity: "a quantity",
        A.String: "a string",
        A.ListValue: "a list",
        A.Tone: "Tone",
        _Notes: "a sequence",
    }.get(type(v), type(v).__name__)


def _let_notes(ref: A.NameRef, ctx: _Ctx, depth: int) -> list[_Note]:
    """A let is evaluated once (in an empty environment) and its notes are reused."""
    name = ref.name
    if name in ctx.let_cache:
        return ctx.let_cache[name]
    if name in ctx.let_stack or len(ctx.let_stack) >= MAX_LET_DEPTH:
        ctx.err("MS903", "expression nesting too deep (recursive let?)", ref.span)
        return []
    ctx.let_stack.append(name)
    try:
        notes = _expand(ctx.lets[name], ctx, depth + 1, {})
    finally:
        ctx.let_stack.pop()
    ctx.let_cache[name] = notes
    return notes


def _value(v: A.Value | A.Expr | RValue, ctx: _Ctx, env: dict[str, RValue], depth: int) -> RValue:
    """Evaluate a value or expression (pure; bounded by the evaluation limits)."""
    ctx.tick(depth, getattr(v, "span", (0, 0)))
    if isinstance(
        v,
        _Notes | A.Number | A.Quantity | A.String | A.NotePitch | A.HzPitch | A.DegreePitch,
    ):
        return v
    if isinstance(v, A.Tone):
        return v
    if isinstance(v, A.NameRef):
        if v.name in env:
            return env[v.name]
        if v.name in ctx.lets:
            let_notes = _let_notes(v, ctx, depth + 1)
            ctx.charge(_work(let_notes), v.span)
            return _Notes(tuple(let_notes))
        return v
    if isinstance(v, A.ListValue):
        items = tuple(_value(x, ctx, env, depth + 1) for x in v.items)
        return A.ListValue(items, v.span)  # type: ignore[arg-type]
    if isinstance(v, A.BinOp):
        return _binop(v, ctx, env, depth + 1)
    if isinstance(v, A.IfExpr):
        cond = _value(v.cond, ctx, env, depth + 1)
        if not isinstance(cond, A.Number):
            ctx.err("MS253", f"if condition must be a number, got {_kind(cond)}", v.span)
            return _Notes(())
        return _value(v.then if cond.value != 0 else v.other, ctx, env, depth + 1)
    if isinstance(v, A.Seq | A.ChordItem):
        seq_notes = _expand(v, ctx, depth + 1, env)
        ctx.charge(_work(seq_notes), v.span)
        return _Notes(tuple(seq_notes))
    if isinstance(v, A.Call):
        if v.func == "choose":
            return _value(_choose(v, ctx, env, depth + 1), ctx, env, depth + 1)
        if v.func in ctx.defs:
            return _call_user(v, ctx, env, depth + 1)
        call_notes = _call(v, ctx, depth + 1, env)
        ctx.charge(_work(call_notes), v.span)
        return _Notes(tuple(call_notes))
    ctx.err("MS251", f"unexpected {type(v).__name__}", getattr(v, "span", (0, 0)))
    return _Notes(())


def _binop(b: A.BinOp, ctx: _Ctx, env: dict[str, RValue], depth: int) -> RValue:
    left = _value(b.left, ctx, env, depth + 1)
    right = _value(b.right, ctx, env, depth + 1)
    op = b.op

    def bad(why: str) -> A.Number:
        ctx.err("MS252", f"'{op}': {why}", b.span)
        return A.Number(0.0, b.span)

    def finite(x: float) -> float | None:
        return x if math.isfinite(x) else None

    if op in ("<", "<=", ">", ">=", "==", "!="):
        if isinstance(left, A.Number) and isinstance(right, A.Number):
            a, c = left.value, right.value
        elif (
            isinstance(left, A.Quantity)
            and isinstance(right, A.Quantity)
            and left.unit == right.unit
        ):
            a, c = left.value, right.value
        elif isinstance(left, A.String) and isinstance(right, A.String) and op in ("==", "!="):
            return A.Number(float((left.value == right.value) == (op == "==")), b.span)
        else:
            return bad(f"cannot compare {_kind(left)} with {_kind(right)}")
        res = {
            "<": a < c,
            "<=": a <= c,
            ">": a > c,
            ">=": a >= c,
            "==": a == c,
            "!=": a != c,
        }[op]
        return A.Number(1.0 if res else 0.0, b.span)

    ln = left.value if isinstance(left, A.Number) else None
    rn = right.value if isinstance(right, A.Number) else None
    lq = left if isinstance(left, A.Quantity) else None
    rq = right if isinstance(right, A.Quantity) else None
    if op == "/" and (rn == 0 or (rq is not None and rq.value == 0)):
        return bad("division by zero")
    out: float | None
    if ln is not None and rn is not None:
        out = finite({"+": ln + rn, "-": ln - rn, "*": ln * rn, "/": ln / rn if rn else 0.0}[op])
        return A.Number(out, b.span) if out is not None else bad("result is not finite")
    if lq is not None and rq is not None and lq.unit == rq.unit and op in ("+", "-", "/"):
        if op == "/":
            out = finite(lq.value / rq.value)
            return A.Number(out, b.span) if out is not None else bad("result is not finite")
        out = finite(lq.value + rq.value if op == "+" else lq.value - rq.value)
        return A.Quantity(out, lq.unit, b.span) if out is not None else bad("not finite")
    if lq is not None and rn is not None and op in ("*", "/"):
        out = finite(lq.value * rn if op == "*" else lq.value / rn)
        return A.Quantity(out, lq.unit, b.span) if out is not None else bad("not finite")
    if ln is not None and rq is not None and op == "*":
        out = finite(ln * rq.value)
        return A.Quantity(out, rq.unit, b.span) if out is not None else bad("not finite")
    return bad(f"not defined for {_kind(left)} and {_kind(right)}")


def _choose(c: A.Call, ctx: _Ctx, env: dict[str, RValue], depth: int) -> A.Value | RValue:
    """Pick one candidate of `choose([a, b, ...], [w_a, w_b, ...])`; only it is evaluated."""
    pos = [a.value for a in c.args if a.name is None]
    kw = {a.name: a.value for a in c.args if a.name}
    repeated = _repeated_keywords(c.args)
    if repeated:
        ctx.err("MS265", _given_twice("choose()", repeated[0]), repeated[0].span)
        return _Notes(())
    unknown = sorted(set(kw) - {"weights"})
    if unknown or not pos or len(pos) > 2 or (len(pos) == 2 and "weights" in kw):
        ctx.err("MS265", "usage: choose([a, b, ...]) or choose([a, b, ...], [weights])", c.span)
        return _Notes(())
    cands_v = pos[0]
    if isinstance(cands_v, A.NameRef) and cands_v.name in env:
        cands_v = env[cands_v.name]  # type: ignore[assignment]
    if not isinstance(cands_v, A.ListValue) or not cands_v.items:
        ctx.err("MS265", "choose: the first argument must be a non-empty [list]", c.span)
        return _Notes(())
    cands = cands_v.items
    if len(cands) > MAX_CHOICES:
        ctx.err("MS265", f"choose: at most {MAX_CHOICES} candidates", c.span)
        return _Notes(())
    w_v = pos[1] if len(pos) == 2 else kw.get("weights")
    weights = [1.0] * len(cands)
    if w_v is not None:
        wv = _value(w_v, ctx, env, depth + 1)
        if not isinstance(wv, A.ListValue) or not all(isinstance(x, A.Number) for x in wv.items):
            ctx.err("MS265", "choose: weights must be a [list] of numbers", c.span)
            return _Notes(())
        weights = [x.value for x in wv.items if isinstance(x, A.Number)]
        if len(weights) != len(cands):
            ctx.err(
                "MS265",
                f"choose: {len(cands)} candidates but {len(weights)} weights",
                c.span,
            )
            return _Notes(())
        total_w = sum(weights)
        if (
            any(x < 0 or not math.isfinite(x) for x in weights)
            or not math.isfinite(total_w)
            or total_w <= 0
        ):
            ctx.err("MS265", "choose: weights must be >= 0 with a positive, finite sum", c.span)
            return _Notes(())
    u = _draw(ctx, c.span)
    total = sum(weights)
    acc = 0.0
    for cand, weight in zip(cands, weights, strict=True):
        acc += weight
        if u * total < acc:
            return cand
    return cands[max(i for i, x in enumerate(weights) if x > 0)]  # float rounding at u ~ 1


def _draw(ctx: _Ctx, span: A.Span) -> float:
    """Deterministic uniform number in [0, 1) for one evaluation of a choose call site."""
    site = ctx.choose_sites.get(span, -1)
    k = ctx.draws.get(site, 0)
    ctx.draws[site] = k + 1
    digest = hashlib.sha256(f"musicascript/choose|{ctx.seed}|{site}|{k}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2.0**64


def _call_user(c: A.Call, ctx: _Ctx, env: dict[str, RValue], depth: int) -> RValue:
    """Call a `def`: arguments are evaluated once (by value), then the body in a fresh scope
    that sees only the parameters, the lets and the other defs."""
    d = ctx.defs[c.func]
    pos = [a for a in c.args if a.name is None]
    bound: dict[str, A.Value] = {}
    for p_name, a in zip(d.params, pos, strict=False):
        bound[p_name] = a.value
    problems: list[str] = []
    if len(pos) > len(d.params):
        problems.append(f"takes {len(d.params)} argument(s), got {len(pos)}")
    # every keyword argument in order, not a {name: arg} dict: that kept the last of two
    # `x:` silently (#165); now the second one is "given twice" like a positional + `x:`
    for a in c.args:
        if a.name is None:
            continue
        k = a.name
        if k not in d.params:
            unknown = f"has no parameter '{shorten(k)}'"
            if unknown not in problems:
                problems.append(unknown)
        elif k in bound:
            problems.append(f"parameter '{shorten(k)}' given twice")
        else:
            bound[k] = a.value
    missing = [p for p in d.params if p not in bound]
    if missing:
        problems.append(f"missing argument(s): {shorten_list(missing)}")
    if problems:
        ctx.err(
            "MS260",
            f"{shorten(c.func)}(): " + "; ".join(problems),
            c.span,
            f"def {shorten(c.func)}({shorten_list(d.params)})",
        )
        return _Notes(())
    if ctx.call_depth >= MAX_CALL_DEPTH:
        raise _LimitExceeded(
            Diagnostic(
                "MS906",
                "error",
                f"recursion too deep: more than {MAX_CALL_DEPTH} nested def calls "
                f"({shorten(c.func)})",
                c.span[0],
                c.span[1],
                "make sure the recursion reaches its base case (if ... then ... else ...)",
            )
        )
    new_env = {p: _value(bound[p], ctx, env, depth + 1) for p in d.params}
    ctx.call_depth += 1
    try:
        return _value(d.body, ctx, new_env, depth + 1)
    finally:
        ctx.call_depth -= 1


def _note_params(
    params: A.NoteParams, ctx: _Ctx, env: dict[str, RValue], depth: int
) -> tuple[tuple[str, IR.ParamValue], ...]:
    """Evaluate a per-note parameter map: numbers, strings, bare words, lists of numbers."""
    if not params:
        return ()
    if len(params) > MAX_NOTE_PARAMS:
        ctx.err("MS272", f"at most {MAX_NOTE_PARAMS} per-note parameters", _span_of(params[0][1]))
        return ()
    out: dict[str, IR.ParamValue] = {}
    for name, raw in params:
        # #108: the name becomes a key of every event's params. Like MS209 this only reports
        # (not again for a repeated name); the entry is still checked, and the error stops
        # compilation, so no IR carries the name.
        if len(name) > MAX_PARAM_NAME_LEN and name not in out:
            ctx.err(
                "MS213",
                f"per-note parameter name is {len(name)} characters long "
                f"(limit {MAX_PARAM_NAME_LEN})",
                _span_of(raw),
                "use a shorter name",
            )
        if name in out:
            ctx.err("MS272", f"per-note parameter '{shorten(name)}' given twice", _span_of(raw))
            continue
        v = _value(raw, ctx, env, depth + 1)
        pv: IR.ParamValue | None = None
        if isinstance(v, A.Number):
            pv = v.value if math.isfinite(v.value) else None
        elif isinstance(v, A.String):
            pv = v.value
        elif isinstance(v, A.NameRef):
            pv = v.name  # a bare word, e.g. articulation: staccato
        elif isinstance(v, A.ListValue) and all(
            isinstance(x, A.Number) and math.isfinite(x.value) for x in v.items
        ):
            pv = [x.value for x in v.items if isinstance(x, A.Number)]
        if isinstance(pv, list) and len(pv) > MAX_PARAM_LIST:
            ctx.err(
                "MS272",
                f"per-note parameter '{shorten(name)}': "
                f"a list has at most {MAX_PARAM_LIST} numbers",
                _span_of(raw),
            )
            continue
        if isinstance(pv, str) and len(pv.encode("utf-8")) > MAX_PARAM_TEXT:
            ctx.err(
                "MS272",
                f"per-note parameter '{shorten(name)}': text is at most {MAX_PARAM_TEXT} bytes",
                _span_of(raw),
            )
            continue
        if pv is None:
            ctx.err(
                "MS272",
                f"per-note parameter '{shorten(name)}' must be a finite number, string, word "
                f"or list of finite numbers, got {_kind(v)}",
                _span_of(raw),
                "units are not kept in per-note parameters; write plain numbers",
            )
            continue
        out[name] = pv
    return tuple(out.items())


def _span_of(v: object) -> A.Span:
    sp = getattr(v, "span", (0, 0))
    return sp if isinstance(sp, tuple) else (0, 0)


def _chord(
    c: A.ChordItem, ctx: _Ctx, env: dict[str, RValue] | None = None, depth: int = 0
) -> _Note:
    if len(c.pitches) > MAX_CHORD_NOTES:
        ctx.err("MS908", f"a chord has at most {MAX_CHORD_NOTES} pitches", c.span)
        return _Note(None, c.dur, line=c.span[0])
    fs = [f for p in c.pitches if (f := _pitch_freq(p, ctx, env or {}, depth + 1)[0]) is not None]
    params = _note_params(c.params, ctx, env or {}, depth + 1)
    return _Note(fs[0] if fs else None, c.dur, None, tuple(fs[1:]), c.span[0], params)


def _call(c: A.Call, ctx: _Ctx, depth: int, env: dict[str, RValue] | None = None) -> list[_Note]:
    env = env or {}
    fn = c.func
    known = ("transpose", "invert", "augment", "retrograde", "loop", "concat")
    if fn == "audio":
        ctx.err(
            "MS290",
            "audio(...) is an event, not part of a sequence",
            c.span,
            "write it directly after 'at <time>:' or 'repeat ...:'",
        )
        return []
    if fn not in known:
        ctx.err(
            "MS264",
            f"unknown function '{shorten(fn)}'",
            c.span,
            "functions: " + shorten_list([*BUILTIN_FUNCTIONS, *sorted(ctx.defs)]),
        )
        return []
    repeated = _repeated_keywords(c.args)
    if repeated:  # a {name: value} dict would keep the last one silently (#165)
        ctx.err("MS260", _given_twice(f"{fn}()", repeated[0]), repeated[0].span)
        return []
    pos = [_value(a.value, ctx, env, depth + 1) for a in c.args if a.name is None]
    kw = {a.name: _value(a.value, ctx, env, depth + 1) for a in c.args if a.name}

    def need(i: int, what: str) -> RValue | None:
        if len(pos) <= i:
            ctx.err("MS260", f"{fn}() missing argument {i + 1} ({what})", c.span)
            return None
        return pos[i]

    if fn in ("transpose", "invert", "augment", "retrograde", "loop"):
        src = need(0, "sequence")
        if src is None:
            return []
        notes = _expand(src, ctx, depth + 1, env)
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
            if not isinstance(ax, A.NotePitch | A.HzPitch | A.DegreePitch | A.Quantity):
                ctx.err("MS241", f"invert axis must be a pitch, got {_kind(ax)}", c.span)
                return notes
            axis, _ = _freq(ax, ctx)
            if axis is None:
                return notes
            return [
                _Note(
                    axis * axis / n.freq if n.freq else None,
                    n.dur,
                    None,
                    tuple(axis * axis / f for f in n.chord),
                    n.line,
                    n.params,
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
                    n.params,
                )
                for n in notes
            ]
        k = need(1, "times")  # loop
        if not isinstance(k, A.Number) or not 1 <= k.value <= MAX_REPEAT:
            ctx.err("MS263", f"loop times must be 1..{MAX_REPEAT}", c.span)
            return notes
        if len(notes) * int(k.value) > MAX_EVENTS:
            ctx.err("MS901", f"loop would create more than {MAX_EVENTS} events", c.span)
            return []
        return notes * int(k.value)
    out: list[_Note] = []  # concat
    for p in pos:
        out.extend(_expand(p, ctx, depth + 1, env))
        if len(out) > MAX_EVENTS:
            ctx.err("MS901", f"concat would create more than {MAX_EVENTS} events", c.span)
            return []
    return out


def _in_ir_range(f: float, ctx: _Ctx, span: A.Span) -> bool:
    """Sounding frequencies must lie in [MIN_HZ, MAX_HZ), which is inside the IR's
    0 < f < 24000 Hz. Transforms (transpose, invert) and extreme degrees can leave that range
    even when every written pitch is valid; report it as a diagnostic instead of failing IR
    validation."""
    if math.isfinite(f) and MIN_HZ <= f < MAX_HZ:
        return True
    ctx.err(
        "MS240",
        f"resulting frequency {f:g} Hz {_HZ_RANGE}",
        span,
        "a transpose/invert or scale degree moved this pitch out of range",
    )
    return False


def _scale(n: _Note, ratio: float) -> _Note:
    return _Note(
        n.freq * ratio if n.freq else None,
        n.dur,
        None,
        tuple(f * ratio for f in n.chord),
        n.line,
        n.params,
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
                    f"audio() has no argument '{shorten(a.name)}'",
                    a.span,
                    "arguments: " + ", ".join(AUDIO_ARGS),
                )
            elif a.name in self.kw:
                ctx.err("MS290", f"audio() argument '{a.name}' given twice", a.span)
            self.kw[a.name] = a
        if len(self.pos) > 1 or (self.pos and "asset" in self.kw):
            ctx.err(
                "MS290", "audio() takes at most one positional argument (the asset id)", call.span
            )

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
            f"'{shorten(asset)}' is not a registry asset id (paths are not allowed)",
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
    n_err = ctx.n_errors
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
    elif ctx.n_errors == n_err:
        ctx.err(
            "MS293",
            "audio() needs dur: here (the material length is only known when rendering)",
            span,
            "add dur: <time>, or give length: without slicing or looping",
        )
    if dur is None or asset is None or ctx.n_errors != n_err:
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
        ctx.err("MS290", f"audio(): {_validation_text(e)}", span)
        return None


# ---------------------------------------------------------------- parts and sections
Events = list[IR.NoteEvent | IR.SynthEvent | IR.AudioEvent]


def _rel_seconds(q: A.Quantity, origin: float, ctx: _Ctx, span: A.Span) -> float:
    """Absolute seconds of position `q` measured from `origin` (0 = piece start).

    Beats are counted from the beat at `origin` under the tempo map, so a section that
    starts during a tempo ramp keeps its rhythm in beats.
    """
    if not origin:
        return _to_seconds_abs(q, ctx, span)
    if q.unit == "b":
        return ctx.tempo.seconds(ctx.tempo.beats(origin) + q.value)
    if q.unit in ("s", "ms"):
        return origin + _to_seconds_abs(q, ctx, span)
    return _to_seconds_abs(q, ctx, span)  # reports MS230


def _place(
    start: float, ev: A.Event, span: A.Span, events: Events, inst: IR.DeviceDef, ctx: _Ctx
) -> None:
    pitched = inst.kind not in ("synth.noise",)
    vel = 0.8 if ev.velocity is None else ev.velocity
    if not 0 <= vel <= 1:
        ctx.err("MS270", f"velocity {vel} must be within 0..1", span)
        vel = min(max(vel, 0.0), 1.0)
    audio_call = _audio_call(ev.expr, ctx)
    if audio_call is not None:
        site = (audio_call.span, inst.id)
        if site in ctx.failed_audio:
            # its errors are reported; don't validate it again for every repetition. Accepted
            # trade-off: a later repetition that would fail differently (e.g. a dur: in beats
            # measured elsewhere on a tempo ramp) is not reported; compilation fails anyway.
            return
        aev = _audio_event(audio_call, start, vel, inst, ctx)
        if aev is None:
            ctx.failed_audio.add(site)
        else:
            if start + aev.dur > MAX_DURATION_S:
                ctx.over_duration("event", span)
                return
            if aev.slice is not None and aev.slice.times:
                ctx.slice_times += len(aev.slice.times)
                if ctx.slice_times > MAX_SLICE_TIMES:
                    raise _LimitExceeded(
                        Diagnostic(
                            "MS298",
                            "error",
                            f"audio() cuts: lists exceed {MAX_SLICE_TIMES} times in all",
                            audio_call.span[0],
                            audio_call.span[1],
                            "long cuts: lists on many events; use slice: n, of: k or fewer cuts",
                        )
                    )
            ref = IR.SourceRef(line=span[0], beat=round(ctx.tempo.beats(start), 6))
            events.append(aev.model_copy(update={"source": ref}))
            ctx.n_events += 1
        return
    if isinstance(ev.expr, A.Tone):
        dur = _dur_seconds_at(ev.expr.dur, start, ctx)
        f = _pitch_freq(ev.expr.pitch, ctx, {}, 0)[0] if ev.expr.pitch is not None else None
        if f is not None and not _in_ir_range(f, ctx, span):
            return
        if start + dur > MAX_DURATION_S:
            ctx.over_duration("event", span)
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
            ctx.over_duration("event", span)
            return
        if n.freq is not None:
            beat = ctx.tempo.beats(t)
            params = dict(n.params)
            for f in (n.freq, *n.chord):
                if not _in_ir_range(f, ctx, span):
                    continue
                if n.params:
                    ctx.charge(n.param_units, span)
                    ctx.param_units += n.param_units
                    if ctx.param_units > MAX_PARAM_UNITS:
                        raise _LimitExceeded(
                            Diagnostic(
                                "MS272",
                                "error",
                                f"per-note parameters exceed {MAX_PARAM_UNITS} values in all",
                                span[0],
                                span[1],
                                "large per-note lists or texts on many notes; keep them small",
                            )
                        )
                src = IR.SourceRef(line=n.line, beat=round(beat, 6))
                if pitched:
                    events.append(
                        IR.NoteEvent(
                            start=t,
                            dur=dur,
                            freq=f,
                            label=n.label if f == n.freq else None,
                            velocity=vel,
                            params=params,
                            source=src,
                        )
                    )
                else:
                    events.append(
                        IR.SynthEvent(
                            start=t, dur=dur, freq=f, velocity=vel, params=params, source=src
                        )
                    )
                ctx.n_events += 1
                if ctx.n_events > MAX_EVENTS:
                    return
        t += dur


def _q(q: A.Quantity) -> str:
    return f"{q.value:g}{q.unit}"


def _checked_start(start: float, written: str, span: A.Span, ctx: _Ctx) -> float | None:
    """MS232: the absolute start of an event must be a finite time, not before 0.

    Positions inside a section are relative to the section instance and may precede it
    (a pickup into the section), as long as the event still starts at or after the start
    of the piece. `written` names the position as the user wrote it. A position that is
    valid as written can still overflow to a non-finite time (a huge beat count at a slow
    tempo); that is reported here too, before it reaches IR validation. Reported once per
    source location, so a section played many times by `form` gives one diagnostic.
    """
    if math.isfinite(start) and start >= -1e-9:
        return max(start, 0.0)  # absorb round-off at time 0
    key = ("MS232", span)
    if key not in ctx.reported:
        ctx.reported.add(key)
        if math.isfinite(start):
            ctx.err(
                "MS232",
                f"position {written} falls at {start:g}s, before the start of the piece",
                span,
                "events cannot start before 0s; move the position later",
            )
        else:
            ctx.err(
                "MS232",
                f"position {written} is too large to be represented as a time",
                span,
                f"events must end within {MAX_DURATION_S:.0f}s; use a smaller position",
            )
    return None


def _place_items(
    items: tuple[A.PartItem, ...], origin: float, events: Events, inst: IR.DeviceDef, ctx: _Ctx
) -> None:
    """Place the `at` / `repeat` statements of `items`, with times relative to `origin`."""
    for item in items:
        if isinstance(item, A.AtStmt):
            q = item.time
            span = q.span if q.span != (0, 0) else item.span
            start = _checked_start(
                _rel_seconds(q, origin, ctx, item.span), f"at {_q(q)}", span, ctx
            )
            if start is not None:
                _place(start, item.event, item.span, events, inst, ctx)
        elif isinstance(item, A.RepeatStmt):
            if not 1 <= item.count <= MAX_REPEAT:
                ctx.err("MS263", f"repeat count must be 1..{MAX_REPEAT}", item.span)
                continue
            q, every = item.start, item.every
            cursor = _rel_seconds(q, origin, ctx, item.span)
            for i in range(item.count):
                if every.unit != q.unit:
                    # advance in seconds, measuring each step at its own position (tempo ramps)
                    if i > 0:
                        cursor += _dur_seconds_at(every, cursor, ctx)
                    raw = cursor
                else:
                    pos = A.Quantity(q.value + i * every.value, q.unit)
                    raw = _rel_seconds(pos, origin, ctx, item.span)
                # point at `from` for the first repetition, at `every` for later ones
                at = q if i == 0 else every
                span = at.span if at.span != (0, 0) else item.span
                written = f"from {_q(q)}" + (f" + {i} * every {_q(every)}" if i else "")
                start = _checked_start(raw, written, span, ctx)
                if start is None:
                    break  # once per statement
                _place(start, item.event, item.span, events, inst, ctx)
                if ctx.n_events > MAX_EVENTS or cursor > MAX_DURATION_S:
                    break


def _part_material(
    part: A.PartDecl, inst: IR.DeviceDef, ctx: _Ctx
) -> tuple[Events, list[IR.ControlCurve]]:
    events: Events = []
    controls: list[IR.ControlCurve] = []
    inst_kind = inst.kind
    _place_items(
        tuple(i for i in part.items if not isinstance(i, A.ControlStmt)), 0.0, events, inst, ctx
    )
    for item in part.items:
        if isinstance(item, A.ControlStmt):
            c = _control(item, inst_kind, part.instrument, ctx)
            if c and any(IR.control_key(o) == IR.control_key(c) for o in controls):
                ctx.err("MS288", f"'{shorten(c.target)}' is controlled twice", item.span)
            elif c:
                controls.append(c)
    return events, controls


def _form(
    piece: A.Piece,
    valid: dict[str, tuple[A.PartDecl, IR.DeviceDef]],
    events: dict[str, Events],
    declared_parts: set[str],
    ctx: _Ctx,
) -> list[IR.SectionSpan]:
    """Play the sections in form order, one after another, into their parts' events."""
    sections: dict[str, A.SectionDecl] = {}
    for decl in piece.sections:
        if decl.name in sections:
            ctx.err("MS201", f"section '{shorten(decl.name)}' defined twice", decl.span)
            continue
        sections[decl.name] = decl
        for sp in decl.parts:
            if sp.part not in declared_parts:
                ctx.err(
                    "MS311",
                    f"section '{shorten(decl.name)}' uses unknown part '{shorten(sp.part)}'",
                    sp.span,
                    "declare it with 'part <name> on <instrument> { }'",
                )
    for extra in piece.forms[1:]:
        ctx.err("MS201", "form declared twice", extra.span)
    if piece.forms:
        items = list(piece.forms[0].items)
    else:  # no form: every section once, in declaration order
        items = [A.FormItem(s, 1, sections[s].span) for s in sections]
    if not items:
        return []
    total = 0
    for it in items:
        if it.section not in sections:
            ctx.err(
                "MS310",
                f"form names unknown section '{shorten(it.section)}'",
                it.span,
                f"sections: {shorten_list(sorted(sections)) or '(none)'}",
            )
        if not 1 <= it.times <= MAX_REPEAT:
            ctx.err("MS263", f"form repeat count must be 1..{MAX_REPEAT}", it.span)
        total += max(it.times, 0)
    if total > MAX_SECTION_INSTANCES:
        ctx.err(
            "MS263",
            f"form plays {total} sections (limit {MAX_SECTION_INSTANCES})",
            piece.forms[0].span if piece.forms else piece.span,
        )
        return []
    out: list[IR.SectionSpan] = []
    occurrences: dict[str, int] = {}
    warned: set[str] = set()
    cursor = 0.0
    for it in items:
        sec = sections.get(it.section)
        if sec is None or not 1 <= it.times <= MAX_REPEAT:
            continue
        for _ in range(it.times):
            origin = cursor
            material_end = origin
            for sp in sec.parts:
                if sp.part not in valid:
                    continue  # unknown or invalid part (reported)
                inst = valid[sp.part][1]
                evs = events[sp.part]
                before = len(evs)
                _place_items(sp.items, origin, evs, inst, ctx)
                material_end = max([material_end] + [e.start + e.dur for e in evs[before:]])
            if sec.length is not None:
                end = origin + _dur_seconds_at(sec.length, origin, ctx)
                if material_end > end + 1e-9 and sec.name not in warned:
                    warned.add(sec.name)
                    ctx.warn(
                        "MS312",
                        f"material of section '{shorten(sec.name)}' sounds past its length "
                        "(it overlaps the next section)",
                        sec.span,
                    )
            else:
                end = material_end
            if end <= origin:
                ctx.err(
                    "MS313",
                    f"section '{shorten(sec.name)}' has no material and no length",
                    sec.span,
                    "give it 'length <time>' or some at/repeat statements",
                )
                return out
            if end > MAX_DURATION_S:
                ctx.over_duration("form", it.span)
                return out
            occurrences[sec.name] = occurrences.get(sec.name, 0) + 1
            out.append(
                IR.SectionSpan(
                    name=sec.name, start=origin, end=end, occurrence=occurrences[sec.name]
                )
            )
            cursor = end
            if ctx.n_events > MAX_EVENTS:
                return out
    return out


def _speakers(piece: A.Piece, ctx: _Ctx) -> IR.SpeakerLayout | None:
    """Resolve `speakers <layout>` (spatial controls are checked in `_control`)."""
    decl = piece.speakers
    if decl is None:
        return None
    if decl.name not in IR.SPEAKER_PRESETS:
        ctx.err(
            "MS205",
            f"unknown speaker layout '{shorten(decl.name)}'",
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


# Track controls applied by the mixer, never by the instrument: the bare names minus the
# layout trajectory targets (which also exist as qualified instrument parameters, IR 0.3.0).
# Must equal runtime.plugin.params.MIXER_TARGETS; lang does not import the runtime, so a test
# asserts the two stay equal.
_MIXER_CONTROLS = frozenset(TRACK_CONTROLS) - IR.LAYOUT_TARGETS
# Plugin device params read by the plugin host itself (= runtime.plugin.params.RESERVED_KEYS,
# also asserted by a test): never a plugin parameter, so never a control target.
_PLUGIN_HOST_PARAMS = frozenset({"component"})


def _suffixed_key_hint(param: str, inst_kind: str, inst_name: str) -> str:
    # A plugin parameter whose reported name maps to a reserved key gets a suffix, which
    # depends on the order the plugin reports its parameters (`unique_keys`). The CLI defaults
    # to `--role effect`, so name the instrument role explicitly.
    asset = shorten(inst_kind.removeprefix("plugin."))
    return (
        f"a plugin parameter '{param}' is usually '{shorten(inst_name)}.{param}_2'; "
        f"exact keys: `musica plugins params {asset} --role instrument [--component <name>]`"
    )


def _plugin_host_param_error(
    stmt: A.ControlStmt, param: str, inst_kind: str, inst_name: str, ctx: _Ctx
) -> None:
    # read by the plugin host when it loads the plugin, never forwarded to it
    ctx.err(
        "MS280",
        f"'{shorten(stmt.target)}': {param} is a plugin host setting, not an instrument parameter",
        stmt.span,
        f"set it in the declaration; {_suffixed_key_hint(param, inst_kind, inst_name)}",
    )


def _control(
    stmt: A.ControlStmt, inst_kind: str, inst_name: str, ctx: _Ctx
) -> IR.ControlCurve | None:
    is_plugin = inst_kind.startswith("plugin.")
    if "." in stmt.target:
        # <instrument>.<param>: always the instrument parameter, never a track control
        owner, _, param = stmt.target.rpartition(".")
        if owner != inst_name:
            ctx.err(
                "MS280",
                f"'{shorten(owner)}' is not this part's instrument",
                stmt.span,
                f"use '{shorten(inst_name)}.<param>' or a bare control name",
            )
            return None
        if param in _MIXER_CONTROLS:
            # gain/pan/azimuth are track mixer controls (reserved plugin keys): a qualified
            # form would bypass the layout checks and be ignored by the runtimes
            ctx.err(
                "MS280",
                f"'{shorten(stmt.target)}': {param} is a track mixer control, "
                "not an instrument parameter",
                stmt.span,
                f"write a bare '{param}'"
                + (f"; {_suffixed_key_hint(param, inst_kind, inst_name)}" if is_plugin else ""),
            )
            return None
        if is_plugin and param in _PLUGIN_HOST_PARAMS:
            _plugin_host_param_error(stmt, param, inst_kind, inst_name, ctx)
            return None
        spec = DEVICES.get(inst_kind, {}).get(param)
        if spec is None and is_plugin:
            spec = Param("num", None)
        if spec is None or spec.type not in ("db", "num", "hz", "time"):
            ctx.err("MS280", f"{inst_kind} has no numeric parameter '{shorten(param)}'", stmt.span)
            return None
        c = _curve(stmt, param, spec, ctx)
        return c.model_copy(update={"device": inst_name}) if c else None
    if stmt.target in IR.LAYOUT_TARGETS and ctx.speakers is None:
        ctx.err(
            "MS206",
            f"'{shorten(stmt.target)}' needs a speaker layout",
            stmt.span,
            "declare e.g. 'speakers ring8' with 'channels 8'"
            + (
                f", or write '{shorten(inst_name)}.{stmt.target}' for the plugin parameter"
                if is_plugin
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
    if is_plugin and stmt.target in _PLUGIN_HOST_PARAMS:
        _plugin_host_param_error(stmt, stmt.target, inst_kind, inst_name, ctx)
        return None
    spec = TRACK_CONTROLS.get(stmt.target) or DEVICES.get(inst_kind, {}).get(stmt.target)
    if spec is None and is_plugin:
        # plugin parameter: name and range are checked by runtime.plugin against what the
        # real plugin reports (never invented here)
        spec = Param("num", None)
    if spec is None or spec.type not in ("db", "num", "hz", "time"):
        ctx.err(
            "MS280",
            f"'{shorten(stmt.target)}' is not a controllable parameter of this part",
            stmt.span,
            "track controls: gain, pan, azimuth, elevation, distance; or a numeric parameter "
            "of the instrument",
        )
        return None
    if stmt.target not in TRACK_CONTROLS and not spec.continuous:
        ctx.warn(
            "MS285",
            f"{inst_kind}.{shorten(stmt.target)} is sampled at each note onset, not continuously",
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
                f"bus '{shorten(bus.name)}': "
                + (f"'{sel}' is ambiguous" if amb else f"no effect '{shorten(sel)}' in this bus"),
                stmt.span,
                f"effects here: {shorten_list(sorted(selectors)) or '(none)'}",
            )
            continue
        dev = target_dev
        spec = DEVICES[dev.kind].get(param)
        if spec is None:
            ctx.err(
                "MS280",
                f"{dev.kind} has no parameter '{shorten(param)}'",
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
            ctx.err("MS288", f"'{shorten(stmt.target)}' is controlled twice", stmt.span)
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
            ctx.err("MS281", f"unknown interpolation '{shorten(interp)}'", stmt.span)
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
            ctx.err("MS282", f"{shorten(stmt.target)} expects {unit}", span)
            return None
        t = _to_seconds_abs(tq, ctx, span)
        if not math.isfinite(t):
            ctx.err(
                "MS232",
                "curve point time is too large to be represented as a time",
                span,
                f"place curve points within the {MAX_DURATION_S:.0f}s piece limit",
            )
            return None
        pts.append((t, v))
    if [t for t, _ in pts] != sorted(t for t, _ in pts):
        ctx.err("MS283", "curve points must be in ascending time order", stmt.span)
        return None
    lo, hi = spec.min, spec.max
    for _, v in pts:
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            ctx.err(
                "MS284", f"{shorten(stmt.target)} value {v:g} outside {lo:g}..{hi:g}", stmt.span
            )
            return None
    ir_unit = {"db": "dB", "hz": "Hz", "time": "s"}.get(spec.type)
    return IR.ControlCurve(target=name, points=pts, interp=interp, unit=ir_unit)  # type: ignore[arg-type]

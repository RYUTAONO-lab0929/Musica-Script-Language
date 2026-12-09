"""Music IR: the engine-neutral intermediate representation.

Design rules (see docs/MUSIC_IR_SPEC.md):
- All times are absolute seconds. The original musical time is kept in `source` for traceability.
- Pitch is stored as frequency in Hz plus an optional label. MIDI numbers are *derived* at export.
- Notes, synthesis gestures, audio-file events and continuous control curves are peers.
- Space is a peer of time: `MusicIR.speakers` declares the loudspeaker layout and the track
  controls `azimuth` / `elevation` / `distance` are the source's spatial trajectory (0.3.0).
- Audio material (0.4.0): `AudioEvent` plays a region / slice of a registered asset with
  reverse, crossfaded looping, varispeed, time-stretch, pitch-shift, gain and fades.
- Form is recorded next to time: `MusicIR.form` lists the played section instances (0.5.0),
  and a note may carry an open map of named per-note parameters (`NoteEvent.params`, 0.5.0).
- `MusicIR.meta` values may also be lists of strings (0.6.0), e.g. several style tags.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    Strict,
    ValidationError,
    model_validator,
)

SCHEMA_VERSION = "0.6.0"

# #188: resource limits of every Music IR document. The compiler enforces them on source
# (MS901 / MS902 / MS904) and imports them from here; the model enforces them again on IR
# that never went through the compiler (hand-written JSON via `POST /render {ir}`,
# `musica render x.json`, the agent and the plugin runtime), so no entry point can ask a
# runtime for a longer piece or more events than a compiled one could hold.
MAX_DURATION_S = 1200.0  # seconds; `MusicIR.duration` (JSON schema `maximum`)
MAX_EVENTS = 50_000  # events over all tracks of one document

ParamValue = float | str | list[float]
# 0.6.0: a meta value may also be a list of strings (e.g. `style: ["baroque", "serial"]`).
# Device and note parameters keep `ParamValue`; only `MusicIR.meta` widens.
# #124: the list items are strict, so a list never mixes numbers and strings even in loaded
# JSON: lax union matching would turn `[1.5, "2"]` into `[1.5, 2.0]` and `[true]` into
# `[1.0]`. #130: scalars are strict too, so `{"x": true}` is rejected instead of becoming
# 1.0 (and `"2"` stays a string). Strict numbers still accept integers; the JSON schema is
# unchanged.
MetaValue = (
    Annotated[float, Strict()]
    | Annotated[str, Strict()]
    | list[Annotated[float, Strict()]]
    | list[Annotated[str, Strict()]]
)


class _Strict(BaseModel):
    # allow_inf_nan=False: NaN/Inf would serialise to JSON `null` and the document could not
    # be loaded again, and a runtime would have to survive them (e.g. int(round(inf * sr))):
    # every IR float must be finite.
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class SourceRef(_Strict):
    line: int = 0
    beat: float | None = None


class NoteEvent(_Strict):
    kind: Literal["note"] = "note"
    start: float = Field(ge=0)
    dur: float = Field(gt=0)
    freq: float = Field(gt=0, lt=24000)
    label: str | None = None
    velocity: float = Field(default=0.8, ge=0, le=1)
    # 0.5.0: named per-note parameters from the source (articulation, dynamics, ...). They
    # are data for runtimes and analysis; a runtime that does not know a name ignores it.
    params: dict[str, ParamValue] = {}
    source: SourceRef = SourceRef()


class SynthEvent(_Strict):
    """A sound gesture without discrete pitch semantics (noise, texture, drone...)."""

    kind: Literal["synth"] = "synth"
    start: float = Field(ge=0)
    dur: float = Field(gt=0)
    freq: float | None = Field(default=None, gt=0, lt=24000)
    velocity: float = Field(default=0.8, ge=0, le=1)
    params: dict[str, ParamValue] = {}
    source: SourceRef = SourceRef()


# Registry ids only (e.g. `audio_0123456789abcdef0123`): no slashes, no `~`, no drive letters,
# so a filesystem path can never be smuggled into an IR as an asset reference (0.4.0).
ASSET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
MAX_SLICES = 4096

# #187: track, instrument and bus ids have the source grammar's NAME shape, capped at 64
# characters (the compiler's MAX_NAME_LEN). A track id is also a file name (its stem is
# `<id>.wav`), so it must never hold a path separator, `.`/`..`, a drive letter or be empty.
NAME_ID_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
# A bus effect is `<bus>.<index>` (the compiler names effects by their place in the chain), so
# a device id is a NAME with an optional numeric suffix. Instrument ids are plain NAMEs
# (checked by `MusicIR`; `DeviceDef` serves both).
DEVICE_ID_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]{0,63}(\.[0-9]{1,4})?$"
# #198: device names Windows reserves in every directory, in any case and with any extension
# (`CON`, `con.wav`, `Com1.txt`; Microsoft's file naming rules also list COM0 and LPT0). A
# track id names its stem file (`<id>.wav`), so it is none of them. Instrument, bus and effect
# ids never name a file and may be any NAME (`bus aux` is an ordinary audio name).
WINDOWS_RESERVED_NAMES = frozenset(
    ["con", "prn", "aux", "nul"] + [f"{p}{i}" for p in ("com", "lpt") for i in range(10)]
)


def is_reserved_name(name: str) -> bool:
    """True if `name`, up to its first `.`, is a Windows reserved device name (any case)."""
    return name.split(".", 1)[0].casefold() in WINDOWS_RESERVED_NAMES


def _not_reserved(name: str) -> str:
    if is_reserved_name(name):
        # #217: fixed wording; the id itself is not repeated
        raise ValueError(
            "a track id must not be a reserved file name on Windows "
            "(CON, PRN, AUX, NUL, COM0-COM9, LPT0-LPT9, in any case)"
        )
    return name


NameId = Annotated[str, Field(pattern=NAME_ID_PATTERN)]
# a track id: a NAME that can also be a file name on Windows (#198)
TrackId = Annotated[str, Field(pattern=NAME_ID_PATTERN), AfterValidator(_not_reserved)]
# Fields holding a mapping with caller-chosen keys: in a validation error `loc` the item after
# one of them is such a key (raw input), so `validation_text` shows it as `<key>`.
DICT_FIELDS = frozenset({"params", "meta"})


# #207: pydantic error types whose `loc` ends in a key the caller chose (an unknown field name)
# and whose message quotes a discriminator tag the caller sent; both are raw input.
_KEY_LOC_TYPES = frozenset({"extra_forbidden"})
_TAG_TYPES = frozenset({"union_tag_invalid"})
_VALUE_ERROR_PREFIX = "Value error, "


def safe_loc(loc: tuple[int | str, ...] | list[int | str], err_type: str = "") -> list[int | str]:
    """`loc` with every caller-chosen key replaced by `<key>`: the item after a mapping field
    (`params`, `meta`, #198) and, for an `extra_forbidden` error, the unknown key itself at
    any depth (#207). Field names and list indexes are kept."""
    out: list[int | str] = [
        "<key>" if i > 0 and loc[i - 1] in DICT_FIELDS else x for i, x in enumerate(loc)
    ]
    if err_type in _KEY_LOC_TYPES and out:
        out[-1] = "<key>"
    return out


def safe_msg(err_type: str, msg: str, ctx: dict[str, object] | None = None) -> str:
    """pydantic's message for one error, without the caller's input: a bad discriminator tag
    gets fixed wording naming only the expected tags (from the schema, never the input)."""
    if err_type in _TAG_TYPES:
        ctx = ctx or {}
        disc, expected = ctx.get("discriminator"), ctx.get("expected_tags")
        text = "input tag does not match any expected tag"
        if isinstance(disc, str):
            text += f" for discriminator {disc}"
        if isinstance(expected, str):
            text += f" (expected: {expected})"
        return text
    if err_type == "value_error":
        # #228: a validator's `ValueError` text without pydantic's "Value error, " prefix
        return msg.removeprefix(_VALUE_ERROR_PREFIX)
    return msg


def safe_errors(errors: Iterable[Mapping[str, object]]) -> list[tuple[list[int | str], str]]:
    """`(loc, msg)` for each pydantic / FastAPI error dict, with caller-chosen keys and tags
    removed. The error's `input`, `ctx` and documentation `url` are never part of the result."""
    out: list[tuple[list[int | str], str]] = []
    for err in errors:
        kind, msg, loc, ctx = err.get("type"), err.get("msg"), err.get("loc"), err.get("ctx")
        kind = kind if isinstance(kind, str) else ""
        loc_items = list(loc) if isinstance(loc, list | tuple) else []
        out.append(
            (
                safe_loc([x if isinstance(x, int) else str(x) for x in loc_items], kind),
                safe_msg(kind, str(msg), ctx if isinstance(ctx, dict) else None),
            )
        )
    return out


def validation_text(e: ValueError) -> str:
    """A one-line message for `e`: pydantic's `ValidationError` report (model name, the raw
    `input_value` and a documentation URL) is reduced to `field: reason` items, so the
    caller's input is never echoed back (a caller-chosen key in a `loc` becomes `<key>`, #198,
    #207, and a bad discriminator tag is not repeated); any other `ValueError` keeps its own
    message. A whole-model validator's error (empty `loc`) is its reason alone, e.g.
    `tracks[1].bus: unknown bus` (#228)."""
    if isinstance(e, ValidationError):
        errors = e.errors(include_url=False)
        return "; ".join(
            msg if not loc and err["type"] == "value_error" else f"{_loc_text(loc)}: {msg}"
            for err, (loc, msg) in zip(errors, safe_errors(errors), strict=True)
        )
    return str(e)


def _loc_text(loc: list[int | str]) -> str:
    return ".".join(str(x) for x in loc) or "value"


class AudioSlice(_Strict):
    """Which part of an audio event's source region to play (0.4.0).

    `by` = `onsets`: slice `index` starts at the index-th onset the runtime detects in the
    region and ends at the next onset (or the region end). `count`: the region is cut into
    `count` equal slices. `times`: the region is cut at `times` (seconds from the region
    start, ascending), giving `len(times) + 1` slices.
    """

    by: Literal["onsets", "count", "times"]
    index: int = Field(ge=0, lt=MAX_SLICES)
    count: int | None = Field(default=None, ge=1, le=MAX_SLICES)
    times: list[float] = Field(default=[], max_length=MAX_SLICES - 1)

    @model_validator(mode="after")
    def _consistent(self) -> AudioSlice:
        if self.by == "count":
            if self.count is None or self.times:
                raise ValueError("slice by count needs 'count' (and no 'times')")
            if self.index >= self.count:
                raise ValueError("slice index must be less than 'count'")
        elif self.by == "times":
            if self.count is not None or not self.times:
                raise ValueError("slice by times needs 'times' (and no 'count')")
            if any(t <= 0 for t in self.times) or any(
                b <= a for a, b in zip(self.times, self.times[1:], strict=False)
            ):
                raise ValueError("slice times must be positive and strictly ascending")
            if self.index > len(self.times):
                raise ValueError("slice index must not exceed the number of cuts in 'times'")
        elif self.count is not None or self.times:
            raise ValueError("slice by onsets takes no 'count' or 'times'")
        return self


class AudioEvent(_Strict):
    """Playback of an audio asset referenced by registry id (never a filesystem path).

    Source material (0.4.0): the region `[offset, offset + length)` of the asset (`length`
    null = to the asset end), optionally narrowed to one `slice` of it, optionally reversed,
    optionally looped (with a crossfade of `loop_xfade` s at the loop point). It is then
    played with varispeed `rate` (tape-style: pitch and speed together), time-stretched by
    `stretch` (duration factor, pitch kept) and pitch-shifted by `pitch` cents (duration
    kept). The event sounds for at most `dur` seconds (less if the material runs out), with
    `fade_in` / `fade_out` at its edges and amplitude `velocity * 10**(gain_db / 20)`.
    """

    kind: Literal["audio"] = "audio"
    start: float = Field(ge=0)
    dur: float = Field(gt=0)
    asset: str = Field(pattern=ASSET_ID_PATTERN)
    offset: float = Field(default=0.0, ge=0)
    rate: float = Field(default=1.0, gt=0)
    velocity: float = Field(default=0.8, ge=0, le=1)
    source: SourceRef = SourceRef()
    # 0.4.0 -------------------------------------------------------------------------------
    length: float | None = Field(default=None, gt=0)
    slice: AudioSlice | None = None
    reverse: bool = False
    loop: bool = False
    loop_xfade: float = Field(default=0.01, ge=0, le=10)
    stretch: float = Field(default=1.0, ge=1 / 16, le=16)
    pitch: float = Field(default=0.0, ge=-4800, le=4800)  # cents
    gain_db: float = Field(default=0.0, ge=-120, le=24)
    fade_in: float = Field(default=0.002, ge=0)
    fade_out: float = Field(default=0.002, ge=0)
    fade_shape: Literal["equal_power", "linear"] = "equal_power"


# Fields an AudioEvent gained in 0.4.0 (a document declaring an older version must not use them).
AUDIO_FIELDS_040 = frozenset(
    {
        "length",
        "slice",
        "reverse",
        "loop",
        "loop_xfade",
        "stretch",
        "pitch",
        "gain_db",
        "fade_in",
        "fade_out",
        "fade_shape",
    }
)


Event = Annotated[NoteEvent | SynthEvent | AudioEvent, Field(discriminator="kind")]


class ControlCurve(_Strict):
    """A continuous control signal over absolute time.

    On a `Track`: `target` is `gain` (dB), `pan` (-1..1), one of the spatial targets
    `azimuth` (deg), `elevation` (deg, 0.3.0) and `distance` (m, 0.3.0), or a parameter of
    the track's instrument; `device` is null. On a `Bus` (since 0.2.0): `target` is a
    parameter of the effect whose `DeviceDef.id` is `device` (required, must be in that bus).
    """

    target: str
    points: list[tuple[float, float]]
    interp: Literal["linear", "exp", "step", "smooth"] = "linear"
    unit: str | None = None
    device: str | None = None  # 0.2.0: owning device id (bus effect controls)

    @model_validator(mode="after")
    def _sorted(self) -> ControlCurve:
        ts = [t for t, _ in self.points]
        if not self.points:
            raise ValueError("curve needs at least one point")
        if ts != sorted(ts):
            raise ValueError("curve points must be in ascending time order")
        return self


class DeviceDef(_Strict):
    """An instrument or effect. `kind` is a namespaced id such as `synth.fm` or `fx.reverb`.

    Plugin-backed devices use `plugin.<registry-id>`; their params are only valid if the
    registry has reported those parameter names from the real plugin.
    """

    id: str = Field(pattern=DEVICE_ID_PATTERN)
    kind: str
    params: dict[str, ParamValue] = {}


class Bus(_Strict):
    id: NameId
    effects: list[DeviceDef] = []
    gain_db: float = 0.0
    controls: list[ControlCurve] = []  # 0.2.0: effect-parameter curves (device = effect id)

    @model_validator(mode="after")
    def _control_refs(self) -> Bus:
        fx_ids = {e.id for e in self.effects}
        keys = [(c.device, c.target) for c in self.controls]
        if len(keys) != len(set(keys)):
            raise ValueError("bus: duplicate (device, target) controls")
        for j, c in enumerate(self.controls):
            if c.device is None or c.device not in fx_ids:
                raise ValueError(f"controls[{j}].device must name one of the bus's effects")
        return self


# Track control targets that form the spatial trajectory of a source (see SpeakerLayout).
SPATIAL_TARGETS = ("azimuth", "elevation", "distance")
# 0.3.0: these two are only meaningful with a speaker layout. A track control with one of
# these targets and `device` null is the trajectory; with `device` = the track's instrument
# it addresses the instrument parameter of that name (e.g. a plugin's "Distance").
LAYOUT_TARGETS = frozenset({"elevation", "distance"})
MAX_DISTANCE_M = 1000.0


def is_trajectory(c: ControlCurve) -> bool:
    """True for the spatial-layout trajectory curves `elevation` / `distance` (device null)."""
    return c.device is None and c.target in LAYOUT_TARGETS


def control_key(c: ControlCurve) -> tuple[str | None, str]:
    """Uniqueness key of a track control: the target, plus the device for the layout targets
    (so the `distance` trajectory and an instrument parameter `distance` can coexist)."""
    return (c.device if c.target in LAYOUT_TARGETS else None, c.target)


class Speaker(_Strict):
    """One loudspeaker. Its position in `SpeakerLayout.speakers` is its output channel.

    `azimuth` is in degrees on the horizontal plane: 0 = front, positive = counter-clockwise
    seen from above (towards the listener's left), as in Pulkki (1997).
    """

    azimuth: float = Field(ge=-360, le=360)


class SpeakerLayout(_Strict):
    """A horizontal (2-D) loudspeaker layout; `speakers[i]` feeds output channel `i`.

    Elevated speakers (domes) are not part of schema 0.3.0.
    """

    name: str
    speakers: list[Speaker] = Field(min_length=2, max_length=16)

    @model_validator(mode="after")
    def _distinct(self) -> SpeakerLayout:
        dirs = [round(s.azimuth % 360.0, 9) for s in self.speakers]
        if len(set(dirs)) != len(dirs):
            raise ValueError("speaker layout: two speakers share a direction")
        return self


SPEAKER_PRESETS: dict[str, tuple[float, ...]] = {
    # conventional stereo pair: left at +30 deg, right at -30 deg (channel 0 = L, 1 = R)
    "stereo": (30.0, -30.0),
    # equally spaced ring, channel k at k * 45 deg counter-clockwise from the front
    "ring8": tuple(k * 45.0 for k in range(8)),
}


def speaker_layout(name: str) -> SpeakerLayout:
    """A named preset layout (`stereo`, `ring8`)."""
    if name not in SPEAKER_PRESETS:
        raise ValueError(f"unknown speaker layout (known: {', '.join(SPEAKER_PRESETS)})")
    return SpeakerLayout(name=name, speakers=[Speaker(azimuth=a) for a in SPEAKER_PRESETS[name]])


class SectionSpan(_Strict):
    """One played instance of a source `section`, in form order (0.5.0).

    `start`/`end` are absolute seconds; `occurrence` counts the instances of the same
    section name so far (1-based), so `form [A, B, A]` gives A#1, B#1, A#2.
    """

    name: str
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    occurrence: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> SectionSpan:
        if self.end <= self.start:
            raise ValueError("section: end must be after start")
        return self


class Track(_Strict):
    id: TrackId
    instrument: NameId
    bus: NameId | None = None
    events: list[Event] = []
    controls: list[ControlCurve] = []


class TempoSegment(_Strict):
    start_beat: float
    start_time: float
    bpm: float = Field(gt=0, le=1000)
    bpm_end: float = Field(gt=0, le=1000)
    end_beat: float | None = None


class Tuning(_Strict):
    kind: Literal["edo", "ratios", "cents"]
    reference_hz: float = Field(gt=0)
    reference_label: str = "A4"
    divisions: int | None = None
    steps: list[float] = []  # ratios or cents depending on kind
    tonic_hz: float = Field(default=261.6255653005986, gt=0)  # base of degree pitches (^n)


class Provenance(_Strict):
    compiler: str
    source_sha256: str
    profile: str | None = None
    notes: list[str] = []


def _check_unique(kind: str, field: str, ids: list[str]) -> None:
    """Raise if two of `ids` are equal, or equal after casefolding (#198). The message names
    the two places (`field[i]`), not the ids (#217)."""
    seen: dict[str, int] = {}
    for j, x in enumerate(ids):
        i = seen.get(x.casefold())
        if i is not None and ids[i] == x:
            raise ValueError(f"duplicate {kind} id: {field}[{j}].id repeats {field}[{i}].id")
        if i is not None:
            raise ValueError(f"{kind} ids {field}[{i}].id and {field}[{j}].id differ only in case")
        seen[x.casefold()] = j


class MusicIR(_Strict):
    schema_version: str = SCHEMA_VERSION
    title: str
    seed: int = 0
    duration: float = Field(gt=0, le=MAX_DURATION_S)
    channels: int = Field(default=2, ge=1, le=16)
    meter: tuple[int, int] | None = None
    tempo: list[TempoSegment]
    tuning: Tuning
    instruments: list[DeviceDef]
    buses: list[Bus] = []
    tracks: list[Track]
    speakers: SpeakerLayout | None = None  # 0.3.0: null = legacy pan / equal-ring panning
    form: list[SectionSpan] = []  # 0.5.0: section instances in time order (empty = no form)
    meta: dict[str, MetaValue] = {}  # 0.6.0: also list[str]
    provenance: Provenance

    @model_validator(mode="after")
    def _refs(self) -> MusicIR:
        n_events = sum(len(t.events) for t in self.tracks)
        if n_events > MAX_EVENTS:
            raise ValueError(f"too many events ({n_events} > {MAX_EVENTS})")
        self._check_ids()
        inst = {i.id for i in self.instruments}
        buses = {b.id for b in self.buses}
        # #217: messages name the location (`tracks[i]`) and the rule, never an id: even a
        # NAME-shaped id is caller input (it could be a token such as `sk_live_...`)
        for i, t in enumerate(self.tracks):
            where = f"tracks[{i}]"
            if t.instrument not in inst:
                raise ValueError(f"{where}.instrument: unknown instrument")
            if t.bus is not None and t.bus not in buses:
                raise ValueError(f"{where}.bus: unknown bus")
            if len({control_key(c) for c in t.controls}) != len(t.controls):
                raise ValueError(f"{where}: duplicate control targets")
            for j, c in enumerate(t.controls):
                if c.device is not None and c.device != t.instrument:
                    raise ValueError(
                        f"{where}.controls[{j}].device must be null or the track's instrument"
                    )
            self._check_spatial(where, t)
        self._check_tempo_order()
        for k in range(1, len(self.form)):
            if self.form[k].start < self.form[k - 1].end - 1e-9:
                raise ValueError(f"form[{k}]: section starts before section form[{k - 1}] ends")
        if self.speakers is not None and len(self.speakers.speakers) != self.channels:
            raise ValueError("speakers: the number of speakers must equal 'channels'")
        return self

    def _check_ids(self) -> None:
        """#187: ids are unique within their kind (a track id names its stem file, so two
        tracks must not share one), and an instrument id is a plain NAME, not `<bus>.<n>`.
        #198: also after casefolding, so `Lead` and `lead` fail here and not when their
        stems are written (one file on a case-insensitive filesystem)."""
        for n, inst in enumerate(self.instruments):
            if "." in inst.id:
                raise ValueError(f"instruments[{n}].id must be a NAME (no '.')")
        for kind, field, ids in (
            ("instrument", "instruments", [i.id for i in self.instruments]),
            ("bus", "buses", [b.id for b in self.buses]),
            ("track", "tracks", [t.id for t in self.tracks]),
        ):
            _check_unique(kind, field, ids)
        for n, b in enumerate(self.buses):
            _check_unique("effect", f"buses[{n}].effects", [e.id for e in b.effects])

    def _check_tempo_order(self) -> None:
        """#107 item 3: `start_time` must increase with `start_beat` (MUSIC_IR_SPEC "Tempo
        map"). Segments are taken as `TempoReader` takes them: ordered by `start_beat`, and of
        several sharing a `start_beat` only the last in the list counts. The message names
        the two places and the rule, not their values (#217)."""
        order = sorted(range(len(self.tempo)), key=lambda n: self.tempo[n].start_beat)
        kept = [
            n
            for k, n in enumerate(order)
            if k + 1 == len(order)
            or self.tempo[order[k + 1]].start_beat != self.tempo[n].start_beat
        ]
        for i, j in zip(kept, kept[1:], strict=False):
            if not self.tempo[j].start_time > self.tempo[i].start_time:
                raise ValueError(
                    f"tempo[{j}].start_time must be after tempo[{i}].start_time: start_time "
                    "must increase with start_beat"
                )

    def _check_spatial(self, where: str, t: Track) -> None:
        ctrl = {c.target: c for c in t.controls if c.device is None}
        if self.speakers is None:
            for target in sorted(LAYOUT_TARGETS & set(ctrl)):
                raise ValueError(f"{where}: '{target}' needs a speaker layout")
        elif "pan" in ctrl:
            raise ValueError(f"{where}: 'pan' is not used with a speaker layout; use azimuth")
        for target, lo, hi in (("elevation", -90.0, 90.0), ("distance", 0.0, MAX_DISTANCE_M)):
            c = ctrl.get(target)
            if c is not None and not all(lo <= v <= hi for _, v in c.points):
                raise ValueError(f"{where}: {target} values must be in [{lo:g}, {hi:g}]")

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)

    @classmethod
    def from_json(cls, data: str) -> MusicIR:
        return cls.model_validate_json(data)

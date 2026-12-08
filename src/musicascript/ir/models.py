"""Music IR: the engine-neutral intermediate representation.

Design rules (see docs/MUSIC_IR_SPEC.md):
- All times are absolute seconds. The original musical time is kept in `source` for traceability.
- Pitch is stored as frequency in Hz plus an optional label. MIDI numbers are *derived* at export.
- Notes, synthesis gestures, audio-file events and continuous control curves are peers.
- Space is a peer of time: `MusicIR.speakers` declares the loudspeaker layout and the track
  controls `azimuth` / `elevation` / `distance` are the source's spatial trajectory (0.3.0).
- Form is recorded next to time: `MusicIR.form` lists the played section instances (0.4.0),
  and a note may carry an open map of named per-note parameters (`NoteEvent.params`, 0.4.0).
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "0.4.0"

ParamValue = float | str | list[float]


class _Strict(BaseModel):
    # allow_inf_nan=False: NaN/Inf would serialise to JSON `null` and the document could not
    # be loaded again, so every IR float must be finite.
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
    # 0.4.0: named per-note parameters from the source (articulation, dynamics, ...). They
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


class AudioEvent(_Strict):
    """Playback of an audio asset referenced by registry id (never a filesystem path)."""

    kind: Literal["audio"] = "audio"
    start: float = Field(ge=0)
    dur: float = Field(gt=0)
    asset: str
    offset: float = Field(default=0.0, ge=0)
    rate: float = Field(default=1.0, gt=0)
    velocity: float = Field(default=0.8, ge=0, le=1)
    source: SourceRef = SourceRef()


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

    id: str
    kind: str
    params: dict[str, ParamValue] = {}


class Bus(_Strict):
    id: str
    effects: list[DeviceDef] = []
    gain_db: float = 0.0
    controls: list[ControlCurve] = []  # 0.2.0: effect-parameter curves (device = effect id)

    @model_validator(mode="after")
    def _control_refs(self) -> Bus:
        fx_ids = {e.id for e in self.effects}
        keys = [(c.device, c.target) for c in self.controls]
        if len(keys) != len(set(keys)):
            raise ValueError(f"bus {self.id}: duplicate (device, target) controls")
        for c in self.controls:
            if c.device is None or c.device not in fx_ids:
                raise ValueError(
                    f"bus {self.id}: control '{c.target}' must name one of its effects "
                    f"in 'device' (got {c.device!r})"
                )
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
            raise ValueError(f"speaker layout {self.name}: two speakers share a direction")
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
        raise ValueError(f"unknown speaker layout {name!r} (known: {', '.join(SPEAKER_PRESETS)})")
    return SpeakerLayout(name=name, speakers=[Speaker(azimuth=a) for a in SPEAKER_PRESETS[name]])


class SectionSpan(_Strict):
    """One played instance of a source `section`, in form order (0.4.0).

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
            raise ValueError(f"section {self.name}: end must be after start")
        return self


class Track(_Strict):
    id: str
    instrument: str
    bus: str | None = None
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


class MusicIR(_Strict):
    schema_version: str = SCHEMA_VERSION
    title: str
    seed: int = 0
    duration: float = Field(gt=0, le=3600)
    channels: int = Field(default=2, ge=1, le=16)
    meter: tuple[int, int] | None = None
    tempo: list[TempoSegment]
    tuning: Tuning
    instruments: list[DeviceDef]
    buses: list[Bus] = []
    tracks: list[Track]
    speakers: SpeakerLayout | None = None  # 0.3.0: null = legacy pan / equal-ring panning
    form: list[SectionSpan] = []  # 0.4.0: section instances in time order (empty = no form)
    meta: dict[str, ParamValue] = {}
    provenance: Provenance

    @model_validator(mode="after")
    def _refs(self) -> MusicIR:
        inst = {i.id for i in self.instruments}
        buses = {b.id for b in self.buses}
        for t in self.tracks:
            if t.instrument not in inst:
                raise ValueError(f"track {t.id}: unknown instrument {t.instrument}")
            if t.bus is not None and t.bus not in buses:
                raise ValueError(f"track {t.id}: unknown bus {t.bus}")
            if len({control_key(c) for c in t.controls}) != len(t.controls):
                raise ValueError(f"track {t.id}: duplicate control targets")
            for c in t.controls:
                if c.device is not None and c.device != t.instrument:
                    raise ValueError(
                        f"track {t.id}: control '{c.target}' device must be null or "
                        f"the track's instrument '{t.instrument}'"
                    )
            self._check_spatial(t)
        for prev, cur in zip(self.form, self.form[1:], strict=False):
            if cur.start < prev.end - 1e-9:
                raise ValueError(f"form: section {cur.name} starts before section {prev.name} ends")
        if self.speakers is not None and len(self.speakers.speakers) != self.channels:
            raise ValueError(
                f"speaker layout {self.speakers.name} has {len(self.speakers.speakers)} "
                f"speakers but channels is {self.channels}"
            )
        return self

    def _check_spatial(self, t: Track) -> None:
        ctrl = {c.target: c for c in t.controls if c.device is None}
        if self.speakers is None:
            for target in sorted(LAYOUT_TARGETS & set(ctrl)):
                raise ValueError(f"track {t.id}: '{target}' needs a speaker layout")
        elif "pan" in ctrl:
            raise ValueError(f"track {t.id}: 'pan' is not used with a speaker layout; use azimuth")
        for target, lo, hi in (("elevation", -90.0, 90.0), ("distance", 0.0, MAX_DISTANCE_M)):
            c = ctrl.get(target)
            if c is not None and not all(lo <= v <= hi for _, v in c.points):
                raise ValueError(f"track {t.id}: {target} values must be in [{lo:g}, {hi:g}]")

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)

    @classmethod
    def from_json(cls, data: str) -> MusicIR:
        return cls.model_validate_json(data)

"""Value types shared by the Ableton plan, backends and runner (ADR-0004)."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Literal

DEFAULT_TEST_SET_NAME = "MusicaScript-Test.als"
SENTINEL_TRACK_NAME = "__MUSICASCRIPT_TEST_SET__"
DEFAULT_PORT = 9201
TrackKind = Literal["midi", "audio", "return"]

# Printed by every `musica ableton` command and recorded in every apply report.
MANUAL_STEPS = (
    "Render/export audio is manual: use File > Export Audio/Video in Live "
    "(the Live Object Model has no export).",
    "Saving the Set is manual: use File > Save in Live (the Live Object Model has no save).",
)


class AbletonError(Exception):
    """Base class of every Ableton adapter error."""


class BridgeError(AbletonError):
    """The bridge refused or failed a command, or could not be reached."""

    def __init__(self, message: str, code: str = "bridge_error") -> None:
        super().__init__(message)
        self.code = code


class AuthError(BridgeError):
    """Missing, unreadable or wrong session token."""


class NotTestSetError(BridgeError):
    """The open Set is not the configured MusicaScript test Set: nothing was written."""


class UnsupportedError(BridgeError):
    """The connected Live / bridge does not offer this capability."""


@dataclass(frozen=True)
class TestSetMarker:
    """What identifies the dedicated test Set (both must match, ADR-0004 "Test Set guard")."""

    __test__ = False  # not a pytest test class

    file_name: str = DEFAULT_TEST_SET_NAME
    sentinel_track: str = SENTINEL_TRACK_NAME


@dataclass(frozen=True)
class Capabilities:
    """What the connected backend can do. Probed by the bridge, never assumed."""

    create_midi_track: bool = False
    create_audio_track: bool = False
    set_tempo: bool = False
    set_signature: bool = False
    undo: bool = False
    create_midi_clip: bool = False
    insert_device: bool = False
    set_output_routing: bool = False
    create_audio_clip: bool = False
    write_automation: bool = False
    tuning_system: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Capabilities:
        """Known keys only, each true only if the value is exactly `True`."""
        return cls(**{f.name: data.get(f.name) is True for f in fields(cls)})

    @classmethod
    def all(cls) -> Capabilities:
        return cls(**{f.name: True for f in fields(cls)})

    def to_dict(self) -> dict[str, bool]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True)
class LiveInfo:
    live_version: str | None
    protocol: int
    test_set_ok: bool
    test_set_reason: str
    file_name: str | None


@dataclass(frozen=True)
class TrackRef:
    index: int
    name: str

    def to_wire(self) -> dict[str, Any]:
        return {"index": self.index, "name": self.name}


@dataclass(frozen=True)
class DeviceRef:
    track: TrackRef
    index: int
    name: str

    def to_wire(self) -> dict[str, Any]:
        return {"track": self.track.to_wire(), "index": self.index, "name": self.name}


@dataclass(frozen=True)
class ClipRef:
    track: TrackRef
    start_beat: float
    length_beats: float
    note_count: int | None = None


@dataclass(frozen=True)
class DeviceSpec:
    """A native Live device by its browser name, e.g. `Operator`."""

    name: str


@dataclass(frozen=True)
class ParamInfo:
    index: int
    name: str
    value: float
    min: float
    max: float
    is_quantized: bool = False


@dataclass(frozen=True)
class ParamTarget:
    device: DeviceRef
    name: str


@dataclass(frozen=True)
class LiveNote:
    """One MIDI note in clip time (beats from the clip start)."""

    pitch: int
    start_beat: float
    duration_beats: float
    velocity: int

    def to_wire(self) -> dict[str, Any]:
        return {
            "pitch": self.pitch,
            "start": self.start_beat,
            "duration": self.duration_beats,
            "velocity": self.velocity,
        }


@dataclass(frozen=True)
class Degradation:
    """Something the IR asks for that is not done in Live, with the reason. Never silent."""

    feature: str
    detail: str
    track: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"track": self.track, "feature": self.feature, "detail": self.detail}


@dataclass(frozen=True)
class PlannedClip:
    start_beat: float
    length_beats: float
    notes: tuple[LiveNote, ...]


@dataclass(frozen=True)
class PlannedTrack:
    ir_track: str
    name: str
    kind: TrackKind
    device: DeviceSpec | None = None
    params: tuple[tuple[str, float], ...] = ()
    clips: tuple[PlannedClip, ...] = ()
    output_routing: str | None = None


@dataclass(frozen=True)
class LivePlan:
    tempo_bpm: float | None
    signature: tuple[int, int] | None
    tracks: tuple[PlannedTrack, ...]
    degradations: tuple[Degradation, ...] = field(default=())
    warnings: tuple[str, ...] = field(default=())

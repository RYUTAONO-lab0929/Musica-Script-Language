"""MusicaScript abstract syntax tree.

All nodes are immutable dataclasses. `span` is (line, column) of the node's first token
so that diagnostics can point back into the source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Union

Span = tuple[int, int]


@dataclass(frozen=True)
class Quantity:
    value: float
    unit: str  # normalised: ms s b hz db st c %
    span: Span = (0, 0)


@dataclass(frozen=True)
class Number:
    value: float
    span: Span = (0, 0)


@dataclass(frozen=True)
class String:
    value: str
    span: Span = (0, 0)


@dataclass(frozen=True)
class NotePitch:
    name: str  # e.g. "C#4"
    cents: float = 0.0
    span: Span = (0, 0)


@dataclass(frozen=True)
class HzPitch:
    hz: float
    span: Span = (0, 0)


@dataclass(frozen=True)
class DegreePitch:
    """Scale degree of the active tuning, counted from its tonic (0-based)."""

    degree: int
    cents: float = 0.0
    span: Span = (0, 0)


Pitch = Union[NotePitch, HzPitch, DegreePitch]


@dataclass(frozen=True)
class ListValue:
    items: tuple[Value, ...]
    span: Span = (0, 0)


@dataclass(frozen=True)
class NameRef:
    name: str
    span: Span = (0, 0)


Value = Union[Quantity, Number, String, NotePitch, ListValue, NameRef, "Seq", "Call"]


@dataclass(frozen=True)
class Arg:
    name: str | None
    value: Value
    span: Span = (0, 0)


@dataclass(frozen=True)
class Call:
    func: str
    args: tuple[Arg, ...]
    span: Span = (0, 0)


# ---- sequence items ----
@dataclass(frozen=True)
class NoteItem:
    pitch: Pitch
    dur: Quantity
    span: Span = (0, 0)


@dataclass(frozen=True)
class RestItem:
    dur: Quantity
    span: Span = (0, 0)


@dataclass(frozen=True)
class ChordItem:
    pitches: tuple[Pitch, ...]
    dur: Quantity
    span: Span = (0, 0)


SeqItem = Union[NoteItem, RestItem, ChordItem, Call, NameRef]


@dataclass(frozen=True)
class Seq:
    items: tuple[SeqItem, ...]
    span: Span = (0, 0)


@dataclass(frozen=True)
class Tone:
    dur: Quantity
    pitch: Pitch | None = None
    span: Span = (0, 0)


Expr = Union[Seq, ChordItem, Tone, Call, NameRef]


@dataclass(frozen=True)
class Event:
    expr: Expr
    velocity: float | None = None
    span: Span = (0, 0)


@dataclass(frozen=True)
class AtStmt:
    time: Quantity
    event: Event
    span: Span = (0, 0)


@dataclass(frozen=True)
class RepeatStmt:
    count: int
    every: Quantity
    start: Quantity
    event: Event
    span: Span = (0, 0)


@dataclass(frozen=True)
class CurvePoint:
    time: Quantity
    value: Quantity | Number
    span: Span = (0, 0)


@dataclass(frozen=True)
class Curve:
    points: tuple[CurvePoint, ...]
    interp: str = "linear"
    span: Span = (0, 0)


@dataclass(frozen=True)
class ControlStmt:
    target: str
    value: Curve | Value
    span: Span = (0, 0)


PartItem = Union[AtStmt, RepeatStmt, ControlStmt]


@dataclass(frozen=True)
class PartDecl:
    name: str
    instrument: str
    route: str | None
    items: tuple[PartItem, ...]
    span: Span = (0, 0)


@dataclass(frozen=True)
class InstrumentDecl:
    name: str
    call: Call
    span: Span = (0, 0)


@dataclass(frozen=True)
class BusDecl:
    name: str
    chain: tuple[Call, ...]
    span: Span = (0, 0)
    # `<effect>.<param>: ...` statements in the optional `{ }` body (target keeps the dot)
    controls: tuple[ControlStmt, ...] = ()


@dataclass(frozen=True)
class LetDecl:
    name: str
    expr: Expr
    span: Span = (0, 0)


@dataclass(frozen=True)
class SpeakersDecl:
    name: str
    span: Span = (0, 0)


@dataclass(frozen=True)
class TempoDecl:
    bpm: float
    to_bpm: float | None = None
    over: Quantity | None = None
    span: Span = (0, 0)


@dataclass(frozen=True)
class Piece:
    title: str
    meta: dict[str, Value] = field(default_factory=dict)
    tempo: TempoDecl | None = None
    meter: tuple[int, int] | None = None
    tuning: Call | None = None
    length: Quantity | None = None
    channels: int = 2
    speakers: SpeakersDecl | None = None  # named speaker layout (IR SpeakerLayout preset)
    lets: tuple[LetDecl, ...] = ()
    instruments: tuple[InstrumentDecl, ...] = ()
    buses: tuple[BusDecl, ...] = ()
    parts: tuple[PartDecl, ...] = ()
    span: Span = (0, 0)

"""Standard library: the typed signatures of built-in devices and functions.

This is the *contract* between the language and every runtime. The compiler type-checks
against it; each runtime must implement every kind listed here (enforced by tests).
Plugin devices (`plugin.*`) are typed by the local Asset Registry instead, from parameter
names reported by the real plugin.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ParamType = Literal["time", "hz", "db", "num", "str", "list", "pitch"]


@dataclass(frozen=True)
class Param:
    type: ParamType
    default: float | str | list[float] | None
    min: float | None = None
    max: float | None = None
    choices: tuple[str, ...] = ()
    doc: str = ""
    # True: a control curve on this parameter acts continuously while sound is playing
    # (every runtime must honour it; see LANGUAGE_SPEC "Controls" for evaluation rates).
    # False: instrument params are sampled at note onset; effect params cannot be controlled.
    continuous: bool = False


_ENV = {
    "attack": Param("time", 0.01, 0.0, 30.0, doc="seconds"),
    "release": Param("time", 0.3, 0.0, 60.0, doc="seconds"),
}

DEVICES: dict[str, dict[str, Param]] = {
    "synth.sine": {**_ENV},
    "synth.additive": {
        **_ENV,
        "partials": Param("list", [1.0, 0.5, 0.33, 0.25], doc="amplitude of harmonic n"),
        "inharmonicity": Param("num", 0.0, 0.0, 0.1, doc="stretch partial n by n*sqrt(1+B n^2)"),
        "decay": Param("time", 0.0, 0.0, 60.0, doc="exp decay time; 0 = sustain"),
    },
    "synth.subtractive": {
        **_ENV,
        "wave": Param("str", "saw", choices=("saw", "square", "triangle")),
        "cutoff": Param("hz", 2000.0, 20.0, 20000.0, continuous=True),
        "resonance": Param("num", 0.2, 0.0, 0.95, continuous=True),
    },
    "synth.fm": {
        **_ENV,
        "ratio": Param("num", 2.0, 0.01, 32.0, continuous=True),
        "index": Param("num", 2.0, 0.0, 50.0, continuous=True),
        "index_decay": Param("time", 0.0, 0.0, 30.0, doc="0 = constant index"),
    },
    "synth.noise": {
        **_ENV,
        "color": Param("str", "white", choices=("white", "pink", "brown")),
        "cutoff": Param("hz", 20000.0, 20.0, 20000.0, continuous=True),
    },
    "synth.granular": {
        **_ENV,
        "source": Param("str", "sine", doc="'sine', 'noise', or an asset id"),
        "grain": Param("time", 0.06, 0.002, 1.0, continuous=True),
        "density": Param("num", 40.0, 0.5, 2000.0, doc="grains per second", continuous=True),
        "jitter": Param("num", 0.3, 0.0, 1.0, doc="pitch/time randomisation", continuous=True),
        "spread": Param("num", 0.5, 0.0, 1.0, doc="stereo spread", continuous=True),
    },
    "synth.pluck": {
        **_ENV,
        "decay": Param("time", 2.0, 0.05, 30.0),
        "brightness": Param("num", 0.5, 0.0, 1.0),
    },
    "sampler": {
        **_ENV,
        "asset": Param("str", None, doc="asset id from the registry"),
        "root": Param("hz", 261.6256, 8.0, 12000.0, doc="pitch of the unshifted sample"),
    },
    # ---- effects ----
    "fx.reverb": {
        "size": Param("num", 0.6, 0.0, 1.0, continuous=True),
        "damp": Param("num", 0.4, 0.0, 1.0, continuous=True),
        "mix": Param("num", 0.3, 0.0, 1.0, continuous=True),
    },
    "fx.delay": {
        "time": Param("time", 0.375, 0.001, 4.0),
        "feedback": Param("num", 0.35, 0.0, 0.95, continuous=True),
        "mix": Param("num", 0.3, 0.0, 1.0, continuous=True),
    },
    "fx.gain": {"level": Param("db", 0.0, -96.0, 24.0, continuous=True)},
    "fx.lowpass": {"cutoff": Param("hz", 4000.0, 20.0, 20000.0, continuous=True)},
    "fx.highpass": {"cutoff": Param("hz", 80.0, 20.0, 20000.0, continuous=True)},
    "fx.saturate": {
        "drive": Param("db", 6.0, 0.0, 36.0, continuous=True),
        "mix": Param("num", 1.0, 0.0, 1.0, continuous=True),
    },
}

INSTRUMENT_KINDS = {k for k in DEVICES if not k.startswith("fx.")}
EFFECT_KINDS = {k for k in DEVICES if k.startswith("fx.")}

# Track-level control targets available on every part, besides instrument params.
TRACK_CONTROLS: dict[str, Param] = {
    "gain": Param("db", 0.0, -120.0, 12.0),
    "pan": Param("num", 0.0, -1.0, 1.0),
    "azimuth": Param("num", 0.0, -360.0, 360.0, doc="degrees, 0 = front, counter-clockwise"),
    # need `speakers <layout>`; elevation is carried in the IR (horizontal layouts ignore it)
    "elevation": Param("num", 0.0, -90.0, 90.0, doc="degrees above the horizontal plane"),
    "distance": Param("num", 1.0, 0.0, 1000.0, doc="metres; inverse-distance law beyond 1 m"),
}

# Pure sequence transforms (tuning-neutral: operate on frequency and duration).
FUNCTIONS = {
    "transpose": "transpose(seq, interval: st|c) -> seq",
    "retrograde": "retrograde(seq) -> seq",
    "invert": "invert(seq, axis: pitch) -> seq",
    "augment": "augment(seq, factor: num) -> seq",
    "concat": "concat(seq, seq, ...) -> seq",
    "loop": "loop(seq, times: num) -> seq",
}

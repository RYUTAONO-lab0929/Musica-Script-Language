"""Plugin runtime contracts: specs, parameter info, backend protocol and errors.

Nothing here imports a plugin host library. Host backends live in `hosts/` and are imported
lazily, only when a plugin is actually loaded (see `executor.py`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

import numpy as np

Role = Literal["instrument", "effect"]
PluginFormat = Literal["au", "vst3"]

# Automation is sampled on a fixed control grid: value[i] applies from frame i * CONTROL_STEP.
CONTROL_STEP = 64


class PluginError(RuntimeError):
    """Base class for plugin runtime failures. Messages never contain filesystem paths."""


class PluginUnavailableError(PluginError):
    """The plugin (or its host backend) cannot be loaded on this machine."""


class PluginTimeoutError(PluginUnavailableError):
    """Loading or rendering exceeded the wall-clock limit (the worker process was killed)."""


class ConfinementUnavailableError(PluginUnavailableError):
    """Write confinement (macOS `sandbox-exec`) is missing or does not work, so no plugin job
    is started: plugins never run unconfined where confinement is expected (ADR-0005)."""


class PluginParamError(PluginError):
    """IR parameters do not match the parameters the real plugin reported (never invented)."""


@dataclass(frozen=True)
class PluginSpec:
    """How to load one plugin. Local only: `path` never leaves this process tree."""

    asset_id: str
    format: PluginFormat
    name: str
    component: str | None = None  # AU component name or VST3 sub-plugin name
    path: str | None = None  # VST3 bundle path (local registry only)
    au_description: tuple[int, int, int] | None = None  # (type, subtype, manufacturer)


@dataclass(frozen=True)
class ParamInfo:
    """One parameter exactly as the plugin reported it at runtime."""

    key: str  # MusicaScript-facing identifier, derived from `name`
    name: str  # display name reported by the plugin
    identifier: str  # host-level address/id reported by the plugin
    min: float
    max: float
    default: float
    unit: str | None = None
    writable: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "name": self.name,
            "identifier": self.identifier,
            "min": self.min,
            "max": self.max,
            "default": self.default,
            "unit": self.unit,
            "writable": self.writable,
        }


@dataclass(frozen=True)
class MidiMessage:
    """Internal transport to a plugin instrument (MIDI is never part of the IR)."""

    frame: int
    data: bytes


@dataclass
class Binding:
    """IR parameters bound to plugin identifiers: static values and sampled automation."""

    values: dict[str, float] = field(default_factory=dict)
    automation: dict[str, np.ndarray] = field(default_factory=dict)  # identifier -> grid values
    automated_keys: list[str] = field(default_factory=list)


class LoadedPlugin(Protocol):
    def parameters(self) -> list[ParamInfo]: ...

    def render_instrument(
        self, midi: list[MidiMessage], binding: Binding, sr: int, n: int
    ) -> np.ndarray:
        """Return (n, 2) float audio."""
        ...

    def process_effect(self, audio: np.ndarray, binding: Binding, sr: int) -> np.ndarray:
        """`audio` is (n, 2); return (n, 2)."""
        ...

    def close(self) -> None: ...


class PluginBackend(Protocol):
    name: str

    def load(self, spec: PluginSpec, sr: int) -> LoadedPlugin: ...

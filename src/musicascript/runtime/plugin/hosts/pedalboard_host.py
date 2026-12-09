"""VST3 host on Spotify's pedalboard (GPL-3.0). Optional extra `musicascript[plugins]`.

This module is imported only by the plugin worker process when a VST3 plugin is requested;
no core module imports it (ADR-0005). Not exercised against a real VST3 in CI.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np

from ..base import (
    Binding,
    MidiMessage,
    ParamInfo,
    PluginParamError,
    PluginSpec,
    PluginUnavailableError,
)
from ..params import unique_keys

LOAD_TIMEOUT_S = 20.0
CHUNK = 512
# pedalboard lists the sub-plugins of a multi-plugin bundle as quoted lines after a tab.
_SUBPLUGIN_RE = re.compile(r'^\t"([^"\n]{1,200})"$', re.MULTILINE)


def _import() -> Any:
    try:
        import pedalboard
    except ImportError as e:
        raise PluginUnavailableError(
            "the VST3 host needs pedalboard (GPL-3.0): install `musicascript[plugins]`"
        ) from e
    return pedalboard


def _stereo(y: np.ndarray) -> np.ndarray:
    """(channels, frames) -> exactly two channels."""
    return np.vstack([y, y]) if y.shape[0] == 1 else y[:2]


class PedalboardBackend:
    name = "pedalboard"

    def load(self, spec: PluginSpec, sr: int) -> PedalboardPlugin:
        if spec.format != "vst3" or not spec.path:
            raise PluginUnavailableError(f"{spec.asset_id}: the pedalboard host loads VST3 only")
        pb = _import()
        try:
            plugin = pb.load_plugin(
                spec.path, plugin_name=spec.component, initialization_timeout=LOAD_TIMEOUT_S
            )
        except Exception as e:  # vendor code: any failure means "unavailable"
            names = _SUBPLUGIN_RE.findall(str(e)) if isinstance(e, ValueError) else []
            if names:  # names only: the original message also holds the bundle path
                listed = ", ".join(f'"{n}"' for n in names)
                raise PluginUnavailableError(
                    f"{spec.asset_id}: the VST3 bundle holds several plugins; set "
                    f"component to one of {listed}"
                ) from e
            raise PluginUnavailableError(
                f"{spec.asset_id}: VST3 could not be loaded ({type(e).__name__})"
            ) from e
        return PedalboardPlugin(plugin)


class PedalboardPlugin:
    automation_step = CHUNK  # parameter changes land on 512-frame chunk boundaries

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self._numeric: list[tuple[str, Any]] = []
        for key, p in dict(plugin.parameters).items():
            if isinstance(getattr(plugin, key, None), int | float) and not isinstance(
                getattr(plugin, key, None), bool
            ):
                self._numeric.append((key, p))

    def parameters(self) -> list[ParamInfo]:
        names = [str(getattr(p, "name", key)) for key, p in self._numeric]
        out = []
        for (ident, p), key, nm in zip(self._numeric, unique_keys(names), names, strict=True):
            rng = getattr(p, "range", None)
            if rng:
                lo, hi = rng[0], rng[1]
            else:
                lo, hi = getattr(p, "min_value", None), getattr(p, "max_value", None)
            if lo is None or hi is None:
                continue  # no range reported: not exposed (never guessed)
            units = getattr(p, "units", None) or getattr(p, "label", None)
            out.append(
                ParamInfo(
                    key=key,
                    name=nm,
                    identifier=ident,
                    min=float(lo),
                    max=float(hi),
                    default=float(getattr(self.plugin, ident)),
                    unit=str(units) if units else None,
                )
            )
        return out

    def _set(self, ident: str, v: float) -> None:
        try:
            setattr(self.plugin, ident, float(v))
        except (ValueError, TypeError, AttributeError) as e:
            raise PluginParamError(f"the plugin rejected {v:g} for parameter {ident}") from e

    def _chunks(self, n: int, b: Binding) -> list[tuple[int, int]]:
        step = CHUNK if b.automation else n
        return [(s, min(n, s + step)) for s in range(0, n, max(1, step))]

    def _automate(self, b: Binding, frame: int) -> None:
        from ..base import CONTROL_STEP

        g = frame // CONTROL_STEP
        for ident, vals in b.automation.items():
            self._set(ident, float(vals[min(g, len(vals) - 1)]))

    def render_instrument(
        self, midi: list[MidiMessage], binding: Binding, sr: int, n: int
    ) -> np.ndarray:
        for ident, v in binding.values.items():
            self._set(ident, v)
        out = np.zeros((n, 2))
        for i, (s, e) in enumerate(self._chunks(n, binding)):
            self._automate(binding, s)
            msgs = [(m.data, (m.frame - s) / sr) for m in midi if s <= m.frame < e]
            y = self.plugin(msgs, duration=(e - s) / sr, sample_rate=sr, num_channels=2,
                            buffer_size=CHUNK, reset=(i == 0))  # fmt: skip
            y = _stereo(np.asarray(y, dtype=np.float64))
            out[s : s + min(e - s, y.shape[1]), :] = y[:2, : e - s].T
        return out

    def process_effect(self, audio: np.ndarray, binding: Binding, sr: int) -> np.ndarray:
        for ident, v in binding.values.items():
            self._set(ident, v)
        n = len(audio)
        out = np.zeros((n, 2))
        for i, (s, e) in enumerate(self._chunks(n, binding)):
            self._automate(binding, s)
            y = self.plugin.process(
                audio[s:e].T.astype(np.float32), sr, buffer_size=CHUNK, reset=(i == 0)
            )
            y = _stereo(np.asarray(y, dtype=np.float64))
            m = min(e - s, y.shape[1])
            out[s : s + m, :] = y[:2, :m].T
        return out

    def close(self) -> None:
        self.plugin = None

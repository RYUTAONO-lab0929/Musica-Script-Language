"""Fake plugin host backends for CI-safe plugin runtime tests (no real plugins)."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import numpy as np

from musicascript.runtime.plugin.base import (
    CONTROL_STEP,
    Binding,
    MidiMessage,
    ParamInfo,
    PluginSpec,
    PluginUnavailableError,
)


class FakePlugin:
    """Instrument: a sine per note-on (key -> 12-EDO Hz, pitch bend honoured), scaled by
    'Level' (automatable). Effect: multiplies by 'Output Gain'."""

    automation_step = CONTROL_STEP

    def __init__(self, spec: PluginSpec) -> None:
        self.spec = spec

    def parameters(self) -> list[ParamInfo]:
        if self.spec.component and self.spec.component.endswith("Inst"):
            return [ParamInfo("level", "Level", "0", 0.0, 1.0, 0.5)]
        return [
            ParamInfo("output_gain", "Output Gain", "7", 0.0, 2.0, 1.0),
            ParamInfo("meter", "Meter", "8", 0.0, 1.0, 0.0, writable=False),
        ]

    def render_instrument(
        self, midi: list[MidiMessage], binding: Binding, sr: int, n: int
    ) -> np.ndarray:
        out = np.zeros(n)
        bend = dict.fromkeys(range(16), 0.0)
        on: dict[tuple[int, int], tuple[int, float, float]] = {}

        def note(start: int, end: int, f: float, v: float) -> None:
            t = np.arange(end - start) / sr
            out[start:end] += 0.3 * v * np.sin(2 * np.pi * f * t)

        for m in midi:
            st, ch = m.data[0] & 0xF0, m.data[0] & 0x0F
            if st == 0xE0:
                bend[ch] = ((m.data[2] << 7 | m.data[1]) - 8192) / 8192 * 2.0
            elif st == 0x90:
                f = 440.0 * 2 ** ((m.data[1] + bend[ch] - 69) / 12)
                on[(ch, m.data[1])] = (m.frame, f, m.data[2] / 127)
            elif st == 0x80 and (ch, m.data[1]) in on:
                s, f, v = on.pop((ch, m.data[1]))
                note(s, m.frame, f, v)
        for s, f, v in on.values():
            note(s, n, f, v)
        level = np.full(n, binding.values.get("0", 0.5))
        if "0" in binding.automation:
            level = np.repeat(binding.automation["0"], CONTROL_STEP)[:n]
        return np.stack([out * level] * 2, axis=1)

    def process_effect(self, audio: np.ndarray, binding: Binding, sr: int) -> np.ndarray:
        return audio * binding.values.get("7", 1.0)

    def close(self) -> None:
        pass


class FakeBackend:
    name = "fake"

    def load(self, spec: PluginSpec, sr: int) -> FakePlugin:
        return FakePlugin(spec)


class UnavailableBackend:
    name = "unavailable"

    def load(self, spec: PluginSpec, sr: int) -> FakePlugin:
        raise PluginUnavailableError(f"{spec.asset_id}: needs authorization (fake)")


class HangBackend:
    name = "hang"

    def load(self, spec: PluginSpec, sr: int) -> FakePlugin:
        time.sleep(60)
        raise AssertionError("unreachable")


class CrashBackend:
    name = "crash"

    def load(self, spec: PluginSpec, sr: int) -> FakePlugin:
        os._exit(3)


class WriterBackend:
    """Tries to write outside its job directory (path passed as the spec name)."""

    name = "writer"

    def load(self, spec: PluginSpec, sr: int) -> FakePlugin:
        try:
            Path(spec.name).write_text("escaped")
        except OSError:
            pass
        (Path.home() / "plugin-settings.txt").write_text("stays in the job dir")
        return FakePlugin(spec)


class SpawnHangBackend:
    """Starts a helper process (pid written to the path in the spec name), then hangs."""

    name = "spawnhang"

    def load(self, spec: PluginSpec, sr: int) -> FakePlugin:
        helper = subprocess.Popen(["/bin/sleep", "120"])
        Path(spec.name).write_text(str(helper.pid))
        time.sleep(120)
        raise AssertionError("unreachable")

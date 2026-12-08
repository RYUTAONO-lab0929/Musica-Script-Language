"""AU host on AVAudioEngine offline manual rendering (PyObjC, MIT). macOS only.

Loaded only inside the plugin worker process. No plugin UI is ever opened.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import numpy as np

from ..base import (
    CONTROL_STEP,
    Binding,
    MidiMessage,
    ParamInfo,
    PluginParamError,
    PluginSpec,
    PluginUnavailableError,
)
from ..params import unique_keys

INSTANTIATE_TIMEOUT_S = 20.0
LOAD_IN_PROCESS = 2  # kAudioComponentInstantiation_LoadInProcess (AudioToolbox SDK constant)
MAX_FRAMES = 4096
_WRITABLE = 1 << 31

# AudioUnitParameterUnit values from Apple's AudioToolbox headers (SDK constants).
_UNITS = {
    0: "generic", 1: "indexed", 2: "boolean", 3: "percent", 4: "seconds", 5: "samples",
    6: "phase", 7: "rate", 8: "hz", 9: "cents", 10: "semitones", 11: "midi_note",
    12: "midi_cc", 13: "db", 14: "linear_gain", 15: "degrees", 16: "crossfade",
    17: "fader", 18: "pan", 19: "meters", 20: "abs_cents", 21: "octaves", 22: "bpm",
    23: "beats", 24: "ms", 25: "ratio", 26: "custom",
}  # fmt: skip


def _nserror(err: Any) -> str:
    """Domain and code only: NSError descriptions can contain local paths."""
    if err is None:
        return "unknown error"
    try:
        return f"{err.domain()} {int(err.code())}"
    except Exception:
        return "unknown error"


def _import() -> Any:
    try:
        import AVFoundation as AV
        from Foundation import NSDate, NSRunLoop
    except ImportError as e:
        raise PluginUnavailableError(
            "the AU host needs PyObjC on macOS: install `musicascript[au]`"
        ) from e
    return AV, NSDate, NSRunLoop


class AVFoundationBackend:
    name = "avfoundation"

    def load(self, spec: PluginSpec, sr: int) -> AVFoundationPlugin:
        if spec.format != "au" or spec.au_description is None:
            raise PluginUnavailableError(f"{spec.asset_id}: the AU host only loads AU plugins")
        AV, NSDate, NSRunLoop = _import()
        box: dict[str, Any] = {}
        done = threading.Event()

        def completion(au: Any, err: Any) -> None:
            box["au"], box["err"] = au, err
            done.set()

        a, b, m = spec.au_description
        # Ask for in-process loading (kAudioComponentInstantiation_LoadInProcess). AUv2 always
        # loads in-process; an AUv3 extension may still be loaded out-of-process, in which
        # case it runs outside the worker's sandbox and process group (see ADR-0005).
        AV.AVAudioUnit.instantiateWithComponentDescription_options_completionHandler_(
            (a, b, m, 0, 0), LOAD_IN_PROCESS, completion
        )
        t0 = time.monotonic()
        while not done.is_set():
            if time.monotonic() - t0 > INSTANTIATE_TIMEOUT_S:
                raise PluginUnavailableError(f"{spec.asset_id}: AU instantiation timed out")
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.01))
        if box.get("au") is None:
            raise PluginUnavailableError(
                f"{spec.asset_id}: AU could not be instantiated ({_nserror(box.get('err'))})"
            )
        return AVFoundationPlugin(AV, box["au"], sr)


class AVFoundationPlugin:
    automation_step = CONTROL_STEP

    def __init__(self, AV: Any, node: Any, sr: int) -> None:
        self.AV = AV
        self.node = node
        self.sr = sr
        tree = node.AUAudioUnit().parameterTree()
        self._params = list(tree.allParameters() or []) if tree is not None else []
        self._by_id = {str(int(p.address())): p for p in self._params}
        au = node.AUAudioUnit()
        in_proc = au.isLoadedInProcess() if hasattr(au, "isLoadedInProcess") else None
        self.host_info = {"au_loaded_in_process": None if in_proc is None else bool(in_proc)}

    def parameters(self) -> list[ParamInfo]:
        names = [str(p.displayName() or p.identifier() or "param") for p in self._params]
        out = []
        for p, key, nm in zip(self._params, unique_keys(names), names, strict=True):
            unit_name = p.unitName()
            out.append(
                ParamInfo(
                    key=key,
                    name=nm,
                    identifier=str(int(p.address())),
                    min=float(p.minValue()),
                    max=float(p.maxValue()),
                    default=float(p.value()),
                    unit=str(unit_name) if unit_name else _UNITS.get(int(p.unit())),
                    writable=bool(int(p.flags()) & _WRITABLE),
                )
            )
        return out

    # ------------------------------------------------------------ rendering
    def _engine(self, with_player: bool) -> tuple[Any, Any, Any]:
        AV = self.AV
        eng = AV.AVAudioEngine.new()
        fmt = AV.AVAudioFormat.alloc().initStandardFormatWithSampleRate_channels_(self.sr, 2)
        eng.attachNode_(self.node)
        player = None
        if with_player:
            player = AV.AVAudioPlayerNode.new()
            eng.attachNode_(player)
            eng.connect_to_format_(player, self.node, fmt)
        eng.connect_to_format_(self.node, eng.mainMixerNode(), fmt)
        ok, err = eng.enableManualRenderingMode_format_maximumFrameCount_error_(
            AV.AVAudioEngineManualRenderingModeOffline, fmt, MAX_FRAMES, None
        )
        if not ok:
            raise PluginUnavailableError(f"offline rendering unavailable ({_nserror(err)})")
        return eng, fmt, player

    def _set(self, ident: str, value: float) -> None:
        try:
            self._by_id[ident].setValue_(float(value))
        except Exception as e:
            raise PluginParamError(f"the plugin rejected a value for parameter {ident}") from e

    def _apply_static(self, b: Binding) -> None:
        for ident, v in b.values.items():
            self._set(ident, v)

    def _run(
        self, eng: Any, n: int, b: Binding, midi: list[MidiMessage], player: Any = None
    ) -> np.ndarray:
        AV = self.AV
        ok, err = eng.startAndReturnError_(None)
        if not ok:
            raise PluginUnavailableError(f"engine failed to start ({_nserror(err)})")
        if player is not None:  # a player node can only start once the engine runs
            player.play()
        buf = AV.AVAudioPCMBuffer.alloc().initWithPCMFormat_frameCapacity_(
            eng.manualRenderingFormat(), MAX_FRAMES
        )
        out = np.zeros((n, 2), dtype=np.float32)
        mi = 0
        pos = 0
        try:
            while pos < n:
                if b.automation and pos % CONTROL_STEP == 0:
                    g = pos // CONTROL_STEP
                    for ident, vals in b.automation.items():
                        self._set(ident, float(vals[min(g, len(vals) - 1)]))
                while mi < len(midi) and midi[mi].frame <= pos:
                    d = midi[mi].data
                    self.node.sendMIDIEvent_data1_data2_(d[0], d[1], d[2])
                    mi += 1
                end = min(n, pos + MAX_FRAMES)
                if b.automation:
                    end = min(end, (pos // CONTROL_STEP + 1) * CONTROL_STEP)
                if mi < len(midi):
                    end = min(end, max(pos + 1, midi[mi].frame))
                status, err = eng.renderOffline_toBuffer_error_(end - pos, buf, None)
                if status != AV.AVAudioEngineManualRenderingStatusSuccess:
                    raise PluginUnavailableError(f"offline render failed (status {status})")
                got = int(buf.frameLength())
                if got <= 0:
                    raise PluginUnavailableError("offline render returned no audio")
                ch = buf.floatChannelData()
                for c in range(2):
                    out[pos : pos + got, c] = np.frombuffer(
                        ch[c].as_buffer(got), dtype=np.float32, count=got
                    )
                pos += got
        finally:
            eng.stop()
        return out

    def render_instrument(
        self, midi: list[MidiMessage], binding: Binding, sr: int, n: int
    ) -> np.ndarray:
        if not hasattr(self.node, "sendMIDIEvent_data1_data2_"):
            raise PluginUnavailableError("this AU is not an instrument")
        eng, _, _ = self._engine(with_player=False)
        self._apply_static(binding)
        return self._run(eng, n, binding, midi)

    def process_effect(self, audio: np.ndarray, binding: Binding, sr: int) -> np.ndarray:
        AV = self.AV
        n = len(audio)
        eng, fmt, player = self._engine(with_player=True)
        self._apply_static(binding)
        inb = AV.AVAudioPCMBuffer.alloc().initWithPCMFormat_frameCapacity_(fmt, max(1, n))
        inb.setFrameLength_(n)
        chans = inb.floatChannelData()
        for c in range(2):
            view: np.ndarray = np.ndarray((n,), dtype=np.float32, buffer=chans[c].as_buffer(n))
            view[:] = audio[:, c]
        player.scheduleBuffer_atTime_options_completionHandler_(inb, None, 0, None)
        return self._run(eng, n, binding, [], player)

    def close(self) -> None:
        self.node = None

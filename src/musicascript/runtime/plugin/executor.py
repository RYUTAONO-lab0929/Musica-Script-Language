"""Run one plugin job (load -> enumerate -> bind -> render) in-process or in a worker process.

The default executor runs every job in a separate *spawned* process with a wall-clock
timeout: vendor plugin code can hang or crash, and only a separate process can be killed.
"""

from __future__ import annotations

import importlib
import os
import pickle
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from musicascript.ir.models import ControlCurve, ParamValue

from .base import (
    ParamInfo,
    PluginBackend,
    PluginError,
    PluginSpec,
    PluginTimeoutError,
    PluginUnavailableError,
    Role,
)
from .midi import NoteSpec, plan_midi
from .params import bind

BACKENDS = {
    "au": "musicascript.runtime.plugin.hosts.avfoundation:AVFoundationBackend",
    "vst3": "musicascript.runtime.plugin.hosts.pedalboard_host:PedalboardBackend",
}


@dataclass
class Job:
    spec: PluginSpec
    role: Role
    device: str  # IR device id, for diagnostics
    params: dict[str, ParamValue]
    curves: list[ControlCurve]
    sr: int
    n: int
    notes: list[NoteSpec] = field(default_factory=list)
    audio: np.ndarray | None = None  # (n, 2) for effects
    enumerate_only: bool = False


@dataclass
class JobResult:
    parameters: list[ParamInfo]
    audio: np.ndarray | None
    backend: str
    automated: list[str] = field(default_factory=list)
    microtonal_notes: int = 0
    stolen_voices: int = 0
    seconds: float = 0.0


def load_backend(ref: str) -> PluginBackend:
    mod, _, attr = ref.partition(":")
    try:
        cls = getattr(importlib.import_module(mod), attr)
    except ImportError as e:
        raise PluginUnavailableError(f"plugin host backend not installed ({e.name})") from e
    backend: PluginBackend = cls()
    return backend


def run_job(job: Job, backend: PluginBackend) -> JobResult:
    t0 = time.monotonic()
    plugin = backend.load(job.spec, job.sr)
    try:
        infos = plugin.parameters()
        if job.enumerate_only:
            return JobResult(infos, None, backend.name, seconds=time.monotonic() - t0)
        b = bind(infos, job.params, job.curves, job.device, job.sr, job.n)
        micro = stolen = 0
        if job.role == "instrument":
            plan = plan_midi(job.notes, job.sr, job.n)
            micro, stolen = plan.microtonal_notes, plan.stolen_voices
            audio = plugin.render_instrument(plan.messages, b, job.sr, job.n)
        else:
            if job.audio is None:
                raise PluginError("effect job without input audio")
            audio = plugin.process_effect(job.audio, b, job.sr)
        audio = np.asarray(audio, dtype=np.float64)
        if audio.shape != (job.n, 2):
            raise PluginError(f"{job.device}: plugin returned audio of shape {audio.shape}")
        if not np.all(np.isfinite(audio)):
            raise PluginError(f"{job.device}: plugin produced NaN/Inf")
        return JobResult(
            infos, audio, backend.name, b.automated_keys, micro, stolen, time.monotonic() - t0
        )
    finally:
        plugin.close()


class Executor(Protocol):
    def run(self, job: Job, timeout: float) -> JobResult: ...


class InProcessExecutor:
    """Runs jobs in this process (tests, or hosts known to be well-behaved). No timeout kill."""

    def __init__(self, backend: PluginBackend) -> None:
        self.backend = backend

    def run(self, job: Job, timeout: float) -> JobResult:
        return run_job(job, self.backend)


def _error(name: str, msg: str) -> PluginError:
    from . import base

    cls = getattr(base, name, None)
    if isinstance(cls, type) and issubclass(cls, PluginError):
        return cls(msg)
    return PluginUnavailableError(msg)


def child_main() -> None:
    """Worker entry point (`python -m musicascript.runtime.plugin.worker`).

    Reads a pickled (job, backend ref) from stdin and writes a pickled result to the
    original stdout. Vendor plugin code gets stderr as its stdout so logging cannot corrupt
    the result stream.
    """
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    job, ref = pickle.load(sys.stdin.buffer)
    try:
        msg: tuple[str, Any] = ("ok", run_job(job, load_backend(ref)))
    except PluginError as e:
        msg = ("err", (type(e).__name__, str(e)))
    except Exception as e:  # vendor code: report the type only, never local details
        msg = ("err", ("PluginUnavailableError", f"{job.device}: host error {type(e).__name__}"))
    pickle.dump(msg, out)
    out.flush()


class SubprocessExecutor:
    """Runs each job in a fresh worker process and kills it on timeout."""

    def __init__(self, backend_ref: str | None = None) -> None:
        self.backend_ref = backend_ref  # override (tests); default: by plugin format

    def run(self, job: Job, timeout: float) -> JobResult:
        ref = self.backend_ref or BACKENDS[job.spec.format]
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
        proc = subprocess.Popen(
            [sys.executable, "-m", "musicascript.runtime.plugin.worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        try:
            raw, _ = proc.communicate(pickle.dumps((job, ref)), timeout=max(0.1, timeout))
        except subprocess.TimeoutExpired as e:
            proc.kill()
            proc.wait()
            raise PluginTimeoutError(
                f"{job.device}: plugin did not finish within {timeout:.0f} s "
                "(it may be waiting for authorization or a dialog); skipped"
            ) from e
        if not raw:
            raise PluginUnavailableError(
                f"{job.device}: plugin host process crashed (exit {proc.returncode})"
            )
        # trusted: produced by our own worker process from our own job
        status, payload = pickle.loads(raw)  # noqa: S301
        if status == "ok":
            result: JobResult = payload
            return result
        raise _error(*payload)

"""Run one plugin job (load -> enumerate -> bind -> render) in-process or in a worker process.

`SubprocessExecutor` (the default) runs every job in a fresh worker process:

- the worker starts with `python -P` (no current directory / script directory on sys.path),
  in a private temporary job directory, with an allow-listed environment whose HOME, TMPDIR
  and XDG_* point into that directory;
- on macOS it runs under `sandbox-exec` with a profile that denies file writes outside the
  job directory and outbound IP networking (see ADR-0005 for exactly what is guaranteed);
- it gets its own process group, which is SIGKILLed on timeout (and after it exits), so
  helper processes cannot outlive it;
- audio goes through float32 `.npy` files in the job directory; results come back as JSON
  (never pickle: the worker runs vendor code and is not trusted by the parent);
- the job directory is deleted afterwards.
"""

from __future__ import annotations

import importlib
import json
import os
import pickle
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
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
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
MAX_RESULT_JSON_BYTES = 16 * 1024 * 1024
ENV_PASSTHROUGH = ("LANG", "LC_ALL", "LC_CTYPE")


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
    audio: np.ndarray | None  # (n, 2) float32
    backend: str
    automated: list[str] = field(default_factory=list)
    midi: dict[str, Any] = field(default_factory=dict)
    automation_step: int = 0
    seconds: float = 0.0
    host_info: dict[str, Any] = field(default_factory=dict)

    def meta(self) -> dict[str, Any]:
        return {
            "parameters": [p.to_dict() for p in self.parameters],
            "backend": self.backend,
            "automated": self.automated,
            "midi": self.midi,
            "automation_step": self.automation_step,
            "seconds": self.seconds,
            "host_info": self.host_info,
        }

    @classmethod
    def from_meta(cls, d: dict[str, Any], audio: np.ndarray | None) -> JobResult:
        params = [
            ParamInfo(
                key=str(p["key"]),
                name=str(p["name"]),
                identifier=str(p["identifier"]),
                min=float(p["min"]),
                max=float(p["max"]),
                default=float(p["default"]),
                unit=None if p.get("unit") is None else str(p["unit"]),
                writable=bool(p.get("writable", True)),
            )
            for p in d["parameters"]
        ]
        return cls(
            params,
            audio,
            str(d["backend"]),
            [str(k) for k in d.get("automated", [])],
            {str(k): v for k, v in dict(d.get("midi", {})).items()},
            int(d.get("automation_step", 0)),
            float(d.get("seconds", 0.0)),
            {str(k): v for k, v in dict(d.get("host_info", {})).items()},
        )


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
        midi: dict[str, Any] = {}
        if job.role == "instrument":
            plan = plan_midi(job.notes, job.sr, job.n)
            midi = {
                "microtonal_notes": plan.microtonal_notes,
                "overlapping_bent_notes": plan.overlapping_bent_notes,
                "stolen_voices": plan.stolen_voices,
                "retriggered_notes": plan.retriggered_notes,
                "skipped_silent_notes": plan.skipped_silent_notes,
                "channels_used": plan.channels_used,
            }
            audio = plugin.render_instrument(plan.messages, b, job.sr, job.n)
        else:
            if job.audio is None:
                raise PluginError("effect job without input audio")
            audio = plugin.process_effect(job.audio, b, job.sr)
        audio = np.asarray(audio, dtype=np.float32)
        if audio.shape != (job.n, 2):
            raise PluginError(f"{job.device}: plugin returned audio of shape {audio.shape}")
        if not np.all(np.isfinite(audio)):
            raise PluginError(f"{job.device}: plugin produced NaN/Inf")
        step = int(getattr(plugin, "automation_step", 0)) if b.automation else 0
        info = dict(getattr(plugin, "host_info", {}) or {})
        return JobResult(
            infos, audio, backend.name, b.automated_keys, midi, step, time.monotonic() - t0, info
        )
    finally:
        plugin.close()


class Executor(Protocol):
    def run(self, job: Job, timeout: float) -> JobResult: ...


class InProcessExecutor:
    """Runs jobs in this process (tests, or hosts known to be well-behaved). No timeout kill."""

    isolation = "in-process (no isolation)"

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


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def child_main(job_dir: str) -> None:
    """Worker entry point: `python -P -m musicascript.runtime.plugin.worker <job dir>`.

    Vendor plugin code gets stderr as its stdout, so nothing it prints reaches the parent.
    """
    os.dup2(2, 1)
    d = Path(job_dir)
    with (d / "job.pkl").open("rb") as f:
        job: Job = pickle.load(f)  # written by the parent for this worker
    ref: str = json.loads((d / "backend.json").read_text(encoding="utf-8"))["ref"]
    if (d / "audio_in.npy").exists():
        job.audio = np.load(d / "audio_in.npy", allow_pickle=False)
    try:
        res = run_job(job, load_backend(ref))
        if res.audio is not None:
            np.save(d / "audio_out.npy", res.audio, allow_pickle=False)
        _write_json(d / "result.json", {"status": "ok", **res.meta()})
    except PluginError as e:
        _write_json(d / "result.json", {"status": "err", "type": type(e).__name__, "msg": str(e)})
    except Exception as e:  # vendor code: report the type only, never local details
        msg = f"{job.device}: host error {type(e).__name__}"
        _write_json(
            d / "result.json", {"status": "err", "type": "PluginUnavailableError", "msg": msg}
        )


def _sb_quote(p: str) -> str:
    return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sandbox_profile(job_dir: str) -> str:
    """macOS sandbox profile: writes only inside the job directory, no outbound IP."""
    real = os.path.realpath(job_dir)
    return (
        "(version 1)\n(allow default)\n(deny file-write*)\n"
        f'(allow file-write* (subpath {_sb_quote(real)}) (literal "/dev/null"))\n'
        "(deny network-outbound (remote ip))\n"
    )


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


class SubprocessExecutor:
    """Runs each job in a fresh, confined worker process and kills it on timeout.

    `backend_ref` and `extra_paths` exist for tests (fake backends importable from a given
    directory); by default the backend is chosen by plugin format and nothing is added to
    the worker's sys.path.
    """

    def __init__(
        self,
        backend_ref: str | None = None,
        extra_paths: tuple[str, ...] = (),
        confine: bool | None = None,
    ) -> None:
        self.backend_ref = backend_ref
        self.extra_paths = extra_paths
        self.confine = sys.platform == "darwin" if confine is None else confine

    @property
    def isolation(self) -> str:
        if self.confine:
            return "worker process; sandbox-exec: writes only in a temp job dir, no outbound IP"
        return "worker process; no write confinement on this platform"

    def _env(self, d: Path) -> dict[str, str]:
        env = {k: os.environ[k] for k in ENV_PASSTHROUGH if k in os.environ}
        for sub in ("home", "tmp", "config", "cache", "data", "state"):
            (d / sub).mkdir()
        env.update(
            PATH="/usr/bin:/bin",
            HOME=str(d / "home"),
            TMPDIR=str(d / "tmp") + os.sep,
            XDG_CONFIG_HOME=str(d / "config"),
            XDG_CACHE_HOME=str(d / "cache"),
            XDG_DATA_HOME=str(d / "data"),
            XDG_STATE_HOME=str(d / "state"),
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONNOUSERSITE="1",
        )
        if self.extra_paths:
            env["PYTHONPATH"] = os.pathsep.join(self.extra_paths)
        return env

    def _cmd(self, d: Path) -> list[str]:
        cmd = [sys.executable, "-P", "-m", "musicascript.runtime.plugin.worker", str(d)]
        if not self.confine:
            return cmd
        if not os.path.exists(SANDBOX_EXEC):
            raise PluginUnavailableError("write confinement (sandbox-exec) is not available")
        return [SANDBOX_EXEC, "-p", sandbox_profile(str(d)), *cmd]

    def run(self, job: Job, timeout: float) -> JobResult:
        ref = self.backend_ref or BACKENDS[job.spec.format]
        d = Path(tempfile.mkdtemp(prefix="musicascript-plugin-"))
        try:
            audio, job_meta = job.audio, job
            if audio is not None:
                np.save(d / "audio_in.npy", np.asarray(audio, dtype=np.float32))
                job_meta = Job(**{**job.__dict__, "audio": None})
            with (d / "job.pkl").open("wb") as f:
                pickle.dump(job_meta, f)
            (d / "backend.json").write_text(json.dumps({"ref": ref}), encoding="utf-8")
            proc = subprocess.Popen(
                self._cmd(d),
                cwd=d,
                env=self._env(d),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                proc.wait(timeout=max(0.1, timeout))
            except subprocess.TimeoutExpired as e:
                raise PluginTimeoutError(
                    f"{job.device}: plugin did not finish within {timeout:.0f} s "
                    "(it may be waiting for authorization or a dialog); skipped"
                ) from e
            finally:
                _kill_group(proc.pid)
                proc.wait()
            return self._collect(d, job, proc.returncode)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def _collect(self, d: Path, job: Job, code: int | None) -> JobResult:
        rp = d / "result.json"
        if not rp.is_file() or rp.is_symlink() or rp.stat().st_size > MAX_RESULT_JSON_BYTES:
            raise PluginUnavailableError(f"{job.device}: plugin host process crashed (exit {code})")
        try:
            meta = json.loads(rp.read_text(encoding="utf-8"))
            if meta.get("status") != "ok":
                raise _error(str(meta.get("type")), str(meta.get("msg"))[:2000])
            audio = None
            if not job.enumerate_only:
                ap = d / "audio_out.npy"
                if ap.is_symlink():
                    raise ValueError("audio output is a symlink")
                mm = np.load(ap, mmap_mode="r", allow_pickle=False)
                if mm.dtype != np.float32 or mm.shape != (job.n, 2):
                    raise ValueError("unexpected audio output")
                audio = np.array(mm)  # copy only after the size is known to be right
                del mm
            return JobResult.from_meta(meta, audio)
        except PluginError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise PluginUnavailableError(
                f"{job.device}: malformed result from plugin host ({type(e).__name__})"
            ) from e

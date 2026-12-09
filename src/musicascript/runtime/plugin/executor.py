"""Run one plugin job (load -> enumerate -> bind -> render) in-process or in a worker process.

`SubprocessExecutor` (the default) runs every job in a fresh worker process:

- the worker starts with `python -P` (no current directory / script directory on sys.path),
  in a private temporary job directory, with an allow-listed environment whose HOME, TMPDIR
  and XDG_* point into that directory;
- on macOS it runs under `sandbox-exec` with a profile that denies file writes outside the
  job directory and outbound IP networking (see ADR-0005 for exactly what is guaranteed).
  Before the first job a probe checks that `sandbox-exec` exists, runs and really blocks a
  write outside the job directory; if not, every job fails with
  `ConfinementUnavailableError` (never an unconfined run);
- it gets its own process group, which is SIGKILLed on timeout (and after it exits), so
  helper processes cannot outlive it;
- audio goes through float32 `.npy` files in the job directory; results come back as JSON
  (never pickle: the worker runs vendor code and is not trusted by the parent);
- the worker exits with its process group if its parent dies (e.g. an API render job that
  was cancelled or timed out), and a SIGALRM backstop ends it shortly after its timeout even
  if vendor code holds the GIL;
- the job directory is deleted afterwards.
"""

from __future__ import annotations

import importlib
import json
import os
import pickle
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from musicascript.ir.models import ControlCurve, ParamValue

from . import untrusted
from .base import (
    ConfinementUnavailableError,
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
CONFINEMENT_PROBE_TIMEOUT_S = 10.0
CFPREFSD_SERVICES = (
    '(global-name "com.apple.cfprefsd.daemon") (global-name "com.apple.cfprefsd.agent")'
)
# Seconds the worker may outlive its job timeout before SIGALRM ends it (the parent normally
# kills it at the timeout; this only matters when the parent is gone).
WORKER_ALARM_GRACE_S = 30
PLUGIN_WORKER_MAX_S = 600.0  # alarm basis when a job dir names no timeout
JOB_DIR_PREFIX = "musicascript-plugin-"
# A job dir untouched this long belongs to no live worker: a worker never outlives its
# timeout (<= PLUGIN_WORKER_MAX_S) + WORKER_ALARM_GRACE_S. Left behind only if both the
# parent and the worker were killed before cleaning up.
STALE_JOB_DIR_S = 2 * PLUGIN_WORKER_MAX_S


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
        """Read a worker's result. It is untrusted (vendor code ran there): only known
        fields, checked types, cleaned and bounded strings (see `untrusted`)."""
        raw = d["parameters"]
        if not isinstance(raw, list) or len(raw) > untrusted.MAX_PARAMETERS:
            raise ValueError("bad parameter list")
        params = [
            ParamInfo(
                key=untrusted.text(p["key"]),
                name=untrusted.text(p["name"]),
                identifier=untrusted.text(p["identifier"]),
                min=_finite(p["min"]),
                max=_finite(p["max"]),
                default=_finite(p["default"]),
                unit=None if p.get("unit") is None else untrusted.text(p["unit"]),
                writable=bool(p.get("writable", True)),
            )
            for p in raw
        ]
        step = d.get("automation_step", 0)
        return cls(
            params,
            audio,
            untrusted.text(d["backend"], 40),
            untrusted.names(d.get("automated", [])),
            untrusted.midi(d.get("midi", {})),
            int(step) if isinstance(step, int) and 0 <= step <= 1 << 20 else 0,
            max(0.0, _finite(d.get("seconds", 0.0))),
            untrusted.host_info(d.get("host_info", {})),
        )


def _finite(v: Any) -> float:
    x = float(v)
    if not np.isfinite(x):
        raise ValueError("non-finite number")
    return x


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
    cfg = json.loads((d / "backend.json").read_text(encoding="utf-8"))
    ref: str = cfg["ref"]
    _guard_worker(float(cfg.get("timeout", PLUGIN_WORKER_MAX_S)), d)
    with (d / "job.pkl").open("rb") as f:
        job: Job = pickle.load(f)  # written by the parent for this worker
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


def _guard_worker(timeout: float, job_dir: Path) -> None:
    """Never outlive the parent: if it dies (an API job cancelled or timed out kills its
    render process, not this worker's own process group), kill this group, so the plugin
    and its helpers stop too. SIGALRM (default action: terminate, delivered by the kernel even
    while vendor code holds the GIL) is the backstop if the watchdog thread is starved."""
    parent = os.getppid()
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(max(1, int(timeout + 0.999)) + WORKER_ALARM_GRACE_S)

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(0.25)
        # the parent would have removed the job dir (job.pkl names the plugin's path, and the
        # audio is the user's); it is gone, so do it here before ending the group
        shutil.rmtree(job_dir, ignore_errors=True)
        _kill_group(0)
        os._exit(1)

    threading.Thread(target=watch, name="parent-watchdog", daemon=True).start()


def _sb_quote(p: str) -> str:
    return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sandbox_profile(job_dir: str) -> str:
    """macOS sandbox profile: writes only inside the job directory, no outbound IP, and no
    connection to the preferences daemons. `CFPreferences` / `NSUserDefaults` writes are
    performed by `cfprefsd` on the caller's behalf, outside this profile; a plugin was seen
    creating its preferences file in the user's real Library that way (#48). Without the
    daemons a plugin's preference reads find nothing and its writes are dropped."""
    real = os.path.realpath(job_dir)
    return (
        "(version 1)\n(allow default)\n(deny file-write*)\n"
        f'(allow file-write* (subpath {_sb_quote(real)}) (literal "/dev/null"))\n'
        "(deny network-outbound (remote ip))\n"
        f"(deny mach-lookup {CFPREFSD_SERVICES})\n"
    )


def _kill_group(pid: int) -> None:
    """SIGKILL process group `pid` (0: the caller's own group)."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def remove_stale_job_dirs(now: float | None = None) -> int:
    """Delete this user's plugin job dirs in the temp dir older than STALE_JOB_DIR_S
    (real directories only, never symlinks). Returns how many were removed."""
    now = time.time() if now is None else now
    base = Path(tempfile.gettempdir())
    removed = 0
    try:
        entries = list(base.glob(JOB_DIR_PREFIX + "*"))
    except OSError:
        return 0
    for p in entries:
        try:
            st = p.lstat()
        except OSError:
            continue
        if (
            stat.S_ISDIR(st.st_mode)
            and st.st_uid == os.getuid()
            and now - st.st_mtime > STALE_JOB_DIR_S
        ):
            shutil.rmtree(p, ignore_errors=True)
            removed += not p.exists()
    return removed


_probe_lock = threading.Lock()
_probe_cache: dict[str, str | None] = {}  # sandbox-exec path -> None (works) or why not


def _probe_confinement(tool: str) -> str | None:
    """Run `tool` like a plugin job with a profile for a scratch job dir and check that it
    (1) starts, (2) runs the confined command (a write inside the job dir appears) and
    (3) blocks a write outside it. Returns None if all hold, else the reason."""
    if not os.path.isfile(tool) or not os.access(tool, os.X_OK):
        return "is not available"
    with tempfile.TemporaryDirectory(prefix="musicascript-sandbox-probe-") as t:
        job_dir, outside = Path(t) / "job", Path(t) / "outside"
        job_dir.mkdir()
        inside = job_dir / "inside"
        cmd = [
            tool,
            "-p",
            sandbox_profile(str(job_dir)),
            "/usr/bin/touch",
            str(inside),
            str(outside),
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=job_dir,
                env={"PATH": "/usr/bin:/bin"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=CONFINEMENT_PROBE_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return "did not respond"
        except OSError as e:
            return f"could not be started ({type(e).__name__})"
        if outside.exists():
            return "did not block a write outside the job directory"
        if not inside.exists():
            return f"did not run the confined command (exit {proc.returncode})"
    return None


def check_confinement(tool: str | None = None) -> None:
    """Raise `ConfinementUnavailableError` unless `sandbox-exec` (default: SANDBOX_EXEC)
    works; the probe runs once per path and process."""
    tool = tool or SANDBOX_EXEC
    with _probe_lock:
        if tool not in _probe_cache:
            _probe_cache[tool] = _probe_confinement(tool)
        why = _probe_cache[tool]
    if why is not None:
        raise ConfinementUnavailableError(
            f"write confinement (sandbox-exec) {why}; plugin jobs are refused rather than "
            "run unconfined (see ADR-0005)"
        )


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
            return (
                "worker process; sandbox-exec: writes only in a temp job dir, no outbound IP, "
                "no preferences daemon"
            )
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
        tool = SANDBOX_EXEC
        check_confinement(tool)
        return [tool, "-p", sandbox_profile(str(d)), *cmd]

    def run(self, job: Job, timeout: float) -> JobResult:
        # never longer than PLUGIN_WORKER_MAX_S, so a live job dir is never "stale"
        timeout = min(timeout, PLUGIN_WORKER_MAX_S)
        ref = self.backend_ref or BACKENDS[job.spec.format]
        remove_stale_job_dirs()
        d = Path(tempfile.mkdtemp(prefix=JOB_DIR_PREFIX))
        try:
            audio, job_meta = job.audio, job
            if audio is not None:
                np.save(d / "audio_in.npy", np.asarray(audio, dtype=np.float32))
                job_meta = Job(**{**job.__dict__, "audio": None})
            with (d / "job.pkl").open("wb") as f:
                pickle.dump(job_meta, f)
            (d / "backend.json").write_text(
                json.dumps({"ref": ref, "timeout": timeout}), encoding="utf-8"
            )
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
            if not isinstance(meta, dict):
                raise ValueError("result is not an object")
            if meta.get("status") != "ok":
                raise _error(str(meta.get("type")), untrusted.message(meta.get("msg")))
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
            res = JobResult.from_meta(meta, audio)
        except PluginError:
            raise
        except Exception as e:  # any failure on hostile input (e.g. Recursion/OverflowError)
            raise PluginUnavailableError(
                f"{job.device}: malformed result from plugin host ({type(e).__name__})"
            ) from e
        # only parameters this job automated can have been automated
        curves = {c.target for c in job.curves}
        res.automated = [k for k in res.automated if k in curves]
        return res

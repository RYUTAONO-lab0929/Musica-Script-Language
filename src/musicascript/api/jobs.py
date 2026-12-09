"""Bounded background jobs (render, compose), each in a killable child process.

- At most `max_running_jobs` run at once; at most `max_pending_jobs` are queued or running,
  further submissions are refused (the API answers 429).
- Every job has a wall-clock limit; on timeout or cancel its process group is terminated,
  then killed.
- Each job owns one directory `<jobs_dir>/<id>/`; ids are random 128-bit hex strings.
- One server process per MUSICASCRIPT_HOME: the manager holds an exclusive lock on
  `api/server.lock` for its lifetime; a second one is refused (`JobHomeLockedError`).
- Every state transition is written to the job history (`store.HistoryStore`). Only active
  jobs (and finished jobs whose final write failed, until it succeeds) are kept in memory;
  finished jobs are read back from the history, also after a restart. Jobs a previous
  server process left queued/running become `interrupted`.
- Retention runs on startup, on submit and after every job: finished job dirs beyond the
  limits are moved into `<jobs_dir>/.trash/` under the lock and deleted outside it (only
  direct, non-symlink children of the jobs root; never an active job's dir, nor the job that
  has just finished). Their history rows become `expired` and lose the result body. The
  `.trash` dir itself is removed only on startup (under the home lock, before any job thread
  exists), so a concurrent retention pass never loses it between creating and using it.
- A submit refused for the job limit changes nothing: the limit is checked before retention.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import multiprocessing
import os
import re
import shutil
import signal
import sqlite3
import stat
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, Literal, cast

from . import worker
from .security import Redactor
from .settings import Settings
from .store import HistoryStore

log = logging.getLogger(__name__)

JobKind = Literal["render", "compose"]
JobStatus = Literal[
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    "timed_out",
    "interrupted",  # the server stopped while the job was queued or running
    "expired",  # retention removed the job's files; the history row remains
]
JOB_KINDS: tuple[str, ...] = ("render", "compose")
JOB_STATUSES: tuple[str, ...] = (
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    "timed_out",
    "interrupted",
    "expired",
)
ACTIVE: frozenset[str] = frozenset({"queued", "running"})
FINAL: frozenset[str] = frozenset(JOB_STATUSES) - ACTIVE
JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_ITER_RE = re.compile(r"^iter(\d+)\.msc$")
# Job files that may be served and listed; bookkeeping (result.json, error.json, report.json)
# is exposed solely through the redacted job view.
SERVABLE_FILE_RE = re.compile(
    r"^(mix\.wav|piece\.wav|piece\.msc|piece\.ir\.json|iter[0-9]{1,2}\.msc"
    r"|stems/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}\.wav)$"
)
# Scalar measurements of the mix kept in the history row.
_SUMMARY_KEYS = (
    "duration_s",
    "sample_rate",
    "channels",
    "peak_dbfs",
    "true_peak_dbfs",
    "rms_dbfs",
    "crest_factor_db",
    "dynamic_range_db",
    "silence_ratio",
    "spectral_centroid_hz",
    "onset_count",
)
_INTERRUPTED = {
    "type": "Interrupted",
    "message": "the server stopped while this job was queued or running",
}


class JobLimitError(RuntimeError):
    """Too many queued or running jobs."""


class JobStorageError(RuntimeError):
    """Not enough free disk space for a new job."""


class JobHomeLockedError(RuntimeError):
    """Another server process already uses this MUSICASCRIPT_HOME."""


@dataclass
class Job:
    id: str
    kind: JobKind
    dir: Path
    payload: dict[str, Any]
    timeout_s: float
    created_at: float = field(default_factory=time.time)
    status: JobStatus = "queued"
    started_at: float | None = None
    finished_at: float | None = None
    expired_at: float | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    pid: int | None = None
    source_hash: str | None = None
    provider: str | None = None
    iterations: int | None = None
    analysis_summary: dict[str, Any] | None = None
    files: list[str] = field(default_factory=list)  # relative to `dir`, servable files only
    bytes: int | None = None
    cancel_requested: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)

    @property
    def max_iters(self) -> int | None:
        v = self.payload.get("max_iters")
        return int(v) if v is not None else None

    def progress(self) -> dict[str, Any]:
        if self.kind == "compose":
            max_iters = self.max_iters or 0
            if self.status == "queued":
                return {"stage": "queued", "iteration": 0, "max_iters": max_iters}
            if self.status in FINAL and self.iterations is not None:
                iteration = self.iterations
            else:
                iteration = _iteration_on_disk(self.dir)
            stage = "composing" if self.status == "running" else self.status
            return {"stage": stage, "iteration": iteration, "max_iters": max_iters}
        return {"stage": "rendering" if self.status == "running" else self.status}


def mix_analysis(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """The analysis of a job's mix, as computed by the job itself.

    A compose job exports its best revision (`final_iteration`), not necessarily the last
    rendered step, so its analysis is the one of that step (#170). When `final_iteration` is
    set but no step of that iteration carries an analysis, None: the caller measures the
    exported file instead of reporting another revision's numbers. Without `final_iteration`
    (a report that predates it), the last rendered step is used as before."""
    if not result:
        return None
    if isinstance(result.get("analysis"), dict):  # render job
        return cast(dict[str, Any], result["analysis"])
    steps = [s for s in result.get("history") or [] if isinstance(s, dict)]
    final = result.get("final_iteration")
    if isinstance(final, int) and not isinstance(final, bool):
        for step in steps:
            if step.get("iteration") == final and isinstance(step.get("analysis"), dict):
                return cast(dict[str, Any], step["analysis"])
        return None
    for step in reversed(steps):  # compose job without final_iteration: last rendered step
        if isinstance(step.get("analysis"), dict):
            return cast(dict[str, Any], step["analysis"])
    return None


def list_output_files(job_dir: Path) -> list[str]:
    """Servable files of a job as relative POSIX names (never symlinks)."""
    if not job_dir.is_dir() or job_dir.is_symlink():
        return []
    out = []
    for p in job_dir.rglob("*"):
        if p.is_symlink() or not p.is_file():
            continue
        rel = p.relative_to(job_dir).as_posix()
        if SERVABLE_FILE_RE.match(rel):
            out.append(rel)
    return sorted(out)


def is_job_dir(jobs_dir: Path, d: Path) -> bool:
    """`d` is a real (non-symlink) directory directly inside the jobs root, named like a job."""
    if not JOB_ID_RE.match(d.name) or d.parent != jobs_dir:
        return False
    try:
        return not d.is_symlink() and d.is_dir() and d.resolve().parent == jobs_dir.resolve()
    except OSError:
        return False


def _sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _iteration_on_disk(job_dir: Path) -> int:
    iters = [
        int(m.group(1))
        for p in (job_dir.iterdir() if job_dir.is_dir() else [])
        if (m := _ITER_RE.match(p.name))
    ]
    return max(iters, default=0)


class JobManager:
    def __init__(self, settings: Settings, redact: Callable[[Any], Any] | None = None) -> None:
        self.settings = settings
        # Everything written to the history is redacted: no local paths in stored data.
        self.redact: Callable[[Any], Any] = redact or Redactor(settings)
        self._jobs: dict[str, Job] = {}  # active (queued / running) jobs
        # finished jobs whose final history write failed; retried, served from memory meanwhile
        self._unsaved: dict[str, Job] = {}
        self._lock = threading.Lock()
        _private_dir(settings.jobs_dir.parent)
        _private_dir(settings.jobs_dir)
        self._home_lock = _lock_home(settings.jobs_dir.parent / "server.lock")
        try:
            self.store = HistoryStore(settings.history_path)
            now = time.time()
            self.store.mark_interrupted(now, _INTERRUPTED)
            # rows whose directory disappeared (deleted by hand, older retention) are expired
            gone = [
                jid
                for jid in self.store.timestamps()
                if not is_job_dir(settings.jobs_dir, settings.jobs_dir / jid)
            ]
            self.store.mark_expired(gone, now)
            # a `.trash` symlink is replaced, never followed: its target is not ours to empty
            trash_dir = self._real_trash_dir()
            self._empty_trash(list(trash_dir.iterdir()) if trash_dir is not None else [])
            with self._lock:
                trash = self._prune()
            self._empty_trash(trash)
            # no job thread exists yet: the only time `.trash` itself may go
            try:
                self._trash_dir.rmdir()  # only if empty; never follows a symlink
            except OSError:
                pass
        except BaseException:
            self._home_lock.close()
            raise
        self._pool = ThreadPoolExecutor(
            max_workers=settings.max_running_jobs, thread_name_prefix="musica-job"
        )
        self._mp = multiprocessing.get_context("spawn")

    @property
    def _trash_dir(self) -> Path:
        return self.settings.jobs_dir / ".trash"

    # ------------------------------------------------------------ public API
    def submit(self, kind: JobKind, payload: dict[str, Any]) -> Job:
        timeout = (
            self.settings.render_timeout_s if kind == "render" else self.settings.compose_timeout_s
        )
        with self._lock:
            # before retention: a refused submit must not expire or delete a finished job
            self._check_job_limit()
            trash = self._safe_prune(reserve=1)
        self._empty_trash(trash)  # before the free-space check
        with self._lock:
            self._check_job_limit()  # again: other submits may have run meanwhile
            if _free_bytes(self.settings.jobs_dir) < self.settings.min_free_bytes:
                raise JobStorageError("not enough free disk space for a new job")
            job_id = uuid.uuid4().hex
            job_dir = self.settings.jobs_dir / job_id
            job_dir.mkdir(parents=True, mode=0o700)
            job = Job(job_id, kind, job_dir, payload, timeout)
            if kind == "render":
                text = payload.get("source")
                job.source_hash = _sha256(text if text is not None else payload["ir_json"])
            else:
                job.provider = str(payload.get("provider"))
            try:
                self.store.upsert(self._row(job))
            except sqlite3.Error:
                shutil.rmtree(job_dir, ignore_errors=True)
                raise
            self._jobs[job_id] = job
        self._pool.submit(self._supervise, job)
        return job

    def get(self, job_id: str) -> Job | None:
        """An active job, or a finished one from the history (also from earlier runs).
        In-memory state wins over the database."""
        if not JOB_ID_RE.match(job_id):
            return None
        # under the lock: a job's final state and the retention pass after it appear together
        with self._lock:
            job = self._jobs.get(job_id) or self._unsaved.get(job_id)
            row = None if job is not None else self.store.get(job_id)
        if job is not None:
            return job
        return self._from_row(row) if row else None

    def history(self, **query: Any) -> tuple[int, list[dict[str, Any]]]:
        with self._lock:
            self._flush_unsaved()
        return self.store.query(**query)

    def cancel(self, job: Job) -> None:
        job.cancel_requested.set()
        with self._lock:
            if job.status == "queued":
                self._finish(job, "cancelled")

    def shutdown(self) -> None:
        with self._lock:
            jobs = list(self._jobs.values())
        for j in jobs:
            if j.status not in FINAL:
                self.cancel(j)
        self._pool.shutdown(wait=True, cancel_futures=True)
        with self._lock:
            self._flush_unsaved()
        self.store.close()
        self._home_lock.close()  # releases the flock

    # ------------------------------------------------------------ internals
    def _check_job_limit(self) -> None:
        # caller holds self._lock
        active = len(self._jobs)
        if active >= self.settings.max_pending_jobs:
            raise JobLimitError(
                f"too many active jobs ({active}); limit is {self.settings.max_pending_jobs}"
            )

    def _row(self, job: Job) -> dict[str, Any]:
        return {
            "id": job.id,
            "kind": job.kind,
            "status": job.status,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "expired_at": job.expired_at,
            "timeout_s": job.timeout_s,
            "source_hash": job.source_hash,
            "provider": job.provider,
            "max_iters": job.max_iters,
            "iterations": job.iterations,
            "analysis_summary": job.analysis_summary,
            "files": job.files,
            "bytes": job.bytes,
            "result": self.redact(job.result),
            "error": self.redact(job.error),
        }

    def _from_row(self, row: dict[str, Any]) -> Job:
        payload: dict[str, Any] = {}
        if row["max_iters"] is not None:
            payload["max_iters"] = row["max_iters"]
        job = Job(
            id=row["id"],
            kind=row["kind"],
            dir=self.settings.jobs_dir / row["id"],
            payload=payload,
            timeout_s=row["timeout_s"],
            created_at=row["created_at"],
            status=row["status"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            expired_at=row["expired_at"],
            result=row["result"],
            error=row["error"],
            source_hash=row["source_hash"],
            provider=row["provider"],
            iterations=row["iterations"],
            analysis_summary=row["analysis_summary"],
            files=list(row["files"] or []),
            bytes=row["bytes"],
        )
        if job.status in FINAL:
            job.done.set()
        return job

    def _persist(self, job: Job) -> bool:
        try:
            self.store.upsert(self._row(job))
        except sqlite3.Error:  # keep the job going; the history misses this transition
            log.exception("could not write job %s to the history", job.id)
            return False
        return True

    def _flush_unsaved(self) -> None:
        # caller holds self._lock
        for jid, job in list(self._unsaved.items()):
            if self._persist(job):
                del self._unsaved[jid]

    def _bookkeep(self, job: Job) -> None:
        """Fill the history fields of a finished job from its directory and result."""
        job.files = list_output_files(job.dir)
        job.bytes = _tree_bytes(job.dir)
        summary = mix_analysis(job.result)
        if summary is not None:
            job.analysis_summary = {k: summary[k] for k in _SUMMARY_KEYS if k in summary}
        if job.kind == "compose":
            if job.result and isinstance(job.result.get("iterations"), int):
                job.iterations = job.result["iterations"]
            else:
                job.iterations = _iteration_on_disk(job.dir)
            job.source_hash = None
            piece = job.dir / "piece.msc"
            if piece.is_file() and not piece.is_symlink():
                job.source_hash = _sha256(piece.read_text(encoding="utf-8"))

    def _finish(self, job: Job, status: JobStatus) -> None:
        # caller holds self._lock. Never raises: the job always leaves the active set and
        # `done` is always set, even if bookkeeping or the history write fails.
        job.status = status
        job.finished_at = time.time()
        try:
            self._bookkeep(job)
        except Exception:
            log.exception("could not collect the history fields of job %s", job.id)
        if not self._persist(job):
            self._unsaved[job.id] = job
        self._jobs.pop(job.id, None)
        job.done.set()

    def _supervise(self, job: Job) -> None:
        with self._lock:
            if job.status != "queued":
                return
            job.status = "running"
            job.started_at = time.time()
            self._persist(job)
        outcome: JobStatus = "failed"
        try:
            outcome = self._run(job)
        except Exception as e:  # never leave a job `running` with `done` unset
            log.exception("job %s supervisor failed", job.id)
            job.error = {"type": type(e).__name__, "message": str(e)[:2000]}
            outcome = "failed"
        finally:
            with self._lock:
                self._finish(job, outcome)
                # the job that just finished is exempt: it alone may exceed a byte limit
                trash = self._safe_prune(exempt={job.id})
            self._empty_trash(trash)

    def _plugin_host(self) -> dict[str, Any] | None:
        """Server-side plugin host override for render jobs (tests only; see Settings)."""
        s = self.settings
        if s.plugin_host_ref is None:
            return None
        return {"ref": s.plugin_host_ref, "paths": list(s.plugin_host_paths)}

    def _run(self, job: Job) -> JobStatus:
        """Run the worker process to its end; returns the outcome."""
        proc = self._mp.Process(
            target=worker.run,
            args=(job.kind, str(job.dir), job.payload, os.getpid(), job.timeout_s),
            kwargs={
                "plugin_host": self._plugin_host(),
                "max_render_bytes": self.settings.max_render_bytes,
            },
            daemon=True,
        )
        try:
            proc.start()
        except OSError as e:
            job.error = {"type": "WorkerStartError", "message": str(e)}
            return "failed"
        job.pid = proc.pid
        deadline = time.monotonic() + job.timeout_s
        outcome: JobStatus | None = None
        try:
            while proc.is_alive():
                if job.cancel_requested.is_set():
                    outcome = "cancelled"
                elif time.monotonic() > deadline:
                    outcome = "timed_out"
                if outcome:
                    break
                proc.join(0.05)
        finally:
            if proc.is_alive():
                _stop(proc)
        if outcome == "cancelled":
            job.error = {"type": "Cancelled", "message": "job cancelled by request"}
            return outcome
        if outcome == "timed_out":
            job.error = {
                "type": "Timeout",
                "message": f"job exceeded its {job.timeout_s:g} s wall-clock limit",
            }
            return outcome
        return self._collect(job, proc.exitcode)

    def _safe_prune(self, reserve: int = 0, exempt: Iterable[str] = ()) -> list[Path]:
        # caller holds self._lock; retention problems must not fail a submit or a job
        try:
            self._flush_unsaved()
            return self._prune(reserve, exempt)
        except Exception:
            log.exception("retention pass failed")
            return []

    def _prune(self, reserve: int = 0, exempt: Iterable[str] = ()) -> list[Path]:
        """Pick finished job dirs beyond the retention limits, oldest first, move them into the
        trash dir and mark their history rows `expired`. Caller holds self._lock and deletes
        the returned trash paths after releasing it (`_empty_trash`).

        Only direct, non-symlink children of the jobs root named like a job id are candidates
        (dirs left by older versions without a history row included, aged by mtime). Never
        touched and not counted: active jobs, finished jobs not yet saved to the history and
        rows still queued/running in the history. `exempt` ids (the job that has just
        finished) count towards the limits but are never deleted. `reserve` keeps room for
        jobs about to be created."""
        s = self.settings
        root = s.jobs_dir
        skip = set(self._jobs) | set(self._unsaved)
        keep = set(exempt)
        known = self.store.timestamps()
        entries: list[tuple[float, Path, int]] = []
        for d in root.iterdir():
            if d.name in skip or not is_job_dir(root, d):
                continue
            info = known.get(d.name)
            if info is not None and info[0] in ACTIVE:
                continue
            if info is not None:
                ts, size = info[1], info[2]
            else:
                ts, size = d.stat().st_mtime, None
            entries.append((ts, d, size if size is not None else _tree_bytes(d)))
        entries.sort(key=lambda e: e[0])  # oldest first
        count = len(entries)
        total = sum(e[2] for e in entries)
        now = time.time()
        expired: list[str] = []
        trash: list[Path] = []
        for ts, d, size in entries:
            if d.name in keep or (
                count + reserve <= s.max_retained_jobs
                and (s.max_jobs_bytes is None or total <= s.max_jobs_bytes)
                and (s.job_ttl_s is None or now - ts <= s.job_ttl_s)
            ):
                continue
            target = self._move_to_trash(d)
            if target is None:
                continue
            trash.append(target)
            count -= 1
            total -= size
            if d.name in known:
                expired.append(d.name)
        if expired:
            try:
                self.store.mark_expired(expired, now)
            except sqlite3.Error:
                log.exception("could not mark pruned jobs as expired")
        return trash

    def _move_to_trash(self, d: Path) -> Path | None:
        """Rename a job dir into the trash dir (caller holds self._lock); None on failure.

        `.trash` is not removed while the server runs, but if it vanishes between being
        created and the rename anyway (removed by hand), it is recreated and the rename is
        retried once instead of leaving the job for a later pass."""
        for attempt in (1, 2):
            trash_dir = self._real_trash_dir()
            if trash_dir is None:  # never move a job outside the jobs root
                log.warning("retention could not move job %s: unusable trash dir", d.name)
                return None
            target = trash_dir / f"{d.name}-{uuid.uuid4().hex[:8]}"
            try:
                d.rename(target)  # same file system: atomic, fast; deleted outside the lock
            except FileNotFoundError:
                if attempt == 1 and not self._trash_dir.exists():
                    continue  # the trash dir went away: recreate it and retry
                log.warning("retention could not move job %s", d.name)
                return None
            except OSError:
                log.warning("retention could not move job %s", d.name)
                return None
            return target
        log.warning("retention could not move job %s", d.name)
        return None

    def _real_trash_dir(self) -> Path | None:
        """`<jobs_dir>/.trash` as a real (non-symlink) 0700 dir directly in the jobs root,
        created if missing; None if that cannot be had. A symlink or other non-directory
        there is removed itself (unlink: its target is never touched, never followed)."""
        root, trash = self.settings.jobs_dir, self._trash_dir
        try:
            st: os.stat_result | None = trash.lstat()
        except FileNotFoundError:
            st = None
        except OSError:
            return None
        try:
            if st is not None and not stat.S_ISDIR(st.st_mode):
                trash.unlink()  # a symlink or a file: removes the entry, not its target
                st = None
            if st is None:
                try:
                    trash.mkdir(mode=0o700)
                except FileExistsError:
                    pass  # created meanwhile: checked below like any other
            st = trash.lstat()
            if not stat.S_ISDIR(st.st_mode) or trash.resolve().parent != root.resolve():
                return None
            if st.st_mode & 0o077:
                trash.chmod(0o700)  # a real dir (lstat above), not a link's target
        except OSError:
            log.warning("unusable trash dir %s", trash.name)
            return None
        return trash

    def _empty_trash(self, paths: Iterable[Path]) -> None:
        """Delete trash entries (outside self._lock). Only children of the trash dir, and
        only while that is a real dir: a `.trash` swapped for a symlink is never deleted
        through. The trash dir itself stays (see `__init__`): removing it here would race
        with a retention pass in another thread."""
        trash = self._trash_dir
        try:
            if not stat.S_ISDIR(trash.lstat().st_mode):
                return
        except OSError:
            return
        for p in paths:
            if p.parent != trash:
                continue
            if p.is_symlink() or not p.is_dir():
                p.unlink(missing_ok=True)
            else:
                shutil.rmtree(p, ignore_errors=True)  # removes symlinks, never follows them

    @staticmethod
    def _collect(job: Job, exitcode: int | None) -> JobStatus:
        res, err = job.dir / worker.RESULT, job.dir / worker.ERROR
        try:
            if res.is_file():
                job.result = json.loads(res.read_text(encoding="utf-8"))
                return "completed"
            if err.is_file():
                job.error = json.loads(err.read_text(encoding="utf-8"))
                return "failed"
        except (OSError, ValueError) as e:
            job.result = None
            job.error = {"type": "WorkerResultError", "message": f"unreadable job output: {e}"}
            return "failed"
        job.error = {"type": "WorkerExit", "message": f"worker exited with code {exitcode}"}
        return "failed"


def _free_bytes(path: Path) -> int:
    """Free bytes on the file system holding `path`: the probe behind the 507 guard."""
    return shutil.disk_usage(path).free


def _lock_home(path: Path) -> Any:
    """Exclusive, non-blocking flock held for the manager's lifetime (released on close or
    when the process dies). The fd is not inherited by job workers (O_CLOEXEC)."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    f = os.fdopen(fd, "r+")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        f.close()
        raise JobHomeLockedError(
            "another MusicaScript server is already using this MUSICASCRIPT_HOME; "
            "stop it first or set MUSICASCRIPT_HOME to a different directory"
        ) from e
    return f


def _private_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    if p.stat().st_mode & 0o077:
        try:
            p.chmod(0o700)  # pre-existing dir: tighten (jobs hold the user's renders)
        except PermissionError:
            pass


def _tree_bytes(d: Path) -> int:
    total = 0
    for p in d.rglob("*"):
        try:
            st = p.lstat()
        except OSError:
            continue
        if not p.is_symlink() and p.is_file():
            total += st.st_size
    return total


def _stop(proc: BaseProcess, grace_s: float = 3.0) -> None:
    """SIGTERM the worker's process group (it called setsid), then SIGKILL if needed."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        pid = proc.pid
        if pid is None:
            return
        try:
            os.killpg(pid, sig)  # only exists once the child made itself a group leader
        except (ProcessLookupError, PermissionError, OSError):
            if sig == signal.SIGTERM:
                proc.terminate()
            else:
                proc.kill()
        proc.join(grace_s)
        if not proc.is_alive():
            return

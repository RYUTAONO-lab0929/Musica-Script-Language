"""Bounded background jobs (render, compose), each in a killable child process.

- At most `max_running_jobs` run at once; at most `max_pending_jobs` are queued or running,
  further submissions are refused (the API answers 429).
- Every job has a wall-clock limit; on timeout or cancel its process group is terminated,
  then killed.
- Each job owns one directory `<jobs_dir>/<id>/`; ids are random 128-bit hex strings.
- Every state transition is written to the job history (`store.HistoryStore`). Only active
  jobs are kept in memory; finished jobs are read back from the history, also after a
  restart. Jobs a previous server process left queued/running become `interrupted`.
- Retention runs on startup, on submit and after every job: finished job dirs beyond the
  limits are deleted (only direct children of the jobs root, never an active job's dir) and
  their history rows become `expired`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import multiprocessing
import os
import re
import shutil
import signal
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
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
    """The analysis of a job's mix, as computed by the job itself."""
    if not result:
        return None
    if isinstance(result.get("analysis"), dict):  # render job
        return cast(dict[str, Any], result["analysis"])
    for step in reversed(result.get("history") or []):  # compose job: last rendered step
        if isinstance(step, dict) and isinstance(step.get("analysis"), dict):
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
        self._jobs: dict[str, Job] = {}  # active (queued / running) jobs only
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(
            max_workers=settings.max_running_jobs, thread_name_prefix="musica-job"
        )
        self._mp = multiprocessing.get_context("spawn")
        _private_dir(settings.jobs_dir.parent)
        _private_dir(settings.jobs_dir)
        self.store = HistoryStore(settings.history_path)
        now = time.time()
        self.store.mark_interrupted(now, _INTERRUPTED)
        # rows whose directory disappeared (deleted by hand, older retention) are expired
        gone = [jid for jid in self.store.timestamps() if not (settings.jobs_dir / jid).is_dir()]
        self.store.mark_expired(gone, now)
        with self._lock:
            self._prune()

    # ------------------------------------------------------------ public API
    def submit(self, kind: JobKind, payload: dict[str, Any]) -> Job:
        timeout = (
            self.settings.render_timeout_s if kind == "render" else self.settings.compose_timeout_s
        )
        with self._lock:
            active = len(self._jobs)
            if active >= self.settings.max_pending_jobs:
                raise JobLimitError(
                    f"too many active jobs ({active}); limit is {self.settings.max_pending_jobs}"
                )
            self._prune(reserve=1)
            if shutil.disk_usage(self.settings.jobs_dir).free < self.settings.min_free_bytes:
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
        """An active job, or a finished one from the history (also from earlier runs)."""
        if not JOB_ID_RE.match(job_id):
            return None
        # under the lock: a job's final state and the retention pass after it appear together
        with self._lock:
            job = self._jobs.get(job_id)
            row = None if job is not None else self.store.get(job_id)
        if job is not None:
            return job
        return self._from_row(row) if row else None

    def history(self, **query: Any) -> tuple[int, list[dict[str, Any]]]:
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
        self.store.close()

    # ------------------------------------------------------------ internals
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

    def _persist(self, job: Job) -> None:
        try:
            self.store.upsert(self._row(job))
        except sqlite3.Error:  # keep the job going; the history misses this transition
            log.exception("could not write job %s to the history", job.id)

    def _finish(self, job: Job, status: JobStatus) -> None:
        # caller holds self._lock
        job.status = status
        job.finished_at = time.time()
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
            piece = job.dir / "piece.msc"
            if piece.is_file() and not piece.is_symlink():
                job.source_hash = _sha256(piece.read_text(encoding="utf-8"))
        self._persist(job)
        self._jobs.pop(job.id, None)
        job.done.set()

    def _supervise(self, job: Job) -> None:
        with self._lock:
            if job.status != "queued":
                return
            job.status = "running"
            job.started_at = time.time()
            self._persist(job)
        proc = self._mp.Process(
            target=worker.run,
            args=(job.kind, str(job.dir), job.payload, os.getpid(), job.timeout_s),
            daemon=True,
        )
        try:
            proc.start()
        except OSError as e:
            with self._lock:
                job.error = {"type": "WorkerStartError", "message": str(e)}
                self._finish(job, "failed")
            return
        job.pid = proc.pid
        deadline = time.monotonic() + job.timeout_s
        outcome: JobStatus | None = None
        while proc.is_alive():
            if job.cancel_requested.is_set():
                outcome = "cancelled"
            elif time.monotonic() > deadline:
                outcome = "timed_out"
            if outcome:
                _stop(proc)
                break
            proc.join(0.05)
        with self._lock:
            if outcome == "cancelled":
                job.error = {"type": "Cancelled", "message": "job cancelled by request"}
            elif outcome == "timed_out":
                job.error = {
                    "type": "Timeout",
                    "message": f"job exceeded its {job.timeout_s:g} s wall-clock limit",
                }
            else:
                outcome = self._collect(job, proc.exitcode)
            self._finish(job, outcome)
            self._prune()

    def _prune(self, reserve: int = 0) -> None:
        """Delete finished job dirs beyond the retention limits, oldest first, and mark their
        history rows `expired`. Caller holds self._lock.

        Only direct, non-symlink children of the jobs root named like a job id are candidates
        (dirs left by older versions without a history row included, aged by mtime). Active
        jobs - in memory, or queued/running in the history (e.g. another server process) - are
        never touched and not counted. `reserve` keeps room for jobs about to be created."""
        s = self.settings
        root = s.jobs_dir
        root_real = root.resolve()
        known = self.store.timestamps()
        entries: list[tuple[float, Path, int]] = []
        for d in root.iterdir():
            if d.name in self._jobs or not JOB_ID_RE.match(d.name):
                continue
            if d.is_symlink() or not d.is_dir() or d.resolve().parent != root_real:
                continue
            info = known.get(d.name)
            if info is not None and info[0] in ACTIVE:
                continue
            ts = info[1] if info is not None else d.stat().st_mtime
            entries.append((ts, d, _tree_bytes(d)))
        entries.sort(key=lambda e: e[0])  # oldest first
        count = len(entries)
        total = sum(e[2] for e in entries)
        now = time.time()
        expired: list[str] = []
        for ts, d, size in entries:
            if (
                count + reserve <= s.max_retained_jobs
                and (s.max_jobs_bytes is None or total <= s.max_jobs_bytes)
                and (s.job_ttl_s is None or now - ts <= s.job_ttl_s)
            ):
                continue
            shutil.rmtree(d, ignore_errors=True)  # removes symlinks, never follows them
            if d.exists():
                log.warning("retention could not fully remove job %s", d.name)
                continue
            count -= 1
            total -= size
            if d.name in known:
                expired.append(d.name)
        if expired:
            try:
                self.store.mark_expired(expired, now)
            except sqlite3.Error:
                log.exception("could not mark pruned jobs as expired")

    @staticmethod
    def _collect(job: Job, exitcode: int | None) -> JobStatus:
        res, err = job.dir / worker.RESULT, job.dir / worker.ERROR
        if res.is_file():
            job.result = json.loads(res.read_text(encoding="utf-8"))
            return "completed"
        if err.is_file():
            job.error = json.loads(err.read_text(encoding="utf-8"))
        else:
            job.error = {"type": "WorkerExit", "message": f"worker exited with code {exitcode}"}
        return "failed"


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

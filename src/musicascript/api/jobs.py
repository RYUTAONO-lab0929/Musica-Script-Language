"""Bounded background jobs (render, compose), each in a killable child process.

- At most `max_running_jobs` run at once; at most `max_pending_jobs` are queued or running,
  further submissions are refused (the API answers 429).
- Every job has a wall-clock limit; on timeout or cancel its process group is terminated,
  then killed.
- Each job owns one directory `<jobs_dir>/<id>/`; ids are random 128-bit hex strings.
Job state lives in memory: after a server restart old job ids are unknown (files stay on disk).
"""

from __future__ import annotations

import json
import multiprocessing
import os
import re
import shutil
import signal
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, Literal

from . import worker
from .settings import Settings

JobKind = Literal["render", "compose"]
JobStatus = Literal["queued", "running", "completed", "failed", "cancelled", "timed_out"]
FINAL: frozenset[str] = frozenset({"completed", "failed", "cancelled", "timed_out"})
JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_ITER_RE = re.compile(r"^iter(\d+)\.msc$")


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
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    pid: int | None = None
    cancel_requested: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)

    def progress(self) -> dict[str, Any]:
        if self.kind == "compose":
            max_iters = int(self.payload["max_iters"])
            if self.status == "queued":
                return {"stage": "queued", "iteration": 0, "max_iters": max_iters}
            iters = [
                int(m.group(1))
                for p in (self.dir.iterdir() if self.dir.is_dir() else [])
                if (m := _ITER_RE.match(p.name))
            ]
            stage = "composing" if self.status == "running" else self.status
            return {"stage": stage, "iteration": max(iters, default=0), "max_iters": max_iters}
        return {"stage": "rendering" if self.status == "running" else self.status}


class JobManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(
            max_workers=settings.max_running_jobs, thread_name_prefix="musica-job"
        )
        self._mp = multiprocessing.get_context("spawn")
        _private_dir(settings.jobs_dir.parent)
        _private_dir(settings.jobs_dir)

    # ------------------------------------------------------------ public API
    def submit(self, kind: JobKind, payload: dict[str, Any]) -> Job:
        timeout = (
            self.settings.render_timeout_s if kind == "render" else self.settings.compose_timeout_s
        )
        with self._lock:
            active = sum(j.status in ("queued", "running") for j in self._jobs.values())
            if active >= self.settings.max_pending_jobs:
                raise JobLimitError(
                    f"too many active jobs ({active}); limit is {self.settings.max_pending_jobs}"
                )
            self._prune()
            if shutil.disk_usage(self.settings.jobs_dir).free < self.settings.min_free_bytes:
                raise JobStorageError("not enough free disk space for a new job")
            job_id = uuid.uuid4().hex
            job_dir = self.settings.jobs_dir / job_id
            job_dir.mkdir(parents=True, mode=0o700)
            job = Job(job_id, kind, job_dir, payload, timeout)
            self._jobs[job_id] = job
        self._pool.submit(self._supervise, job)
        return job

    def get(self, job_id: str) -> Job | None:
        if not JOB_ID_RE.match(job_id):
            return None
        with self._lock:
            return self._jobs.get(job_id)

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

    # ------------------------------------------------------------ internals
    def _finish(self, job: Job, status: JobStatus) -> None:
        # caller holds self._lock
        job.status = status
        job.finished_at = time.time()
        job.done.set()

    def _supervise(self, job: Job) -> None:
        with self._lock:
            if job.status != "queued":
                return
            job.status = "running"
            job.started_at = time.time()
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

    def _prune(self) -> None:
        """Delete finished job dirs (including ones left by earlier server runs) beyond the
        retention limits, oldest first. Caller holds self._lock."""
        s = self.settings
        active = {j.id for j in self._jobs.values() if j.status not in FINAL}
        entries = []
        for d in self.settings.jobs_dir.iterdir():
            if d.name in active or not JOB_ID_RE.match(d.name) or d.is_symlink() or not d.is_dir():
                continue
            entries.append((d.stat().st_mtime, d, _tree_bytes(d)))
        entries.sort(key=lambda e: e[0])  # oldest first
        count = len(entries)
        total = sum(e[2] for e in entries)
        now = time.time()
        for mtime, d, size in entries:
            # keep room for the job about to be created
            if (
                count < s.max_retained_jobs
                and total <= s.max_jobs_bytes
                and now - mtime <= s.job_ttl_s
            ):
                continue
            shutil.rmtree(d, ignore_errors=True)
            self._jobs.pop(d.name, None)
            count -= 1
            total -= size
        for jid in [k for k, j in self._jobs.items() if j.status in FINAL and not j.dir.exists()]:
            del self._jobs[jid]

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

"""One-at-a-time admission for `POST /analyze`, where a request for another job supersedes
the stale ones (#161).

The analysis of a job's files runs synchronously and only one may run at a time. Before #161
the slot was a plain semaphore: when the Studio showed a new job (a quick re-render) while the
previous job's `/analyze` still held the slot, the new request waited up to 30 s and then got
429. Now a request for job B tells every pending (waiting or running) request for a different
job A to stop: a waiting one gives up at once, a running one at its next spectrogram window.
Both answer 409 "superseded". Requests for the same job still queue as before, so a view that
analyses the mix and then a stem of the shown job, or two views showing the same job, do not
cancel each other.

The API has no client identity (it is a local, single-user server), so "a request for another
job" stands in for "a newer request from the same client": a client only ever wants the
analysis of the job it shows now.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field


class AnalyzeBusy(Exception):
    """The slot stayed taken by requests for the same job for the whole wait."""


class AnalyzeSuperseded(Exception):
    """A newer request for another job arrived while this one waited or ran."""


@dataclass
class Ticket:
    job_id: str
    cancelled: threading.Event = field(default_factory=threading.Event)

    def should_stop(self) -> bool:
        return self.cancelled.is_set()

    def check(self) -> None:
        if self.cancelled.is_set():
            raise AnalyzeSuperseded


class AnalyzeGate:
    POLL_S = 0.05

    def __init__(self, wait_s: float = 30.0) -> None:
        self.wait_s = wait_s
        self._slot = threading.Semaphore(1)
        self._lock = threading.Lock()
        self._pending: list[Ticket] = []

    @contextmanager
    def enter(self, job_id: str) -> Iterator[Ticket]:
        """Hold the analysis slot for `job_id`. Raises `AnalyzeBusy` after `wait_s`, or
        `AnalyzeSuperseded` if a request for another job arrives first. The body should
        call `ticket.check()` / pass `ticket.should_stop` to stop when superseded later."""
        ticket = Ticket(job_id)
        with self._lock:
            for other in self._pending:
                if other.job_id != job_id:
                    other.cancelled.set()
            self._pending.append(ticket)
        try:
            deadline = time.monotonic() + self.wait_s
            while not self._slot.acquire(timeout=self.POLL_S):
                ticket.check()
                if time.monotonic() >= deadline:
                    raise AnalyzeBusy
            try:
                ticket.check()
                yield ticket
            finally:
                self._slot.release()
        finally:
            with self._lock:
                self._pending.remove(ticket)

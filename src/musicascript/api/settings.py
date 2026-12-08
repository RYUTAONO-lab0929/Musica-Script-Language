"""Server limits and locations. Every value has a safe default; tests shrink them."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from musicascript.assets.config import home_dir
from musicascript.lang.parser import MAX_SOURCE_BYTES

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

# Music IR JSON is much larger than its source (one object per event), so the body limit is a
# multiple of the source limit. Source fields themselves are still capped at MAX_SOURCE_BYTES.
MAX_REQUEST_BYTES = 8 * MAX_SOURCE_BYTES

# Browser origins allowed by CORS: the local Nuxt dev server on any port, nothing remote.
LOCAL_ORIGIN_REGEX = r"^http://(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$"


def default_jobs_dir() -> Path:
    return home_dir() / "api" / "jobs"


@dataclass(frozen=True)
class Settings:
    jobs_dir: Path = field(default_factory=default_jobs_dir)
    max_request_bytes: int = MAX_REQUEST_BYTES
    max_prompt_chars: int = 4000
    max_running_jobs: int = 2
    max_pending_jobs: int = 8  # queued + running; more is refused with 429
    # Wall-clock limits for a whole job, enforced by killing its worker process.
    # The renderer has its own 600 s limit; the job limit adds process start-up and export.
    render_timeout_s: float = 660.0
    compose_timeout_s: float = 1800.0
    allowed_hosts: tuple[str, ...] = LOOPBACK_HOSTS
    cors_origin_regex: str = LOCAL_ORIGIN_REGEX

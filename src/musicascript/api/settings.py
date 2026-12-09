"""Server limits and locations. Every value has a safe default; tests shrink them."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from musicascript.assets.config import home_dir
from musicascript.lang.parser import MAX_SOURCE_BYTES

from .library import default_evidence_dir

# IPv6 loopback is not offered: Starlette's Host check cannot parse "[::1]:port".
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")

# Providers that call an LLM. A request alone can never enable them: the server operator must
# list them (`musica serve --allow-provider NAME`). rule-based is always available.
AI_PROVIDERS = ("claude-code", "anthropic", "openai")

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
    # Server-side opt-in for LLM providers (see AI_PROVIDERS). Default: none.
    enabled_providers: tuple[str, ...] = ()
    # Retention, applied on startup, on every submit and after every job: finished job dirs
    # beyond these limits are deleted, oldest first, and their history rows become `expired`.
    # None disables the byte or age limit. Submissions are refused (507) when the disk has
    # less than min_free_bytes free.
    max_retained_jobs: int = 50
    max_jobs_bytes: int | None = 4 * 1024**3
    job_ttl_s: float | None = 7 * 24 * 3600.0
    min_free_bytes: int = 1024**3
    # /analyze runs in the server process: one at a time, and the full `analyze` (float64,
    # whole file in memory) only for files up to this many samples (frames x channels).
    # The mix analysis computed by the job itself is reused instead.
    max_sync_analyze_samples: int = 2**21  # ~22 s stereo 48 kHz, ~0.3 GB peak
    # Plugin host for render jobs with `plugin.*` devices (#48). Tests only: a fake backend
    # ("module:Class") importable from `plugin_host_paths`. None: the real host for each
    # plugin format. Never settable by a request; confinement and timeouts apply either way.
    plugin_host_ref: str | None = None
    plugin_host_paths: tuple[str, ...] = ()
    # Audio-buffer budget of one render job (#188), checked before the renderer allocates
    # anything; equals runtime.standalone.renderer.DEFAULT_MAX_RENDER_BYTES (a test checks;
    # not imported here to keep numpy out of the settings). Server-side only, like the rest.
    max_render_bytes: int = 8 * 1024**3
    # History listing: largest page a client may ask for.
    max_history_page: int = 100
    allowed_hosts: tuple[str, ...] = LOOPBACK_HOSTS
    cors_origin_regex: str = LOCAL_ORIGIN_REGEX
    # Evidence reports (docs/evidence/*.md) shown by the Composer Library: only available when
    # the server runs from a source checkout. None: no reports.
    evidence_dir: Path | None = field(default_factory=default_evidence_dir)

    @property
    def history_path(self) -> Path:
        """Job history database, next to the jobs root (`<MUSICASCRIPT_HOME>/api/`)."""
        return self.jobs_dir.parent / "history.sqlite"

"""Confinement helpers shared by the processes that run untrusted or third-party code.

Used by the plugin worker (`musicascript.runtime.plugin.executor`, ADR-0005) and by the PDF
engravers (`musicascript.export.pdf`, #189). It is a leaf module: it depends on nothing in
the package, so `export` (which may import only `ir` and leaf modules) can use it too.

- `private_env`: an allow-listed environment whose HOME, TMPDIR and XDG_* point into a fresh
  directory; nothing else is inherited (no API keys, no tokens).
- `write_confined_profile`: a macOS `sandbox-exec` profile that allows reads, denies every file
  write outside one directory, denies outbound network and denies the preferences daemons.
- `probe_write_confinement` / `check`: run `sandbox-exec` with a profile and check that it
  starts, runs the command and really blocks a write outside the directory. Callers refuse to
  run anything (fail closed) when the probe fails.

Linux has no equivalent here yet: callers there get the private environment only.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
PROBE_TIMEOUT_S = 10.0
# `CFPreferences` / `NSUserDefaults` writes are performed by `cfprefsd` on the caller's behalf,
# outside any file-write rule; a plugin was seen creating its preferences file in the user's
# real Library that way (#48). Without the daemons, preference reads find nothing and writes
# are dropped.
CFPREFSD_SERVICES = (
    '(global-name "com.apple.cfprefsd.daemon") (global-name "com.apple.cfprefsd.agent")'
)
PRIVATE_DIRS = ("home", "tmp", "config", "cache", "data", "state")

Profile = Callable[[str], str]


def sb_quote(p: str) -> str:
    """A string literal for a sandbox profile."""
    return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_confined_profile(write_dir: str) -> str:
    """macOS sandbox profile: reads allowed; file writes only inside `write_dir` (and
    /dev/null); no outbound network; no lookup of the preferences daemons."""
    real = os.path.realpath(write_dir)
    return (
        "(version 1)\n(allow default)\n(deny file-write*)\n"
        f'(allow file-write* (subpath {sb_quote(real)}) (literal "/dev/null"))\n'
        "(deny network-outbound)\n"
        f"(deny mach-lookup {CFPREFSD_SERVICES})\n"
    )


def private_env(
    base: Path, names: Iterable[str] = (), prefixes: Iterable[str] = ()
) -> dict[str, str]:
    """An environment with only the variables named in `names` or starting with one of
    `prefixes` (copied from this process), plus HOME, TMPDIR and XDG_{CONFIG,CACHE,DATA,STATE}_HOME
    in new subdirectories of `base` (which must exist). Callers add PATH etc. themselves."""
    names, prefixes = tuple(names), tuple(prefixes)
    env = {
        k: v for k, v in os.environ.items() if k in names or (prefixes and k.startswith(prefixes))
    }
    for sub in PRIVATE_DIRS:
        (base / sub).mkdir()
    env.update(
        HOME=str(base / "home"),
        TMPDIR=str(base / "tmp") + os.sep,
        XDG_CONFIG_HOME=str(base / "config"),
        XDG_CACHE_HOME=str(base / "cache"),
        XDG_DATA_HOME=str(base / "data"),
        XDG_STATE_HOME=str(base / "state"),
    )
    return env


def probe_write_confinement(
    tool: str, profile: Profile, timeout: float = PROBE_TIMEOUT_S
) -> str | None:
    """Run `tool` with `profile` for a scratch directory and check that it (1) starts,
    (2) runs the confined command (a write inside the directory appears) and (3) blocks a
    write outside it. Returns None if all hold, else the reason."""
    if not os.path.isfile(tool) or not os.access(tool, os.X_OK):
        return "is not available"
    with tempfile.TemporaryDirectory(prefix="musicascript-sandbox-probe-") as t:
        job_dir, outside = Path(t) / "job", Path(t) / "outside"
        job_dir.mkdir()
        inside = job_dir / "inside"
        cmd = [tool, "-p", profile(str(job_dir)), "/usr/bin/touch", str(inside), str(outside)]
        try:
            proc = subprocess.run(
                cmd,
                cwd=job_dir,
                env={"PATH": "/usr/bin:/bin"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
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


_lock = threading.Lock()
_cache: dict[tuple[str, Profile], str | None] = {}


def check(tool: str, profile: Profile) -> str | None:
    """`probe_write_confinement`, run once per (tool path, profile) and process. Returns
    None if confinement works, else why not."""
    with _lock:
        key = (tool, profile)
        if key not in _cache:
            _cache[key] = probe_write_confinement(tool, profile)
        return _cache[key]

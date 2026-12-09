"""Confinement helpers shared by the processes that run untrusted or third-party code.

Used by the plugin worker (`musicascript.runtime.plugin.executor`, ADR-0005) and by the PDF
engravers (`musicascript.export.pdf`, #189). It is a leaf module: it depends on nothing in
the package, so `export` (which may import only `ir` and leaf modules) can use it too.

- `private_env`: an allow-listed environment whose HOME, TMPDIR and XDG_* point into a fresh
  directory; nothing else is inherited (no API keys, no tokens).
- `confined_profile` / `write_confined_profile`: a macOS `sandbox-exec` profile that allows
  reads, denies every file write outside one directory, denies outbound network and denies
  the Mach services in `DENIED_MACH_SERVICES` (the one list both callers use).
- `absolute_path` / `which_absolute`: PATH without relative entries, and executable lookup
  that therefore always yields an absolute path (#192 L8/L10).
- `probe_write_confinement` / `check`: run `sandbox-exec` with a profile and check that it
  starts, runs the command, really blocks a write outside the directory and really blocks a
  `mach-lookup` (a preferences write through cfprefsd), with a positive control: the same
  write without the `mach-lookup` rule must succeed (#211). Callers refuse to run anything
  (fail closed) when the probe fails.

This confinement protects against accidents (a plugin or engraver saving settings into the
user's Library, phoning home, touching the clipboard), not against malicious code: reads
are not confined, many Mach services (e.g. LaunchServices) and, for plugins, Unix-domain
sockets stay reachable. Only trusted plugins and engravers should be installed
(docs/SECURITY.md, ADR-0005).

Linux has no equivalent here yet: callers there get the private environment only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
DEFAULTS = "/usr/bin/defaults"  # the probe's preferences writer (macOS)
PROBE_TIMEOUT_S = 10.0
# `CFPreferences` / `NSUserDefaults` writes are performed by `cfprefsd` on the caller's behalf,
# outside any file-write rule; a plugin was seen creating its preferences file in the user's
# real Library that way (#48). Without the daemons, preference reads find nothing and writes
# are dropped.
CFPREFSD_SERVICES = (
    '(global-name "com.apple.cfprefsd.daemon") (global-name "com.apple.cfprefsd.agent")'
)
# Every Mach service a confined process may not look up (#190). This is the single list used
# by the plugin worker and the engraver profiles. A denied lookup fails with
# BOOTSTRAP_NOT_PRIVILEGED (1100) and no message ever reaches the service.
# - cfprefsd: see above (#48).
# - pasteboard (`com.apple.pasteboard.1`, `.find`, ...): clipboard reads and writes.
# - nsurlsessiond: networking that the daemon does on the caller's behalf, outside the
#   `network-outbound` rule.
# - securityd (`com.apple.SecurityServer`): keychain items written for the real user.
# - mDNSResponder (`com.apple.dnssd.service`): DNS lookups are a channel out even with IP
#   denied. Its Unix socket is covered by `MDNS_SOCKET` in the profile's network rules.
# Evaluated and *not* denied (#190): LaunchServices (`com.apple.lsd.*`,
# `com.apple.coreservices.launchservicesd`): with it denied the real MuseScore 4 wrote no
# PDF at all; AppKit-based plugins likely depend on it too. distnoted stays allowed.
DENIED_MACH_SERVICES = (
    CFPREFSD_SERVICES,
    '(global-name-prefix "com.apple.pasteboard.")',
    '(global-name "com.apple.nsurlsessiond")',
    '(global-name "com.apple.SecurityServer")',
    '(global-name "com.apple.dnssd.service")',
)
MDNS_SOCKET = "/private/var/run/mDNSResponder"
# `network-outbound` filters: the engravers need no network at all; the plugin worker keeps
# Unix-domain sockets (only IP and the mDNSResponder socket are denied), which hosts and
# frameworks use for local IPC.
DENY_ALL_NETWORK = "(deny network-outbound)\n"
DENY_IP_NETWORK = (
    f'(deny network-outbound (remote ip))\n(deny network-outbound (literal "{MDNS_SOCKET}"))\n'
)
PRIVATE_DIRS = ("home", "tmp", "config", "cache", "data", "state")

Profile = Callable[[str], str]


def sb_quote(p: str) -> str:
    """A string literal for a sandbox profile."""
    return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'


def confined_profile(write_dir: str, network: str) -> str:
    """macOS sandbox profile: reads allowed; file writes only inside `write_dir` (and
    /dev/null); the `network` rules (DENY_ALL_NETWORK or DENY_IP_NETWORK); no lookup of the
    Mach services in DENIED_MACH_SERVICES. Everything else stays allowed."""
    real = os.path.realpath(write_dir)
    return (
        "(version 1)\n(allow default)\n(deny file-write*)\n"
        f'(allow file-write* (subpath {sb_quote(real)}) (literal "/dev/null"))\n'
        f"{network}"
        f"(deny mach-lookup {' '.join(DENIED_MACH_SERVICES)})\n"
    )


def write_confined_profile(write_dir: str) -> str:
    """The engraver profile: `confined_profile` with all outbound network denied."""
    return confined_profile(write_dir, DENY_ALL_NETWORK)


def absolute_path(path: str | None = None) -> str:
    """`path` (default: this process's PATH) with every relative entry removed, including
    the empty entry, which POSIX reads as the current directory (#192 L8/L10). A relative
    entry would resolve against whatever directory a lookup or a child process runs in."""
    raw = os.environ.get("PATH", os.defpath) if path is None else path
    return os.pathsep.join(d for d in raw.split(os.pathsep) if d and os.path.isabs(d))


def which_absolute(name: str) -> str | None:
    """`shutil.which(name)` over the absolute PATH entries only, so the result is always an
    absolute path (or None). Resolve once and run that path; never look the name up again."""
    found = shutil.which(name, path=absolute_path())
    return os.path.abspath(found) if found else None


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


def _run_probe(cmd: list[str], cwd: Path, home: Path, timeout: float) -> int | str:
    """Run one probe command; its exit code, or why it could not be run."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            # a temporary HOME: nothing the probe runs can resolve the user's own Library
            env={"PATH": "/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(home) + os.sep},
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
    return proc.returncode


def probe_write_confinement(
    tool: str, profile: Profile, timeout: float = PROBE_TIMEOUT_S
) -> str | None:
    """Run `tool` with `profile` for a scratch directory and check that it (1) starts,
    (2) runs the confined command (a write inside the directory appears), (3) blocks a
    write outside it and (4) enforces the `mach-lookup` denies: a preferences write to a
    throwaway plist *inside* the directory must not appear. The sandboxed process itself may
    write there, so only cfprefsd (which runs outside the sandbox) can create that file, and
    only if the lookup of its service was allowed. (5) As a positive control, the same write
    under the profile minus its `mach-lookup` rule must create its plist; otherwise (4) proves
    nothing and the probe fails. Everything happens in a temporary
    directory with a temporary HOME; `~/Library` is never touched. Returns None if all hold,
    else the reason (callers then refuse to run anything: fail closed)."""
    if not os.path.isfile(tool) or not os.access(tool, os.X_OK):
        return "is not available"
    with tempfile.TemporaryDirectory(prefix="musicascript-sandbox-probe-") as t:
        job_dir, outside = Path(t) / "job", Path(t) / "outside"
        home = job_dir / "home"
        home.mkdir(parents=True)
        inside = job_dir / "inside"
        prof = profile(str(job_dir))
        touch = [tool, "-p", prof, "/usr/bin/touch", str(inside), str(outside)]
        code = _run_probe(touch, job_dir, home, timeout)
        if isinstance(code, str):
            return code
        if outside.exists():
            return "did not block a write outside the job directory"
        if not inside.exists():
            return f"did not run the confined command (exit {code})"
        if not os.access(DEFAULTS, os.X_OK):
            return f"cannot be checked for its Mach service denies ({DEFAULTS} is missing)"
        prefs = job_dir / "musicascript-probe.plist"
        write = [tool, "-p", prof, DEFAULTS, "write", str(prefs), "probe", "-int", "1"]
        code = _run_probe(write, job_dir, home, timeout)
        if isinstance(code, str):
            return code
        if prefs.exists():
            return "did not block a Mach service lookup (a preferences write through cfprefsd)"
        # Positive control (#211): `defaults` exits 0 under the deny too, so a missing file
        # alone cannot tell "denied" from "the writer silently did nothing". Run the same
        # write under the profile without its `mach-lookup` rule; that plist must appear.
        control = job_dir / "musicascript-probe-control.plist"
        open_prof = without_mach_denies(prof)
        write = [tool, "-p", open_prof, DEFAULTS, "write", str(control), "probe", "-int", "1"]
        code = _run_probe(write, job_dir, home, timeout)
        if isinstance(code, str):
            return code
        if not control.exists():
            return (
                "cannot be checked for its Mach service denies (the preferences write did not "
                f"appear even without them; exit {code})"
            )
    return None


def without_mach_denies(profile_text: str) -> str:
    """`profile_text` minus every `(deny mach-lookup ...)` line: the probe's positive control
    (file writes stay confined, so the control write can only land inside the job dir)."""
    return "".join(
        ln
        for ln in profile_text.splitlines(keepends=True)
        if not ln.startswith("(deny mach-lookup")
    )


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

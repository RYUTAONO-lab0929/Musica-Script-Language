"""PDF score through an engraver that is already installed. Nothing is ever installed.

Engravers are looked up on PATH, in this order:
- MuseScore command line (`mscore`, `mscore4portable`, `musescore`, `musescore4`):
  `<exe> -o out.pdf in.musicxml` (on Linux: `QT_QPA_PLATFORM=offscreen`).
- LilyPond (`musicxml2ly` + `lilypond`): MusicXML -> .ly -> PDF.

The engraver reads the MusicXML this package wrote; its own layout decisions (and how it
displays fractional alterations) are outside our control. Processes run without a shell,
with a timeout, in a temporary directory; only the final PDF is returned to the caller, which
writes it. Each engraver runs in its own process group, and that whole group is killed when the
command ends, however it ends (normal exit, error, timeout, early stop), so helper processes
an engraver started never outlive it.

Hung engravers (#210). MuseScore 4 was observed to write a complete PDF and then never exit.
While the command that produces the final PDF runs, the PDF is watched: once it is complete
(`_is_pdf`) and unchanged (size and mtime) for `SETTLE_S`, the engraver is stopped and the PDF
kept with a warning. A file that is still growing, or has no trailer yet, is never accepted,
so a slow engraver that is still writing runs on up to the timeout. If the timeout fires and
the PDF is complete, it is kept with a warning too; otherwise the export fails as before.

Confinement (#189). The MusicXML carries text that may come from an LLM or from someone
else's IR (titles, part names, lyrics), and LilyPond executes Scheme embedded in its input,
so the engravers are confined like the plugin worker (shared helpers in `musicascript.confine`):

- environment: an allow-list only (PATH, LANG, LC_*), with HOME, TMPDIR and XDG_* in fresh
  directories inside the temporary work directory; no API keys, no other variables;
- macOS: every engraver process runs under `sandbox-exec` with a profile that allows reads
  (the engravers need their own installations) but denies file writes outside the work
  directory, all outbound network and the Mach services in `confine.DENIED_MACH_SERVICES`
  (preferences, clipboard, nsurlsessiond, keychain, DNS). This protects against accidents,
  not against a hostile engraver install (docs/SECURITY.md). A probe checks
  that this really works before the first PDF; if it does not, no engraver is started and
  the PDF result fails with "engraver confinement unavailable" (fail closed). The other
  formats are unaffected;
- Linux: the allow-listed environment and private HOME only; there is no write or network
  sandbox there yet (documented gap, docs/SECURITY.md);
- LilyPond additionally gets `-dsafe` when `lilypond -dhelp` (run under the same
  confinement) lists a `safe` option. Recent LilyPond releases no longer offer it; it is an
  extra layer only, never relied on alone.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Literal, NamedTuple

from musicascript import confine

from .result import FormatResult

MUSESCORE_NAMES = ("mscore", "mscore4portable", "musescore", "musescore4")
TIMEOUT_S = 180.0
SAFE_PROBE_TIMEOUT_S = 60.0
# early completion (#210): a complete PDF unchanged this long means the engraver is done
SETTLE_S = 2.0
POLL_S = 0.25
# sandbox-exec confinement (macOS only); module attributes so that tests can switch them
CONFINE = sys.platform == "darwin"
SANDBOX_EXEC = confine.SANDBOX_EXEC
ENV_NAMES = ("PATH", "LANG")  # PATH as is: musicxml2ly / mscore wrappers find their runtime
ENV_PREFIXES = ("LC_",)
_SAFE_OPTION = re.compile(r"^\s*safe\s", re.MULTILINE)
_safe_cache: dict[tuple[str, int, int], bool] = {}


# An absolute path runs to the end of the line or to a delimiter; spaces are included
# (e.g. "Application Support"), so trailing words may be over-redacted, never under-redacted.
_ABS_PATH = re.compile(r"(?:[A-Za-z]:)?[/\\][^\n:|'\"()\[\]<>]*")


def _stderr_tail(err: bytes, tmp: str) -> str:
    """Last lines of an engraver's stderr, with local paths removed (the report is publishable)."""
    text = err.decode(errors="replace").replace(tmp, "<tmp>")
    home = os.path.expanduser("~")
    if home not in ("", "/", "~"):
        text = text.replace(home, "<home>")
    lines = [ln for ln in text.strip().splitlines() if ln.strip()][-3:]
    return " | ".join(_ABS_PATH.sub("<path>", ln) for ln in lines)


def _is_pdf(p: Path) -> bool:
    """A file that starts like a PDF and has a cross-reference pointer and end-of-file marker."""
    if not p.is_file() or p.is_symlink():
        return False
    data = p.read_bytes()
    tail = data[-2048:]
    return data[:5] == b"%PDF-" and b"startxref" in tail and b"%%EOF" in tail


def _killed_by_signal(code: int) -> bool:
    """Negative = killed by a signal (subprocess); >= 128 = a shell/wrapper reporting one."""
    return code < 0 or code >= 128


class _Run(NamedTuple):
    code: int
    output: bytes  # stderr, with stdout merged into it if `with_stdout`
    # None: the process exited by itself. "settled": stopped because the watched PDF was
    # complete and unchanged for SETTLE_S. "timeout": stopped at the timeout, PDF complete.
    stopped: Literal["settled", "timeout"] | None = None


def _file_state(p: Path) -> tuple[int, int] | None:
    """(size, mtime) of a regular file (not a symlink), else None."""
    try:
        st = p.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return st.st_size, st.st_mtime_ns


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # the group is already gone


def _wait(
    proc: subprocess.Popen[bytes], limit: float, pdf: Path | None
) -> Literal["settled", "timeout"] | None:
    """Wait for `proc` to exit (None), up to `limit` s ("timeout"). If `pdf` is given, poll
    it and return "settled" as soon as it is complete and has not changed for SETTLE_S."""
    deadline = time.monotonic() + limit
    seen: tuple[int, int] | None = None
    since = 0.0
    while True:
        left = deadline - time.monotonic()
        try:
            proc.wait(timeout=max(0.0, left if pdf is None else min(POLL_S, left)))
            return None
        except subprocess.TimeoutExpired:
            pass
        now = time.monotonic()
        if now >= deadline:
            return "timeout"
        if pdf is None:
            continue  # woke up early: wait for the rest
        state = _file_state(pdf)
        if state != seen:
            seen, since = state, now
        elif state is not None and now - since >= SETTLE_S and _is_pdf(pdf):
            return "settled"


def _run(
    cmd: list[str],
    cwd: str,
    env: dict[str, str],
    timeout: float | None = None,
    with_stdout: bool = False,
    pdf: Path | None = None,
) -> _Run:
    """Run without a shell in its own process group and kill that whole group when the
    command ends, so helper processes an engraver started do not outlive it. With `pdf`
    (only for the command that writes the final PDF), stop early once that PDF is complete
    and settled, and keep it at the timeout if it is complete (#210). Raises TimeoutExpired
    otherwise.

    Output goes to a temporary file, not a pipe: nothing has to be drained while polling,
    and a helper process that inherited the descriptor cannot keep us waiting."""
    limit = TIMEOUT_S if timeout is None else timeout
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log if with_stdout else subprocess.DEVNULL,
            stderr=log,
            start_new_session=True,
        )
        try:
            stopped = _wait(proc, limit, pdf)
        finally:
            # A stopped engraver is not reaped yet, so its pid (= the group id) is still
            # ours. After a normal exit it is reaped; the group id stays reserved while any
            # member lives, and if none does the kill finds nothing.
            _kill_group(proc)
            proc.wait()
        log.seek(0)
        output = log.read()
    if stopped == "timeout" and (pdf is None or not _is_pdf(pdf)):
        raise subprocess.TimeoutExpired(cmd, limit, output=output)
    return _Run(proc.returncode, output, stopped)


def confinement_problem() -> str | None:
    """None if engravers can run confined here, else why not. On macOS this is the
    sandbox-exec probe (once per process); elsewhere there is no sandbox to probe."""
    if not CONFINE:
        return None
    return confine.check(SANDBOX_EXEC, confine.write_confined_profile)


def _confined(cmd: list[str], work: str) -> list[str]:
    """`cmd` under sandbox-exec (writes only in `work`) when confinement applies."""
    if not CONFINE:
        return cmd
    return [SANDBOX_EXEC, "-p", confine.write_confined_profile(work), *cmd]


def engraver_env(work: Path) -> dict[str, str]:
    """The allow-listed environment of an engraver; its private dirs are created in `work`."""
    env = confine.private_env(work, ENV_NAMES, ENV_PREFIXES)
    if sys.platform.startswith("linux"):
        env["QT_QPA_PLATFORM"] = "offscreen"  # DISPLAY is not passed; macOS ships only "cocoa"
    return env


def lilypond_has_safe_mode(lilypond: str, work: str, env: dict[str, str]) -> bool:
    """Whether this LilyPond lists the `safe` option in `lilypond -dhelp` (asked under the
    same confinement as the engraving; cached per executable, size and mtime). False if it
    cannot be asked."""
    try:
        st = os.stat(lilypond)
    except OSError:
        return False
    key = (os.path.realpath(lilypond), st.st_size, st.st_mtime_ns)
    if key not in _safe_cache:
        try:
            out = _run(
                _confined([lilypond, "-dhelp"], work),
                work,
                env,
                timeout=SAFE_PROBE_TIMEOUT_S,
                with_stdout=True,
            ).output
        except (OSError, subprocess.TimeoutExpired):
            return False  # not cached: it may answer next time
        _safe_cache[key] = bool(_SAFE_OPTION.search(out.decode(errors="replace")))
    return _safe_cache[key]


def find_engraver() -> tuple[str, list[str]] | None:
    """(engraver name, executables) of the first engraver found on PATH, or None."""
    for name in MUSESCORE_NAMES:
        exe = shutil.which(name)
        if exe:
            return "musescore", [exe]
    ly, m2l = shutil.which("lilypond"), shutil.which("musicxml2ly")
    if ly and m2l:
        return "lilypond", [m2l, ly]
    return None


def export_pdf(musicxml: bytes) -> tuple[bytes | None, FormatResult]:
    """Engrave `musicxml`; returns the PDF bytes (the caller writes them) and the result."""
    res = FormatResult("pdf", "written")
    found = find_engraver()
    if found is None:
        res.status = "skipped"
        res.reason = (
            "no engraver found on PATH (looked for "
            + ", ".join(MUSESCORE_NAMES)
            + ", or lilypond with musicxml2ly); install one yourself to get a PDF. "
            "The MusicXML export can be opened in any notation program"
        )
        return None, res
    name, exes = found
    why = confinement_problem()
    if why is not None:
        res.status = "failed"
        res.reason = (
            f"engraver confinement unavailable: sandbox-exec {why}; the {name} engraver is "
            "not run unconfined, so no PDF was written. The MusicXML export can be opened in "
            "any notation program"
        )
        return None, res
    safe: bool | None = None
    with tempfile.TemporaryDirectory(prefix="musica-pdf-") as tmp:
        env = engraver_env(Path(tmp))
        src = Path(tmp) / "score.musicxml"
        src.write_bytes(musicxml)
        pdf = Path(tmp) / "score.pdf"
        if name == "musescore":
            cmds = [[exes[0], "-o", str(pdf), str(src)]]
        else:
            ly = Path(tmp) / "score.ly"
            safe = lilypond_has_safe_mode(exes[1], tmp, env)
            cmds = [
                [exes[0], "--output", str(ly), str(src)],
                [exes[1], *(["-dsafe"] if safe else []), "--pdf"]
                + ["-o", str(Path(tmp) / "score"), str(ly)],
            ]
        for i, cmd in enumerate(cmds):
            last = i == len(cmds) - 1
            try:
                code, err, stopped = _run(_confined(cmd, tmp), tmp, env, pdf=pdf if last else None)
            except (OSError, subprocess.TimeoutExpired) as e:
                res.status = "failed"
                res.reason = f"{name} engraver did not run to completion: {type(e).__name__}"
                return None, res
            if stopped is not None:
                # MuseScore 4 was observed to hang after writing a complete PDF (#210)
                when = (
                    f"{SETTLE_S:g} s after writing a complete PDF"
                    if stopped == "settled"
                    else f"within the {TIMEOUT_S:g} s timeout"
                )
                tail = _stderr_tail(err, tmp)
                res.warnings.append(
                    f"{name} did not exit {when}; it was stopped and the complete PDF kept"
                    + (f" ({tail})" if tail else "")
                )
                continue
            if code == 0:
                continue
            msg = f"{name} exited with code {code}: {_stderr_tail(err, tmp)}"
            if last and _killed_by_signal(code) and _is_pdf(pdf):
                # MuseScore 4 on macOS was observed to abort during shutdown after writing
                res.warnings.append(
                    msg + " (killed by a signal after writing a complete PDF; kept)"
                )
                continue
            res.status = "failed"
            res.reason = msg
            return None, res
        if not _is_pdf(pdf):
            res.status = "failed"
            res.reason = f"{name} finished but produced no complete PDF"
            return None, res
        data = pdf.read_bytes()
    res.details = {
        "engraver": name,
        "input": "MusicXML written by this exporter",
        "confinement": (
            "sandbox-exec (writes only in a temp work dir, no outbound network), "
            "allow-listed env, temp HOME"
            if CONFINE
            else "allow-listed env, temp HOME (no write sandbox on this platform)"
        ),
    }
    if safe is not None:
        res.details["lilypond_safe_mode"] = safe
    return data, res

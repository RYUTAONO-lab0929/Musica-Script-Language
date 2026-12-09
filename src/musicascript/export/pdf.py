"""PDF score through an engraver that is already installed. Nothing is ever installed.

Engravers are looked up on the absolute PATH entries (relative ones, including the empty entry,
are ignored, #192 L8/L10) and run by that absolute path, in this order:
- MuseScore command line (`mscore`, `mscore4portable`, `musescore`, `musescore4`):
  `<exe> -o out.pdf in.musicxml` (on Linux: `QT_QPA_PLATFORM=offscreen`).
- LilyPond (`musicxml2ly` + `lilypond`): MusicXML -> .ly -> PDF.

The engraver reads the MusicXML this package wrote; its own layout decisions (and how it
displays fractional alterations) are outside our control. Processes run without a shell,
with a timeout, in a temporary directory; only the final PDF is returned to the caller, which
writes it. Each engraver runs in its own process group, and that whole group is killed when the
command ends, however it ends (normal exit, error, timeout, early stop), so helper processes
an engraver started never outlive it. The group is killed while its leader is still unreaped
(#218): the leader's exit is detected without reaping it (kqueue `NOTE_EXIT` on macOS/BSD,
`waitid(WNOWAIT)` on Linux), so its pid, which is the group id, cannot have been reused by an
unrelated process group when `killpg` runs. Only the last `LOG_TAIL_BYTES` of an engraver's
output are ever read into memory.

The final PDF is read safely (#192 L9): it must be a regular file with a single link (no
symlink, no hard link to some other file the user can read), it is opened with `O_NOFOLLOW`
and checked again on the open descriptor, and it may be at most `MAX_PDF_BYTES`.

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

import errno
import os
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any, Literal, NamedTuple

from musicascript import confine

from .result import FormatResult

MUSESCORE_NAMES = ("mscore", "mscore4portable", "musescore", "musescore4")
TIMEOUT_S = 180.0
SAFE_PROBE_TIMEOUT_S = 60.0
# Early completion (#210): a complete PDF unchanged this long means the engraver is done.
# Assumption (#218): MuseScore and LilyPond write the PDF once, front to back, with the trailer
# (`startxref` ... `%%EOF`) last. An engraver that paused for longer than SETTLE_S with a
# complete-looking file and then rewrote it, or appended an incremental update after such a
# pause, would be stopped early and its first version kept; neither engraver was seen doing
# that. A file that keeps changing is never accepted. The trailer is checked only when the
# file's size or mtime changed since the last check, never on every poll.
SETTLE_S = 2.0
POLL_S = 0.25
# Linux fallback without kqueue: how often `waitid(WNOWAIT)` is asked whether the leader exited
EXIT_POLL_S = 0.02
# Engraver output (#218): only the last LOG_TAIL_BYTES are read (enough for the error lines we
# report), so an output flood costs temporary disk space until the timeout, never memory. The
# `lilypond -dhelp` probe needs its output from the start: it reads at most PROBE_OUTPUT_MAX.
# RLIMIT_FSIZE is deliberately not set: it would also cap the PDF and the engraver's own
# temporary files (a large score could hit it and die of SIGXFSZ), and it needs a `preexec_fn`,
# which is unsafe in the threaded API server.
LOG_TAIL_BYTES = 64 * 1024
PROBE_OUTPUT_MAX = 1024 * 1024
# The largest PDF returned (#192 L9). Engraved scores are typically well below 10 MiB, even
# long orchestral ones stay far below this; the whole file is held in memory and written by
# the caller, so the cap also bounds that.
MAX_PDF_BYTES = 128 * 1024 * 1024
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


class _PdfRejected(Exception):
    """The engraver's output is not a file we return (the message has no paths in it)."""


def _open_pdf(p: Path) -> tuple[int, int]:
    """(descriptor, size) of `p` opened read-only without following a symlink. Raises
    FileNotFoundError if it is missing and _PdfRejected unless it is a regular file with one
    link and at most MAX_PDF_BYTES. Every check that matters is made on the descriptor."""
    if not stat.S_ISREG(os.lstat(p).st_mode):
        raise _PdfRejected("is not a regular file (a symlink or a special file)")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(p, flags)
    except OSError as e:
        if e.errno == errno.ELOOP:  # replaced by a symlink after the lstat
            raise _PdfRejected("is not a regular file (a symlink or a special file)") from None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _PdfRejected("is not a regular file (a symlink or a special file)")
        if st.st_nlink != 1:
            raise _PdfRejected("has other hard links")
        if st.st_size > MAX_PDF_BYTES:
            raise _PdfRejected(f"is larger than the {MAX_PDF_BYTES} byte cap")
    except BaseException:
        os.close(fd)
        raise
    return fd, st.st_size


def _read_pdf(p: Path) -> bytes:
    """The whole PDF at `p`, read through `_open_pdf` (same errors)."""
    fd, _ = _open_pdf(p)
    with os.fdopen(fd, "rb") as f:
        data = f.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:  # grew after the check
        raise _PdfRejected(f"is larger than the {MAX_PDF_BYTES} byte cap")
    return data


def _complete(head: bytes, tail: bytes) -> bool:
    """Starts like a PDF; the last 2 KiB hold a cross-reference pointer and end-of-file marker."""
    return head[:5] == b"%PDF-" and b"startxref" in tail and b"%%EOF" in tail


def _is_pdf(p: Path) -> bool:
    """Whether `p` is a PDF we would return and looks complete. Reads only its first bytes
    and its last 2 KiB."""
    try:
        fd, size = _open_pdf(p)
    except (OSError, _PdfRejected):
        return False
    try:
        return _complete(os.pread(fd, 5, 0), os.pread(fd, 2048, max(0, size - 2048)))
    except OSError:
        return False
    finally:
        os.close(fd)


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


# `os.waitid` (Linux); absent on macOS, where kqueue is used. Looked up once; tests may patch it.
_WAITID: Callable[[int, int, int], object] | None = getattr(os, "waitid", None)


class _Leader:
    """The engraver process, the leader of its own process group. Its exit is detected
    without reaping it (#218), so that its pid, which is the group id, stays reserved until
    the group has been killed; only then is it reaped.

    - kqueue (macOS, BSD): `KQ_FILTER_PROC` / `NOTE_EXIT`.
    - waitid (Linux): `waitid(P_PID, pid, WEXITED | WNOWAIT | WNOHANG)`, polled every EXIT_POLL_S.
    - neither (no such platform is supported): plain `Popen.wait`, which reaps; the group is
      then not killed at all, because its id may already belong to someone else."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self.proc = proc
        self.exited = False
        self.reaped = False  # reaped by `Popen.wait` (fallback) or by someone else
        self._kq: Any = None  # select.kqueue, which typeshed has only on BSD/macOS
        self._started = False

    def _start(self) -> None:
        self._started = True
        if sys.platform == "linux":  # no kqueue (and mypy skips the rest there)
            return
        if not hasattr(select, "kqueue"):
            return
        self._kq = select.kqueue()
        ev = select.kevent(
            self.proc.pid,
            filter=select.KQ_FILTER_PROC,
            flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
            fflags=select.KQ_NOTE_EXIT,
        )
        try:
            got = self._kq.control([ev], 1, 0)
        except ProcessLookupError:
            got = []
            self.exited = True  # already a zombie: it is our unreaped child
        for e in got:
            # NOTE_EXIT at once, or EV_ERROR with ESRCH: it has already exited (a zombie)
            if e.flags & select.KQ_EV_ERROR and e.data not in (0, errno.ESRCH):
                raise OSError(e.data, os.strerror(e.data))
            self.exited = True

    def wait(self, timeout: float) -> bool:
        """True once the leader has exited (not reaped), False after `timeout` s."""
        if not self._started:
            self._start()
        if self.exited:
            return True
        timeout = max(0.0, timeout)
        if self._kq is not None:
            self.exited = bool(self._kq.control(None, 1, timeout))
        elif _WAITID is not None:
            self.exited = self._waitid(timeout)
        else:
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return False
            self.exited = self.reaped = True
        return self.exited

    def _waitid(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            try:
                flags = os.WEXITED | os.WNOWAIT | os.WNOHANG
                if _WAITID is not None and _WAITID(os.P_PID, self.proc.pid, flags) is not None:
                    return True
            except ChildProcessError:  # reaped behind our back: never kill its group
                self.reaped = True
                return True
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(EXIT_POLL_S, left))

    def kill_group_and_reap(self) -> None:
        """SIGKILL the whole group while the leader is unreaped (so the group id is still
        ours, whether or not the leader has exited), then reap the leader."""
        if self._kq is not None:
            self._kq.close()
        if not self.reaped and self.proc.returncode is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass  # macOS: EPERM for a group whose only member is the exited leader
        self.proc.wait()


def _wait(leader: _Leader, limit: float, pdf: Path | None) -> Literal["settled", "timeout"] | None:
    """Wait for the leader to exit (None), up to `limit` s ("timeout"). If `pdf` is given,
    poll it and return "settled" as soon as it is complete and has not changed for SETTLE_S.
    The leader is never reaped here."""
    deadline = time.monotonic() + limit
    seen: tuple[int, int] | None = None
    checked: tuple[int, int] | None = None
    since = 0.0
    while True:
        left = deadline - time.monotonic()
        if leader.wait(left if pdf is None else min(POLL_S, left)):
            return None
        now = time.monotonic()
        if now >= deadline:
            return "timeout"
        if pdf is None:
            continue  # woke up early: wait for the rest
        state = _file_state(pdf)
        if state != seen:
            seen, since = state, now
        elif state is not None and state != checked and now - since >= SETTLE_S:
            # read the trailer once per stable state, not on every poll (#218)
            checked = state
            if _is_pdf(pdf):
                return "settled"


def _read_log(log: IO[bytes], from_start: bool) -> bytes:
    """The last LOG_TAIL_BYTES of `log`, or with `from_start` its first PROBE_OUTPUT_MAX."""
    if from_start:
        log.seek(0)
        return log.read(PROBE_OUTPUT_MAX)
    size = os.fstat(log.fileno()).st_size
    log.seek(max(0, size - LOG_TAIL_BYTES))
    return log.read(LOG_TAIL_BYTES)


def _run(
    cmd: list[str],
    cwd: str,
    env: dict[str, str],
    timeout: float | None = None,
    with_stdout: bool = False,
    pdf: Path | None = None,
    output_from_start: bool = False,
) -> _Run:
    """Run without a shell in its own process group and kill that whole group when the
    command ends, so helper processes an engraver started do not outlive it. With `pdf`
    (only for the command that writes the final PDF), stop early once that PDF is complete
    and settled, and keep it at the timeout if it is complete (#210). Raises TimeoutExpired
    otherwise.

    Output goes to a temporary file, not a pipe: nothing has to be drained while polling,
    and a helper process that inherited the descriptor cannot keep us waiting. Only its tail
    is read back (`_read_log`; the start with `output_from_start`)."""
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
        leader = _Leader(proc)
        try:
            stopped = _wait(leader, limit, pdf)
        finally:
            leader.kill_group_and_reap()
        output = _read_log(log, output_from_start)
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
    if "PATH" in env:  # a relative entry would resolve inside the work dir (#192 L10)
        env["PATH"] = confine.absolute_path(env["PATH"])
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
                output_from_start=True,
            ).output
        except (OSError, subprocess.TimeoutExpired):
            return False  # not cached: it may answer next time
        _safe_cache[key] = bool(_SAFE_OPTION.search(out.decode(errors="replace")))
    return _safe_cache[key]


def find_engraver() -> tuple[str, list[str]] | None:
    """(engraver name, absolute executable paths) of the first engraver found on the absolute
    PATH entries, or None. Resolved once per export; the commands run these paths."""
    for name in MUSESCORE_NAMES:
        exe = confine.which_absolute(name)
        if exe:
            return "musescore", [exe]
    ly, m2l = confine.which_absolute("lilypond"), confine.which_absolute("musicxml2ly")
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
        try:
            data: bytes | None = _read_pdf(pdf)
        except FileNotFoundError:
            data = None
        except _PdfRejected as e:  # e.g. a symlink to another PDF (#192 L9)
            res.status = "failed"
            res.reason = f"{name} output rejected: the PDF {e}"
            return None, res
        except OSError as e:
            res.status = "failed"
            res.reason = f"{name} output could not be read: {type(e).__name__}"
            return None, res
        if data is None or not _complete(data[:5], data[-2048:]):
            res.status = "failed"
            res.reason = f"{name} finished but produced no complete PDF"
            return None, res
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

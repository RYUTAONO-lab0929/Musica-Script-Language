"""PDF score through an engraver that is already installed. Nothing is ever installed.

Engravers are looked up on PATH, in this order:
- MuseScore command line (`mscore`, `mscore4portable`, `musescore`, `musescore4`):
  `<exe> -o out.pdf in.musicxml` (on Linux: `QT_QPA_PLATFORM=offscreen`).
- LilyPond (`musicxml2ly` + `lilypond`): MusicXML -> .ly -> PDF.

The engraver reads the MusicXML this package wrote; its own layout decisions (and how it
displays fractional alterations) are outside our control. Processes run without a shell,
with a timeout (killing the engraver's whole process group), in a temporary directory; only
the final PDF is returned to the caller, which writes it.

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
import subprocess
import sys
import tempfile
from pathlib import Path

from musicascript import confine

from .result import FormatResult

MUSESCORE_NAMES = ("mscore", "mscore4portable", "musescore", "musescore4")
TIMEOUT_S = 180.0
SAFE_PROBE_TIMEOUT_S = 60.0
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


def _run(
    cmd: list[str],
    cwd: str,
    env: dict[str, str],
    timeout: float | None = None,
    with_stdout: bool = False,
) -> tuple[int, bytes]:
    """Run without a shell in its own process group; on timeout kill the whole group, so
    helper processes an engraver started do not outlive it. Returns the exit code and
    stderr (with stdout merged into it if `with_stdout`)."""
    with subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if with_stdout else subprocess.DEVNULL,
        stderr=subprocess.STDOUT if with_stdout else subprocess.PIPE,
        start_new_session=True,
    ) as proc:
        try:
            out, err = proc.communicate(timeout=TIMEOUT_S if timeout is None else timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            raise
        return proc.returncode, out if with_stdout else err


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
            _, out = _run(
                _confined([lilypond, "-dhelp"], work),
                work,
                env,
                timeout=SAFE_PROBE_TIMEOUT_S,
                with_stdout=True,
            )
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
            try:
                code, err = _run(_confined(cmd, tmp), tmp, env)
            except (OSError, subprocess.TimeoutExpired) as e:
                res.status = "failed"
                res.reason = f"{name} engraver did not run to completion: {type(e).__name__}"
                return None, res
            if code == 0:
                continue
            msg = f"{name} exited with code {code}: {_stderr_tail(err, tmp)}"
            if i == len(cmds) - 1 and _killed_by_signal(code) and _is_pdf(pdf):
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

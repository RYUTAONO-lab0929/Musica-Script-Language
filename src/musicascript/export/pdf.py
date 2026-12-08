"""PDF score through an engraver that is already installed. Nothing is ever installed.

Engravers are looked up on PATH, in this order:
- MuseScore command line (`mscore`, `mscore4portable`, `musescore`, `musescore4`):
  `<exe> -o out.pdf in.musicxml` (on Linux without a display: `QT_QPA_PLATFORM=offscreen`).
- LilyPond (`musicxml2ly` + `lilypond`): MusicXML -> .ly -> PDF.

The engraver reads the MusicXML this package wrote; its own layout decisions (and how it
displays fractional alterations) are outside our control. Processes run without a shell,
with a timeout (killing the engraver's whole process group), in a temporary directory; only
the final PDF is returned to the caller, which writes it.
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

from .result import FormatResult

MUSESCORE_NAMES = ("mscore", "mscore4portable", "musescore", "musescore4")
TIMEOUT_S = 180.0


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


def _run(cmd: list[str], cwd: str, env: dict[str, str]) -> tuple[int, bytes]:
    """Run without a shell in its own process group; on timeout kill the whole group, so
    helper processes an engraver started do not outlive it."""
    with subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as proc:
        try:
            _, err = proc.communicate(timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            raise
        return proc.returncode, err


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
    env = dict(os.environ)
    if sys.platform.startswith("linux") and not env.get("DISPLAY"):
        env["QT_QPA_PLATFORM"] = "offscreen"  # headless Linux; macOS builds ship only "cocoa"
    with tempfile.TemporaryDirectory(prefix="musica-pdf-") as tmp:
        src = Path(tmp) / "score.musicxml"
        src.write_bytes(musicxml)
        pdf = Path(tmp) / "score.pdf"
        if name == "musescore":
            cmds = [[exes[0], "-o", str(pdf), str(src)]]
        else:
            ly = Path(tmp) / "score.ly"
            cmds = [
                [exes[0], "--output", str(ly), str(src)],
                [exes[1], "--pdf", "-o", str(Path(tmp) / "score"), str(ly)],
            ]
        for i, cmd in enumerate(cmds):
            try:
                code, err = _run(cmd, tmp, env)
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
    res.details = {"engraver": name, "input": "MusicXML written by this exporter"}
    return data, res

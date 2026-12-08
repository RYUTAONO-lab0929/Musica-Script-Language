"""PDF score through an engraver that is already installed. Nothing is ever installed.

Engravers are looked up on PATH, in this order:
- MuseScore command line (`mscore`, `mscore4portable`, `musescore`, `musescore4`):
  `<exe> -o out.pdf in.musicxml` (on Linux without a display: `QT_QPA_PLATFORM=offscreen`).
- LilyPond (`musicxml2ly` + `lilypond`): MusicXML -> .ly -> PDF.

The engraver reads the MusicXML this package wrote; its own layout decisions (and how it
displays fractional alterations) are outside our control. Processes run without a shell,
with a timeout, in a temporary directory; only the final PDF is copied to the output.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .result import FormatResult

MUSESCORE_NAMES = ("mscore", "mscore4portable", "musescore", "musescore4")
TIMEOUT_S = 180.0


_ABS_PATH = re.compile(r"(?:[A-Za-z]:)?[/\\][^\s:|'\"()]+")


def _stderr_tail(err: bytes, tmp: str) -> str:
    """Last lines of an engraver's stderr, with local paths removed (the report is publishable)."""
    text = err.decode(errors="replace").replace(tmp, "<tmp>")
    lines = [ln for ln in text.strip().splitlines() if ln.strip()][-3:]
    return " | ".join(_ABS_PATH.sub("<path>", ln) for ln in lines)


def _is_pdf(p: Path) -> bool:
    """A file that starts like a PDF and ends with an end-of-file marker."""
    if not p.is_file():
        return False
    data = p.read_bytes()
    return data[:5] == b"%PDF-" and b"%%EOF" in data[-1024:]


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


def export_pdf(musicxml: bytes, out_pdf: Path) -> FormatResult:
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
        return res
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
                proc = subprocess.run(
                    cmd, cwd=tmp, env=env, capture_output=True, timeout=TIMEOUT_S, check=False
                )
            except (OSError, subprocess.TimeoutExpired) as e:
                res.status = "failed"
                res.reason = f"{name} engraver did not run: {type(e).__name__}"
                return res
            if proc.returncode == 0:
                continue
            msg = f"{name} exited with code {proc.returncode}: {_stderr_tail(proc.stderr, tmp)}"
            if i == len(cmds) - 1 and _is_pdf(pdf):
                # e.g. MuseScore 4 on macOS can abort during shutdown after writing the file
                res.warnings.append(msg + " (after writing a complete-looking PDF; kept)")
                continue
            res.status = "failed"
            res.reason = msg
            return res
        if not _is_pdf(pdf):
            res.status = "failed"
            res.reason = f"{name} finished but produced no PDF"
            return res
        shutil.copyfile(pdf, out_pdf)
    res.details = {"engraver": name, "input": "MusicXML written by this exporter"}
    return res

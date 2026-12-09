"""#210: an engraver that writes a complete PDF and then never exits.

Only fake engraver scripts are used, run under the same confinement as a real engraver
(sandbox-exec on macOS); no real LilyPond or MuseScore is ever started here. Each fake
carries its own path in its command line, so leftover processes can be found with pgrep.
"""

from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

from musicascript.export import export_ir
from musicascript.export import pdf as pdf_mod
from musicascript.export.result import FormatResult
from musicascript.ir import MusicIR, load_ir

FIX = Path(__file__).parent / "fixtures" / "ir"
WRITE_PDF = "printf '%%PDF-1.4\\nstartxref\\n0\\n%%%%EOF\\n' > \"$2\"\n"
# a helper process in the engraver's group that would live on if the group were not killed
# (a shell loop, so that its command line keeps the script path for pgrep)
SPAWN_HELPER = (
    '[ "$1" = helper ] && { while :; do sleep 1; done; }\n"$0" helper >/dev/null 2>&1 &\n'
)


def _hello() -> MusicIR:
    return load_ir((FIX / "hello.json").read_text(encoding="utf-8"))


def _script(bindir: Path, name: str, body: str) -> Path:
    bindir.mkdir(exist_ok=True)
    p = bindir / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


def _engrave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mscore: str, timeout: float
) -> tuple[FormatResult, float]:
    """Export hello to PDF with a fake `mscore` only (no real engraver on PATH)."""
    bindir = tmp_path / "bin"
    _script(bindir, "mscore", mscore)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + "/usr/bin:/bin")
    monkeypatch.setattr(pdf_mod, "TIMEOUT_S", timeout)
    t0 = time.monotonic()
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"], source_name="h.json").results
    return r, time.monotonic() - t0


def _stop_warnings(r: FormatResult) -> list[str]:
    return [w for w in r.warnings if "was stopped" in w]


def _assert_no_leftovers(bindir: Path) -> None:
    """No process whose command line names a fake engraver survives the export. Killed
    processes are re-parented and reaped by init/launchd, which may take a moment."""
    deadline = time.monotonic() + 10.0
    while True:
        found = subprocess.run(
            ["pgrep", "-f", str(bindir)], capture_output=True, text=True, check=False
        ).stdout.split()
        if not found:
            return
        if time.monotonic() > deadline:
            pytest.fail(f"engraver processes survived: {found}")
        time.sleep(0.1)


def test_complete_pdf_then_hang_is_kept_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, took = _engrave(
        tmp_path, monkeypatch, SPAWN_HELPER + WRITE_PDF + "sleep 1000\n", timeout=60.0
    )
    assert r.status == "written", r.reason
    assert (tmp_path / "out" / "h.pdf").read_bytes().startswith(b"%PDF-")
    (w,) = _stop_warnings(r)
    assert "after writing a complete PDF" in w
    assert took < 20.0  # settles after ~2 s; far below the 60 s timeout
    _assert_no_leftovers(tmp_path / "bin")


def test_complete_pdf_kept_when_the_timeout_fires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timeout path on its own: settling is pushed beyond the timeout."""
    monkeypatch.setattr(pdf_mod, "SETTLE_S", 600.0)
    r, _ = _engrave(tmp_path, monkeypatch, SPAWN_HELPER + WRITE_PDF + "sleep 1000\n", timeout=3.0)
    assert r.status == "written", r.reason
    (w,) = _stop_warnings(r)
    assert "within the 3 s timeout" in w
    _assert_no_leftovers(tmp_path / "bin")


def test_truncated_pdf_then_hang_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r, took = _engrave(
        tmp_path,
        monkeypatch,
        SPAWN_HELPER + "printf '%%PDF-1.4\\n1 0 obj\\n' > \"$2\"\nsleep 1000\n",
        timeout=3.0,
    )
    assert r.status == "failed" and "TimeoutExpired" in (r.reason or "")
    assert took >= 3.0
    assert not list((tmp_path / "out").glob("*.pdf"))
    _assert_no_leftovers(tmp_path / "bin")


def test_slow_writer_is_never_cut_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every intermediate state has a valid trailer (like incremental updates), but the file
    keeps growing for longer than SETTLE_S, so it must run to its normal exit."""
    updates = 10  # 10 x 0.3 s = 3 s > SETTLE_S
    r, _ = _engrave(
        tmp_path,
        monkeypatch,
        WRITE_PDF + f"i=0\nwhile [ $i -lt {updates} ]; do\n  sleep 0.3\n  i=$((i+1))\n"
        '  printf \'%% update %s\\nstartxref\\n0\\n%%%%EOF\\n\' "$i" >> "$2"\ndone\n',
        timeout=60.0,
    )
    assert r.status == "written", r.reason
    assert not _stop_warnings(r)
    pdf = (tmp_path / "out" / "h.pdf").read_bytes()
    assert pdf.count(b"%%EOF") == updates + 1 and f"% update {updates}\n".encode() in pdf


def test_normal_exit_is_unchanged_and_kills_leftover_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, took = _engrave(tmp_path, monkeypatch, SPAWN_HELPER + WRITE_PDF, timeout=60.0)
    assert r.status == "written", r.reason
    assert not _stop_warnings(r)
    assert r.files == ["h.pdf"]
    assert took < 20.0
    _assert_no_leftovers(tmp_path / "bin")


def _lilypond(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, musicxml2ly: str, lilypond_tail: str
) -> FormatResult:
    bindir = tmp_path / "bin"
    _script(bindir, "musicxml2ly", musicxml2ly)
    _script(
        bindir,
        "lilypond",
        '[ "$1" = "-dhelp" ] && exit 0\n'
        'while [ "$1" != "-o" ]; do shift; done\n'
        "printf '%%PDF-1.4\\nstartxref\\n0\\n%%%%EOF\\n' > \"$2.pdf\"\n" + lilypond_tail,
    )
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + "/usr/bin:/bin")
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"], source_name="h.json").results
    return r


def test_lilypond_final_step_hang_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_mod, "TIMEOUT_S", 60.0)
    r = _lilypond(tmp_path, monkeypatch, 'echo "{ c4 }" > "$2"\n', "sleep 1000\n")
    assert r.status == "written", r.reason
    assert r.details["engraver"] == "lilypond"
    assert len(_stop_warnings(r)) == 1
    _assert_no_leftovers(tmp_path / "bin")


def test_early_stop_applies_only_to_the_final_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """musicxml2ly hangs after writing what looks like the final PDF: it is not the final
    command, so it is not watched and times out as before."""
    monkeypatch.setattr(pdf_mod, "TIMEOUT_S", 3.0)
    r = _lilypond(
        tmp_path,
        monkeypatch,
        'printf \'%%PDF-1.4\\nstartxref\\n0\\n%%%%EOF\\n\' > "$(dirname "$2")/score.pdf"\n'
        "sleep 1000\n",
        "",
    )
    assert r.status == "failed" and "TimeoutExpired" in (r.reason or "")
    _assert_no_leftovers(tmp_path / "bin")

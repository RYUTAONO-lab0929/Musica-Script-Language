"""#218 and #192 (L8, L9, L10): engraver process-group kill order, bounded output, the
settle rule's re-check, safe reading of the final PDF and absolute executable lookup.

Only fake engraver scripts are used, run under the same confinement as a real engraver
(sandbox-exec on macOS); no real LilyPond or MuseScore is ever started here.
"""

from __future__ import annotations

import os
import select
import stat
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path

import pytest

from musicascript import confine
from musicascript.agent.providers import ClaudeCodeProvider
from musicascript.export import export_ir
from musicascript.export import pdf as pdf_mod
from musicascript.export.result import FormatResult
from musicascript.ir import MusicIR, load_ir

FIX = Path(__file__).parent / "fixtures" / "ir"
WRITE_PDF = "printf '%%PDF-1.4\\nstartxref\\n0\\n%%%%EOF\\n' > \"$2\"\n"
SECRET = b"%PDF-1.4\n% SECRET-218 another PDF the user can read\nstartxref\n0\n%%EOF\n"


def _hello() -> MusicIR:
    return load_ir((FIX / "hello.json").read_text(encoding="utf-8"))


def _script(bindir: Path, name: str, body: str) -> Path:
    bindir.mkdir(parents=True, exist_ok=True)
    p = bindir / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


def _engrave(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mscore: str) -> FormatResult:
    """Export hello to PDF with a fake `mscore` only (no real engraver on PATH)."""
    bindir = tmp_path / "bin"
    _script(bindir, "mscore", mscore)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + "/usr/bin:/bin")
    monkeypatch.setattr(pdf_mod, "TIMEOUT_S", 30.0)
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"], source_name="h.json").results
    return r


def _out_pdfs(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "out").glob("*.pdf"))


# ---------------------------------------------------------------- L9: reading the final PDF


def test_symlinked_pdf_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = tmp_path / "elsewhere" / "secret.pdf"
    secret.parent.mkdir()
    secret.write_bytes(SECRET)
    r = _engrave(tmp_path, monkeypatch, f'ln -s "{secret}" "$2"\n')
    assert r.status == "failed"
    assert "rejected" in (r.reason or "") and "not a regular file" in (r.reason or "")
    assert str(tmp_path) not in (r.reason or "")
    assert not _out_pdfs(tmp_path)


def test_hard_linked_pdf_is_not_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hard link to another file is refused too (if the sandbox even lets it be made)."""
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(SECRET)
    r = _engrave(tmp_path, monkeypatch, f'ln "{secret}" "$2"\n')
    assert r.status == "failed"
    assert not _out_pdfs(tmp_path)


def test_oversized_pdf_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_mod, "MAX_PDF_BYTES", 4096)
    r = _engrave(
        tmp_path,
        monkeypatch,
        "{ printf '%%PDF-1.4\\n'; head -c 8192 /dev/zero | tr '\\000' x;"
        " printf '\\nstartxref\\n0\\n%%%%EOF\\n'; } > \"$2\"\n",
    )
    assert r.status == "failed"
    assert "larger than the 4096 byte cap" in (r.reason or "")
    assert not _out_pdfs(tmp_path)


def test_pdf_at_the_cap_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_mod, "MAX_PDF_BYTES", 4096)
    r = _engrave(tmp_path, monkeypatch, WRITE_PDF)
    assert r.status == "written", r.reason


def test_is_pdf_refuses_symlinks_and_fifos(tmp_path: Path) -> None:
    real = tmp_path / "real.pdf"
    real.write_bytes(SECRET)
    link = tmp_path / "link.pdf"
    link.symlink_to(real)
    fifo = tmp_path / "fifo.pdf"
    os.mkfifo(fifo)
    assert pdf_mod._is_pdf(real)
    assert not pdf_mod._is_pdf(link)
    assert not pdf_mod._is_pdf(fifo)  # and does not block on it
    assert not pdf_mod._is_pdf(tmp_path / "missing.pdf")
    with pytest.raises(pdf_mod._PdfRejected):
        pdf_mod._read_pdf(link)


def test_read_pdf_rejects_a_hard_link(tmp_path: Path) -> None:
    """#223: `_read_pdf` itself refuses a file with a second hard link (nlink 2). The link is
    made here, outside any sandbox, so the nlink check is reached for sure."""
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(SECRET)
    link = tmp_path / "out.pdf"
    os.link(secret, link)
    assert link.stat().st_nlink == 2
    with pytest.raises(pdf_mod._PdfRejected):
        pdf_mod._read_pdf(link)
    assert not pdf_mod._is_pdf(link)
    secret.unlink()  # back to one link: the same file is accepted
    assert pdf_mod._read_pdf(link) == SECRET


# ---------------------------------------------------------------- L8 / L10: absolute lookup


def test_relative_path_entries_are_never_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fake `mscore` reachable only through a relative PATH entry ("rel", or the empty
    entry, which POSIX reads as the current directory) is never found or run."""
    marker = tmp_path / "relative-mscore-ran"
    body = f'touch "{marker}"\n' + WRITE_PDF
    _script(tmp_path / "rel", "mscore", body)
    _script(tmp_path, "mscore", body)  # for the empty entry
    _script(tmp_path / "rel", "claude", f'touch "{marker}"\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["rel", "", "./rel", "/usr/bin", "/bin"]))
    found = pdf_mod.find_engraver()
    assert found is None or all(
        os.path.isabs(e) and not e.startswith(str(tmp_path)) for e in found[1]
    )
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"], source_name="h.json").results
    assert not marker.exists()
    if found is None:
        assert r.status == "skipped"
    assert confine.which_absolute("claude") != "rel/claude"
    assert not ClaudeCodeProvider.available() or os.path.isabs(
        confine.which_absolute("claude") or ""
    )
    assert not marker.exists()


def test_which_absolute_finds_absolute_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = _script(tmp_path / "bin", "claude", "exit 0\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["bin", str(tmp_path / "bin")]))
    assert confine.which_absolute("claude") == str(exe)
    assert ClaudeCodeProvider.available()
    assert confine.absolute_path("a:/x::./b:/y") == os.pathsep.join(["/x", "/y"])


def test_api_diagnostics_ignore_claude_on_a_relative_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#223: /diagnostics and /diagnostics/system do not call claude "available" when it is
    reachable only through a relative PATH entry (the provider could not run it), and do when
    it is on an absolute one."""
    from fastapi.testclient import TestClient

    from musicascript.api import Settings, create_app

    _script(tmp_path / "rel", "claude", "exit 0\n")
    _script(tmp_path, "claude", "exit 0\n")  # for the empty entry
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    settings = Settings(jobs_dir=tmp_path / "jobs", allowed_hosts=("testserver",), min_free_bytes=0)
    client = TestClient(create_app(settings))

    def shown() -> tuple[bool, bool]:
        d = client.get("/diagnostics").json()
        provider = next(p for p in d["providers"] if p["name"] == "claude-code")
        system = client.get("/diagnostics/system").json()
        tool = next(t for t in system["tools"] if t["name"] == "claude")
        assert provider["available"] == tool["available"]
        assert tool["found"] == ("claude" if tool["available"] else None)
        return provider["available"], tool["available"]

    monkeypatch.setenv("PATH", os.pathsep.join(["rel", "", "./rel"]))
    assert shown() == (False, False)
    monkeypatch.setenv("PATH", str(tmp_path / "rel"))
    assert shown() == (True, True)


def test_engraver_env_path_has_no_relative_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join(["rel", "", "/usr/bin", "/bin"]))
    env = pdf_mod.engraver_env(tmp_path)
    assert env["PATH"].split(os.pathsep) == ["/usr/bin", "/bin"]


# ---------------------------------------------------------------- #218.2: bounded output

FLOOD = 8 * 1024 * 1024


def test_log_flood_reads_only_the_tail(tmp_path: Path) -> None:
    cmd = [
        "/bin/sh",
        "-c",
        f"head -c {FLOOD} /dev/zero | tr '\\000' x >&2; printf START >&2; "
        f"head -c {pdf_mod.LOG_TAIL_BYTES - 8} /dev/zero | tr '\\000' y >&2; printf END >&2",
    ]
    tracemalloc.start()
    try:
        run = pdf_mod._run(cmd, str(tmp_path), {"PATH": "/usr/bin:/bin"}, timeout=60.0)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert run.code == 0
    assert len(run.output) == pdf_mod.LOG_TAIL_BYTES
    assert run.output.startswith(b"START") and run.output.endswith(b"END")
    assert peak < 4 * pdf_mod.LOG_TAIL_BYTES  # far below the 8 MiB written


def test_probe_output_is_read_from_the_start_and_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_mod, "PROBE_OUTPUT_MAX", 1000)
    cmd = ["/bin/sh", "-c", "printf HEAD; head -c 5000 /dev/zero | tr '\\000' x"]
    run = pdf_mod._run(
        cmd, str(tmp_path), {"PATH": "/usr/bin:/bin"}, with_stdout=True, output_from_start=True
    )
    assert run.output.startswith(b"HEAD") and len(run.output) == 1000


# ---------------------------------------------------------------- #218.3: settle re-check


def test_incomplete_stable_pdf_is_checked_once_not_every_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_mod, "SETTLE_S", 0.3)
    calls: list[Path] = []
    real = pdf_mod._is_pdf

    def counting(p: Path) -> bool:
        calls.append(p)
        return real(p)

    monkeypatch.setattr(pdf_mod, "_is_pdf", counting)
    bindir = tmp_path / "bin"
    _script(bindir, "mscore", "printf '%%PDF-1.4\\n1 0 obj\\n' > \"$2\"\nsleep 1000\n")
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + "/usr/bin:/bin")
    monkeypatch.setattr(pdf_mod, "TIMEOUT_S", 3.0)
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"], source_name="h.json").results
    assert r.status == "failed" and "TimeoutExpired" in (r.reason or "")
    # ~10 polls after settling; one trailer check for the one stable state, one at the timeout
    assert len(calls) <= 2, len(calls)


# ---------------------------------------------------------------- #218.1: kill before reap


def _ps_stat(pid: int) -> str:
    return subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()


@pytest.mark.parametrize("variant", ["native", "no-kqueue", "no-kqueue-no-waitid"])
def test_group_is_killed_before_the_leader_is_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    """The engraver exits by itself (the risky case): `killpg` must run while the leader is
    still an unreaped zombie, and never after the leader was reaped. Order is recorded by
    wrapping `os.killpg` and `os.waitpid` (what `Popen.wait` reaps with)."""
    events: list[tuple[str, int, str]] = []
    kqueues: list[object] = []
    real_killpg, real_waitpid = os.killpg, os.waitpid

    def killpg(pgid: int, sig: int) -> None:
        events.append(("killpg", pgid, _ps_stat(pgid)))
        real_killpg(pgid, sig)

    def waitpid(pid: int, options: int) -> tuple[int, int]:
        got = real_waitpid(pid, options)
        if got[0]:
            events.append(("reaped", got[0], ""))
        return got

    monkeypatch.setattr(os, "killpg", killpg)
    monkeypatch.setattr(os, "waitpid", waitpid)
    if variant == "native" and hasattr(select, "kqueue"):
        real_kqueue = select.kqueue

        def kqueue() -> select.kqueue:
            kqueues.append(kq := real_kqueue())
            return kq

        monkeypatch.setattr(select, "kqueue", kqueue)
    if variant != "native":
        monkeypatch.delattr(select, "kqueue", raising=False)
    if variant == "no-kqueue-no-waitid":
        monkeypatch.setattr(pdf_mod, "_WAITID", None)

    r = _engrave(tmp_path, monkeypatch, WRITE_PDF + "sleep 0.5\n")
    assert r.status == "written", r.reason

    # never a killpg on a pid after that pid was reaped
    reaped: set[int] = set()
    for kind, pid, _ in events:
        if kind == "reaped":
            reaped.add(pid)
        else:
            assert pid not in reaped, events
    killed = [(pid, st) for kind, pid, st in events if kind == "killpg"]
    # without kqueue, macOS has no waitid either: "no-kqueue" is the reaping fallback there
    can_detect = variant == "native" or (variant == "no-kqueue" and pdf_mod._WAITID is not None)
    if can_detect:
        assert killed, events
        # the leader had exited by itself and was not reaped yet: a zombie
        assert all(st.startswith("Z") for _, st in killed), killed
        if sys.platform == "darwin" and variant == "native":
            assert kqueues  # the kqueue path is the one exercised on macOS
    else:
        assert not killed  # reaped by the fallback: its group id may be reused, never signal it


def test_leader_already_exited_before_watching(tmp_path: Path) -> None:
    """A leader that is a zombie before the exit watch starts (kqueue: ESRCH / EV_ERROR)."""
    proc = subprocess.Popen(["/usr/bin/true"], start_new_session=True)
    time.sleep(0.3)
    leader = pdf_mod._Leader(proc)
    try:
        assert leader.wait(0.0)
        assert proc.returncode is None  # detected, not reaped
    finally:
        leader.kill_group_and_reap()
    assert proc.returncode == 0


def test_leader_still_running_times_out(tmp_path: Path) -> None:
    proc = subprocess.Popen(["/bin/sleep", "1000"], start_new_session=True)
    leader = pdf_mod._Leader(proc)
    try:
        t0 = time.monotonic()
        assert not leader.wait(0.2)
        assert time.monotonic() - t0 >= 0.15
    finally:
        leader.kill_group_and_reap()
    assert proc.returncode == -9

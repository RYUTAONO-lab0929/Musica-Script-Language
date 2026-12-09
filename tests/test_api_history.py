"""Persistent job history (#44): restart survival, interrupted jobs, listing, retention,
path privacy and file confinement for jobs read back from the history database."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from test_api import FAKE_KEY, LONG_SRC, _forbidden_strings, _make_client, _wait, _wait_running

from musicascript.api import Settings, create_app
from musicascript.api import jobs as jobs_mod
from musicascript.api import store as store_mod
from musicascript.api.jobs import JobHomeLockedError, JobManager
from musicascript.api.security import Redactor
from musicascript.api.store import HistoryStore, HistoryStoreError
from musicascript.cli import main

DAY = 24 * 3600.0


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway MUSICASCRIPT_HOME; the user's real one is never touched."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(h))
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    return h


def _jobs_dir(tmp_path: Path) -> Path:
    return tmp_path / "home" / "api" / "jobs"


def _db(tmp_path: Path) -> Path:
    return tmp_path / "home" / "api" / "history.sqlite"


def _seed(tmp_path: Path, n: int, **fields: Any) -> str:
    """Write one finished job row (and its directory) as an earlier server run would have."""
    job_id = f"{n:032x}"
    now = time.time()
    row: dict[str, Any] = {
        "id": job_id,
        "kind": "render",
        "status": "completed",
        "created_at": now - 100 + n,
        "started_at": now - 100 + n,
        "finished_at": now - 99 + n,
        "timeout_s": 660.0,
        "files": ["mix.wav"],
        **fields,
    }
    d = _jobs_dir(tmp_path) / job_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "mix.wav").write_bytes(b"0" * int(fields.pop("_bytes", 0) or 0))
    s = HistoryStore(_db(tmp_path))
    try:
        s.upsert({k: v for k, v in row.items() if not k.startswith("_")})
    finally:
        s.close()
    return job_id


def _db_rows(tmp_path: Path) -> list[dict[str, Any]]:
    con = sqlite3.connect(_db(tmp_path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM jobs")]
    finally:
        con.close()


# ---------------------------------------------------------------- restart
def test_job_survives_restart(tmp_path: Path, home: Path, hello_src: str) -> None:
    with _make_client(tmp_path) as c:
        job = _wait(
            c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        )
        assert job["status"] == "completed", job["error"]
        assert job["source_hash"].startswith("sha256:")
        assert job["analysis_summary"]["rms_dbfs"] == job["result"]["analysis"]["rms_dbfs"]
        mix_before = c.get(job["files"]["mix"]).content

    with _make_client(tmp_path) as c:  # a new server process on the same home
        again = c.get(f"/jobs/{job['id']}")
        assert again.status_code == 200
        j = again.json()
        assert j["status"] == "completed"
        assert j["created_at"] == job["created_at"] and j["finished_at"] == job["finished_at"]
        assert j["result"]["analysis"] == job["result"]["analysis"]
        assert j["files"] == job["files"]
        assert j["source_hash"] == job["source_hash"]
        assert c.get(j["files"]["mix"]).content == mix_before
        assert c.get(j["files"]["stems"]["melody"]).status_code == 200
        assert c.get(j["files"]["ir"]).json()["title"] == "Hello, MusicaScript"
        a = c.post("/analyze", json={"job_id": job["id"], "max_frames": 16})
        assert a.status_code == 200 and a.json()["analysis"] == job["result"]["analysis"]
        assert c.post(f"/jobs/{job['id']}/cancel").json()["status"] == "completed"
        hist = c.get("/jobs").json()
        assert hist["total"] == 1 and hist["jobs"][0]["id"] == job["id"]
        assert "mix.wav" in hist["jobs"][0]["files"]
        assert "stems/melody.wav" in hist["jobs"][0]["files"]


def test_compose_history_fields_survive_restart(tmp_path: Path, home: Path) -> None:
    with _make_client(tmp_path) as c:
        r = c.post(
            "/compose", json={"prompt": "a slow waltz", "max_iters": 1, "sample_rate": 22050}
        )
        job = _wait(c, r.json()["id"])
        assert job["status"] == "completed", job["error"]
    with _make_client(tmp_path) as c:
        j = c.get(f"/jobs/{job['id']}").json()
        assert j["provider"] == "rule-based" and j["iterations"] == 1
        assert j["progress"] == {"stage": "completed", "iteration": 1, "max_iters": 1}
        assert j["source_hash"] and j["analysis_summary"]["duration_s"] > 0
        assert c.get(j["files"]["source"]).status_code == 200


def test_compose_render_warnings_are_served_redacted(tmp_path: Path, home: Path) -> None:
    """#161: a compose job's `result.render.warnings` reach the client where a render job's
    do (the Studio's `renderWarnings()` reads them there), with local paths redacted."""
    secret = str(tmp_path / "private" / "sample.wav")
    res = {
        "ok": True,
        "provider": "rule-based",
        "iterations": 1,
        "history": [{"iteration": 1, "analysis": {"rms_dbfs": -20.0}}],
        "render": {"sample_rate": 22050, "warnings": ["aliasing guard", f"read {secret}"]},
    }
    job_id = _seed(tmp_path, 1, kind="compose", result=res, files=["piece.wav"])
    with _make_client(tmp_path) as c:  # its response hook fails on any local path
        j = c.get(f"/jobs/{job_id}").json()
        warnings = j["result"]["render"]["warnings"]
        assert warnings[0] == "aliasing guard" and len(warnings) == 2
        assert secret not in warnings[1] and warnings[1].startswith("read ")


def _compose_result(final: int | None) -> dict[str, Any]:
    """Two rendered steps; the exported best revision may be the first (#170)."""
    res: dict[str, Any] = {
        "ok": True,
        "provider": "rule-based",
        "iterations": 3,
        "history": [
            {"iteration": 1, "analysis": {"duration_s": 1.0, "rms_dbfs": -18.0}},
            {"iteration": 2, "analysis": {"duration_s": 2.0, "rms_dbfs": -30.0}},
            {"iteration": 3, "compile_errors": [{"code": "MS100"}]},
        ],
    }
    if final is not None:
        res["final_iteration"] = final
    return res


def test_mix_analysis_of_compose_uses_the_exported_revision() -> None:
    """#170: `final_iteration` (the exported piece.wav), not the last rendered step."""
    assert jobs_mod.mix_analysis(_compose_result(1)) == {"duration_s": 1.0, "rms_dbfs": -18.0}
    assert jobs_mod.mix_analysis(_compose_result(2))["rms_dbfs"] == -30.0  # type: ignore[index]
    # the exported step has no analysis (or is missing): measure the file, not another step
    assert jobs_mod.mix_analysis(_compose_result(3)) is None
    assert jobs_mod.mix_analysis(_compose_result(9)) is None
    # a report without final_iteration keeps the old answer: the last rendered step
    assert jobs_mod.mix_analysis(_compose_result(None))["rms_dbfs"] == -30.0  # type: ignore[index]
    # render jobs are unchanged
    assert jobs_mod.mix_analysis({"analysis": {"rms_dbfs": -6.0}}) == {"rms_dbfs": -6.0}
    assert jobs_mod.mix_analysis(None) is None


def test_compose_analysis_summary_is_the_exported_revision(tmp_path: Path, home: Path) -> None:
    """#170: the history's `analysis_summary` and `/analyze` of piece.wav describe the
    exported best revision, the file the spectrogram is computed from."""
    m = JobManager(Settings(jobs_dir=_jobs_dir(tmp_path), min_free_bytes=0))
    try:
        d = _jobs_dir(tmp_path) / ("e" * 32)
        d.mkdir(parents=True)
        sf.write(str(d / "piece.wav"), np.zeros((2205, 1)), 22050)
        job = jobs_mod.Job(
            id="e" * 32,
            kind="compose",
            dir=d,
            payload={},
            timeout_s=60.0,
            result=_compose_result(1),
        )
        m._bookkeep(job)
        assert job.analysis_summary == {"duration_s": 1.0, "rms_dbfs": -18.0}
        job.result = _compose_result(3)  # exported step without analysis: no summary
        job.analysis_summary = None
        m._bookkeep(job)
        assert job.analysis_summary is None
    finally:
        m.shutdown()

    job_id = _seed(tmp_path, 7, kind="compose", result=_compose_result(1), files=["piece.wav"])
    sf.write(str(_jobs_dir(tmp_path) / job_id / "piece.wav"), np.zeros((2205, 1)), 22050)
    with _make_client(tmp_path) as c:
        r = c.post("/analyze", json={"job_id": job_id, "max_frames": 8, "n_bands": 8})
        assert r.status_code == 200, r.text
        assert r.json()["analysis"] == {"duration_s": 1.0, "rms_dbfs": -18.0}


CRASH_SCRIPT = """
import os, sys, time
from pathlib import Path
from musicascript.api.jobs import JobManager
from musicascript.api.settings import Settings

if __name__ == "__main__":
    m = JobManager(Settings(jobs_dir=Path(sys.argv[1]), min_free_bytes=0))
    job = m.submit("render", {"source": sys.argv[2], "sample_rate": 22050})
    deadline = time.monotonic() + 60
    while job.pid is None and time.monotonic() < deadline:
        time.sleep(0.02)
    print(job.id, flush=True)
    time.sleep(0.5)
    os.kill(os.getpid(), 9)  # the server dies while the job runs
"""


def test_running_job_becomes_interrupted(tmp_path: Path, home: Path) -> None:
    script = tmp_path / "server.py"
    script.write_text(CRASH_SCRIPT)
    jobs_dir = _jobs_dir(tmp_path)
    p = subprocess.Popen(
        [sys.executable, str(script), str(jobs_dir), LONG_SRC],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert p.stdout is not None
    job_id = p.stdout.readline().strip()
    assert p.wait(timeout=60) == -9
    assert [r["status"] for r in _db_rows(tmp_path)] == ["running"]

    with _make_client(tmp_path) as c:
        j = c.get(f"/jobs/{job_id}").json()
        assert j["status"] == "interrupted"  # never silently completed
        assert j["error"]["type"] == "Interrupted" and j["finished_at"] is not None
        assert j["files"]["mix"] is None
        assert c.post("/analyze", json={"job_id": job_id}).status_code == 409
        hist = c.get("/jobs", params={"status": "interrupted"}).json()
        assert [x["id"] for x in hist["jobs"]] == [job_id]
        assert hist["jobs"][0]["error"]["type"] == "Interrupted"


def test_queued_row_left_by_dead_server_becomes_interrupted(tmp_path: Path, home: Path) -> None:
    jid = _seed(tmp_path, 7, status="queued", started_at=None, finished_at=None, files=[])
    with _make_client(tmp_path) as c:
        assert c.get(f"/jobs/{jid}").json()["status"] == "interrupted"


# ---------------------------------------------------------------- list / filter / paginate
def test_history_list_filter_and_pagination(tmp_path: Path, home: Path) -> None:
    ids = []
    for n in range(1, 26):
        kind = "compose" if n % 5 == 0 else "render"
        status = "failed" if n % 3 == 0 else "completed"
        extra = (
            {"provider": "rule-based", "max_iters": 2, "iterations": 2} if kind == "compose" else {}
        )
        ids.append(_seed(tmp_path, n, kind=kind, status=status, **extra))
    newest_first = list(reversed(ids))
    with _make_client(tmp_path, max_history_page=10) as c:
        first = c.get("/jobs").json()
        assert first["total"] == 25 and first["limit"] == 10 and first["offset"] == 0
        assert [j["id"] for j in first["jobs"]] == newest_first[:10]
        seen = []
        for off in (0, 10, 20):
            page = c.get("/jobs", params={"offset": off, "limit": 10}).json()
            seen += [j["id"] for j in page["jobs"]]
        assert seen == newest_first  # no gaps, no duplicates
        assert c.get("/jobs", params={"offset": 25}).json()["jobs"] == []

        assert c.get("/jobs", params={"limit": 11}).status_code == 422  # page size cap
        assert c.get("/jobs", params={"limit": 0}).status_code == 422
        assert c.get("/jobs", params={"offset": -1}).status_code == 422
        assert c.get("/jobs", params={"status": "bogus"}).status_code == 422
        assert c.get("/jobs", params={"kind": "exe"}).status_code == 422

        failed = c.get("/jobs", params={"status": "failed"}).json()
        assert failed["total"] == 8 and all(j["status"] == "failed" for j in failed["jobs"])
        both = c.get("/jobs", params=[("status", "failed"), ("status", "completed")]).json()
        assert both["total"] == 25
        comp = c.get("/jobs", params={"kind": "compose"}).json()
        assert comp["total"] == 5
        assert comp["jobs"][0]["provider"] == "rule-based" and comp["jobs"][0]["iterations"] == 2
        cf = c.get("/jobs", params={"kind": "compose", "status": "failed"}).json()
        assert [j["id"] for j in cf["jobs"]] == [f"{15:032x}"]

        rows = {r["id"]: r for r in _db_rows(tmp_path)}
        t10, t20 = rows[ids[9]]["created_at"], rows[ids[19]]["created_at"]
        window = c.get("/jobs", params={"created_after": t10, "created_before": t20}).json()
        assert [j["id"] for j in window["jobs"]] == list(reversed(ids[9:19]))
        assert c.get("/jobs", params={"created_after": time.time() + 10}).json()["total"] == 0


# ---------------------------------------------------------------- retention
def test_retention_by_size_on_startup(tmp_path: Path, home: Path) -> None:
    res = {"analysis": {"rms_dbfs": -20.0}}
    old, mid, new = (
        _seed(tmp_path, n, _bytes=1000, result=res, analysis_summary={"rms_dbfs": -20.0})
        for n in (1, 2, 3)
    )
    with _make_client(tmp_path, max_jobs_bytes=2500) as c:
        jobs_dir = _jobs_dir(tmp_path)
        assert not (jobs_dir / old).exists()
        assert (jobs_dir / mid).is_dir() and (jobs_dir / new).is_dir()
        j = c.get(f"/jobs/{old}").json()
        assert j["status"] == "expired" and j["expired_at"] is not None
        # the result body goes with the files (bounded DB growth); the summary stays
        assert j["result"] is None and j["analysis_summary"] == {"rms_dbfs": -20.0}
        assert c.get(f"/jobs/{mid}").json()["result"] == res
        assert c.get(f"/jobs/{old}/files/mix.wav").status_code == 404
        listed = {x["id"]: x for x in c.get("/jobs").json()["jobs"]}
        assert listed[old]["files"] == [] and listed[mid]["files"] == ["mix.wav"]
        assert c.get("/jobs", params={"status": "expired"}).json()["total"] == 1


def test_retention_by_age_and_confinement(tmp_path: Path, home: Path) -> None:
    now = time.time()
    stale = _seed(tmp_path, 1, created_at=now - 10 * DAY, finished_at=now - 10 * DAY)
    fresh = _seed(tmp_path, 2)
    jobs_dir = _jobs_dir(tmp_path)
    # a leftover dir without a history row (older version): aged by mtime
    orphan = jobs_dir / ("b" * 32)
    orphan.mkdir()
    os.utime(orphan, (now - 10 * DAY, now - 10 * DAY))
    # things retention must never delete: outside the jobs root, symlinks, odd names
    outside = tmp_path / "home" / "api" / ("c" * 32)
    outside.mkdir()
    (outside / "keep.wav").write_bytes(b"1")
    os.utime(outside, (now - 10 * DAY, now - 10 * DAY))
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("keep")
    (jobs_dir / ("d" * 32)).symlink_to(precious, target_is_directory=True)
    (jobs_dir / stale / "escape").symlink_to(precious, target_is_directory=True)
    not_a_job = jobs_dir / "notes"
    not_a_job.mkdir()
    os.utime(not_a_job, (now - 10 * DAY, now - 10 * DAY))

    with _make_client(tmp_path, job_ttl_s=7 * DAY) as c:
        assert not (jobs_dir / stale).exists() and not orphan.exists()
        assert (jobs_dir / fresh).is_dir()
        assert (outside / "keep.wav").is_file()
        assert (precious / "keep.txt").read_text() == "keep"
        assert (jobs_dir / ("d" * 32)).is_symlink()
        assert not_a_job.is_dir()
        assert c.get(f"/jobs/{stale}").json()["status"] == "expired"
        assert c.get(f"/jobs/{fresh}").json()["status"] == "completed"


def test_retention_after_job_never_touches_running_job(
    tmp_path: Path, home: Path, hello_src: str
) -> None:
    with _make_client(tmp_path, max_jobs_bytes=0, max_running_jobs=2) as c:
        long_id = c.post("/render", json={"source": LONG_SRC, "sample_rate": 22050}).json()["id"]
        _wait_running(c, long_id)
        running_dir = _jobs_dir(tmp_path) / long_id
        (running_dir / "partial.bin").write_bytes(b"0" * 10_000)
        # an older finished job, written while the server runs (after its startup pass)
        old = _seed(tmp_path, 9, _bytes=1000)
        quick = _wait(
            c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        )
        # the quick job finished, then retention ran (limit 0 bytes): the older job is gone,
        # the job that just finished is exempt from that pass, the running job is untouched
        assert quick["status"] == "completed"
        assert (_jobs_dir(tmp_path) / quick["id"] / "mix.wav").is_file()
        assert c.get(f"/jobs/{old}").json()["status"] == "expired"
        assert not (_jobs_dir(tmp_path) / old).exists()
        # deleted, not just moved. The supervisor empties the trash after it releases the
        # manager lock, so a GET can see the finished job before that delete is done (#74)
        trash = _jobs_dir(tmp_path) / ".trash"
        t0 = time.monotonic()
        while trash.exists() and any(trash.iterdir()):
            assert time.monotonic() - t0 < 30, sorted(p.name for p in trash.iterdir())
            time.sleep(0.05)
        assert (running_dir / "partial.bin").is_file()
        assert c.get(f"/jobs/{long_id}").json()["status"] == "running"
        assert c.post(f"/jobs/{long_id}/cancel").json()["status"] == "cancelled"


def test_missing_dir_marks_row_expired(tmp_path: Path, home: Path) -> None:
    jid = _seed(tmp_path, 4)
    (_jobs_dir(tmp_path) / jid / "mix.wav").unlink()
    (_jobs_dir(tmp_path) / jid).rmdir()
    with _make_client(tmp_path) as c:
        assert c.get(f"/jobs/{jid}").json()["status"] == "expired"


# ---------------------------------------------------------------- privacy / confinement
def test_no_absolute_paths_in_db_or_responses(tmp_path: Path, home: Path, hello_src: str) -> None:
    forbidden = _forbidden_strings(tmp_path) + ["/Users/", "/home/", "/private/", "/var/"]
    with _make_client(tmp_path) as c:  # the client also scans every JSON response
        ok = _wait(
            c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        )
        bad = _wait(c, c.post("/render", json={"source": "piece {"}).json()["id"])
        comp = _wait(
            c,
            c.post("/compose", json={"prompt": "x", "max_iters": 1, "sample_rate": 22050}).json()[
                "id"
            ],
        )
        assert {ok["status"], bad["status"], comp["status"]} == {"completed", "failed"}
        texts = [c.get("/jobs").text] + [c.get(f"/jobs/{j['id']}").text for j in (ok, bad, comp)]
    rows = _db_rows(tmp_path)
    assert len(rows) == 3
    for row in rows:
        for v in row.values():
            if isinstance(v, str):
                for s in forbidden:
                    assert s not in v, (s, v[:200])
        for name in json.loads(row["files"]):
            assert not name.startswith("/") and ".." not in name.split("/")
    for t in texts:
        for s in forbidden:
            assert s not in t


def test_file_confinement_after_restart(tmp_path: Path, home: Path, hello_src: str) -> None:
    with _make_client(tmp_path) as c:
        job_id = _wait(
            c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        )["id"]
    secret = tmp_path / "home" / "secret.json"
    secret.write_text('{"secret": true}')
    job_dir = _jobs_dir(tmp_path) / job_id
    (job_dir / "piece.ir.json").unlink()
    (job_dir / "piece.ir.json").symlink_to(secret)  # swapped in while the server was down
    (job_dir / "stems" / "melody.wav").unlink()
    (job_dir / "stems" / "melody.wav").symlink_to(_jobs_dir(tmp_path).parent / "history.sqlite")
    with _make_client(tmp_path) as c:
        base = f"/jobs/{job_id}/files/"
        for rel in (
            "piece.ir.json",
            "stems/melody.wav",
            "../../secret.json",
            "..%2F..%2Fsecret.json",
            "%2e%2e/history.sqlite",
            "../history.sqlite",
            "/etc/passwd",
            "result.json",
        ):
            r = c.get(base + rel)
            assert r.status_code == 404, rel
            assert "secret" not in r.text
        assert c.get(base + "mix.wav").status_code == 200
        assert c.get("/jobs/../history.sqlite").status_code == 404
        assert c.get("/jobs/" + "e" * 32).status_code == 404


# ---------------------------------------------------------------- schema migrations
def test_store_wal_and_forward_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "h.sqlite"
    s = HistoryStore(db)
    s.upsert(
        {
            "id": "a" * 32,
            "kind": "render",
            "status": "completed",
            "created_at": 1.0,
            "timeout_s": 1.0,
        }
    )
    s.close()
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert con.execute("SELECT version FROM schema_version").fetchall() == [(1,)]
    con.close()

    v2 = (*store_mod.MIGRATIONS, ("ALTER TABLE jobs ADD COLUMN note TEXT",))
    monkeypatch.setattr(store_mod, "MIGRATIONS", list(v2))
    s = HistoryStore(db)  # opens the v1 database and migrates it forward
    assert s.get("a" * 32) is not None  # data kept
    s.close()
    con = sqlite3.connect(db)
    assert con.execute("SELECT version FROM schema_version").fetchall() == [(2,)]
    assert "note" in [r[1] for r in con.execute("PRAGMA table_info(jobs)")]
    con.close()

    monkeypatch.setattr(store_mod, "MIGRATIONS", list(v2[:1]))
    with pytest.raises(HistoryStoreError, match="schema version 2"):
        HistoryStore(db)  # written by a newer version: refused, not downgraded


# ---------------------------------------------------------------- review fixes (PR #56)
def _manager(tmp_path: Path, **kw: Any) -> JobManager:
    kw.setdefault("min_free_bytes", 0)  # independent of the host's free disk space (#74)
    return JobManager(Settings(jobs_dir=_jobs_dir(tmp_path), **kw))


def test_one_server_per_home(tmp_path: Path, home: Path) -> None:
    """A second server must not mark the first one's running jobs interrupted or prune them."""
    first = _manager(tmp_path, max_retained_jobs=0)
    try:
        job = first.submit("render", {"source": LONG_SRC, "sample_rate": 22050})
        # wait for the `running` row itself: the supervisor sets job.status in memory before
        # it writes the row (both under the manager lock, but this loop does not take it), so
        # polling job.status alone could read the row while it is still `queued` (#69)
        t0 = time.monotonic()
        while job.status != "running" or [r["status"] for r in _db_rows(tmp_path)] != ["running"]:
            assert time.monotonic() - t0 < 60, (job.status, _db_rows(tmp_path))
            time.sleep(0.05)
        with pytest.raises(JobHomeLockedError, match="already using this MUSICASCRIPT_HOME"):
            _manager(tmp_path, max_retained_jobs=0)
        with pytest.raises(JobHomeLockedError):
            create_app(Settings(jobs_dir=_jobs_dir(tmp_path)))
        assert [r["status"] for r in _db_rows(tmp_path)] == ["running"]
        assert (_jobs_dir(tmp_path) / job.id).is_dir()
        first.cancel(job)
        assert job.done.wait(15) and job.status == "cancelled"
    finally:
        first.shutdown()
    second = _manager(tmp_path)  # the lock is released on shutdown
    try:
        again = second.get(job.id)
        assert again is not None and again.status == "cancelled"
    finally:
        second.shutdown()


def test_final_history_write_failure_keeps_job_in_memory(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = _manager(tmp_path, max_jobs_bytes=0)
    try:
        real = m.store.upsert

        def flaky(row: dict[str, Any]) -> None:
            if row["status"] not in ("queued", "running"):
                raise sqlite3.OperationalError("disk I/O error")
            real(row)

        monkeypatch.setattr(m.store, "upsert", flaky)
        job = m.submit("render", {"source": "piece {", "sample_rate": 22050})
        assert job.done.wait(60)
        got = m.get(job.id)
        assert got is job and got.status == "failed"  # memory wins over the stale row
        assert [r["status"] for r in _db_rows(tmp_path)] == ["running"]
        assert (_jobs_dir(tmp_path) / job.id).is_dir()  # unsaved: never pruned
        monkeypatch.setattr(m.store, "upsert", real)
        m.history()  # retries the write
        assert [r["status"] for r in _db_rows(tmp_path)] == ["failed"]
        assert m.get(job.id) is not job  # now read back from the history
    finally:
        m.shutdown()


def test_bookkeeping_and_supervisor_errors_still_finish_job(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_: Any) -> Any:
        raise OSError("unreadable job dir")

    m = _manager(tmp_path)
    try:
        monkeypatch.setattr(jobs_mod, "list_output_files", boom)
        job = m.submit("render", {"source": "piece {", "sample_rate": 22050})
        assert job.done.wait(60) and job.status == "failed"
        monkeypatch.setattr(JobManager, "_collect", staticmethod(boom))
        job2 = m.submit("render", {"source": "piece {", "sample_rate": 22050})
        assert job2.done.wait(60) and job2.status == "failed"
        assert job2.error is not None and job2.error["type"] == "OSError"
        assert {r["status"] for r in _db_rows(tmp_path)} == {"failed"}
    finally:
        m.shutdown()


def test_leftover_trash_cleaned_on_startup(tmp_path: Path, home: Path) -> None:
    trash = _jobs_dir(tmp_path) / ".trash"
    (trash / ("a" * 32 + "-1")).mkdir(parents=True)
    (trash / ("a" * 32 + "-1") / "mix.wav").write_bytes(b"0")
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("keep")
    (trash / "link").symlink_to(precious, target_is_directory=True)
    with _make_client(tmp_path):
        assert not trash.exists()
        assert (precious / "keep.txt").is_file()


# ---------------------------------------------------------------- review fixes (#61)
def test_refused_submit_never_prunes(tmp_path: Path, home: Path) -> None:
    """A submit refused with JobLimitError must not expire or delete a finished job."""
    kept = _seed(tmp_path, 1)
    m = _manager(tmp_path, max_pending_jobs=1, max_retained_jobs=1)
    try:
        assert (_jobs_dir(tmp_path) / kept).is_dir()  # within the limit at startup
        busy = jobs_mod.Job("f" * 32, "render", _jobs_dir(tmp_path) / ("f" * 32), {}, 60.0)
        m._jobs[busy.id] = busy  # the pending limit is reached
        try:
            with pytest.raises(jobs_mod.JobLimitError):
                m.submit("render", {"source": "piece {", "sample_rate": 22050})
        finally:
            m._jobs.pop(busy.id)
        assert (_jobs_dir(tmp_path) / kept).is_dir()
        assert [(r["id"], r["status"]) for r in _db_rows(tmp_path)] == [(kept, "completed")]
    finally:
        m.shutdown()


def test_trash_dir_removed_between_create_and_rename(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`.trash` disappearing right after it is created (another thread or a user removing it)
    must not make retention skip the job: it is recreated and the move retried."""
    m = _manager(tmp_path, max_retained_jobs=0)
    try:
        old = _seed(tmp_path, 1)  # written after the startup pass
        trash_dir = _jobs_dir(tmp_path) / ".trash"
        real = m._real_trash_dir
        removed: list[Path] = []

        def create_then_rmdir() -> Path | None:
            p = real()
            if p is not None and not removed:
                p.rmdir()  # the interleaving: gone before the rename
                removed.append(p)
            return p

        monkeypatch.setattr(m, "_real_trash_dir", create_then_rmdir)
        with m._lock:
            trash = m._prune()
        assert removed == [trash_dir]
        assert len(trash) == 1 and trash[0].parent == trash_dir and trash[0].is_dir()
        assert not (_jobs_dir(tmp_path) / old).exists()
        assert [r["status"] for r in _db_rows(tmp_path)] == ["expired"]
        assert trash_dir.stat().st_mode & 0o777 == 0o700
        m._empty_trash(trash)
        # emptied, but the dir itself stays while the server runs (no rmdir race)
        assert trash_dir.is_dir() and not any(trash_dir.iterdir())
    finally:
        m.shutdown()
    _manager(tmp_path).shutdown()  # startup removes the empty trash dir
    assert not trash_dir.exists()


def _outside_dir(tmp_path: Path) -> Path:
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "precious.txt").write_text("keep")
    (outside / "sub" / "x.txt").write_text("keep")
    outside.chmod(0o755)
    return outside


def _snapshot(d: Path) -> tuple[int, list[str]]:
    return d.stat().st_mode & 0o777, sorted(p.relative_to(d).as_posix() for p in d.rglob("*"))


def test_trash_symlink_at_startup_never_followed(tmp_path: Path, home: Path) -> None:
    outside = _outside_dir(tmp_path)
    before = _snapshot(outside)
    jobs_dir = _jobs_dir(tmp_path)
    jobs_dir.mkdir(parents=True)
    (jobs_dir / ".trash").symlink_to(outside, target_is_directory=True)
    old = _seed(tmp_path, 1)
    _manager(tmp_path, max_retained_jobs=0).shutdown()  # startup empties trash and prunes
    assert _snapshot(outside) == before
    assert (outside / "precious.txt").read_text() == "keep"
    assert not (jobs_dir / ".trash").is_symlink()
    assert not (jobs_dir / old).exists()
    assert [r["status"] for r in _db_rows(tmp_path)] == ["expired"]


def test_trash_symlink_while_running_never_followed(tmp_path: Path, home: Path) -> None:
    outside = _outside_dir(tmp_path)
    before = _snapshot(outside)
    jobs_dir = _jobs_dir(tmp_path)
    trash_dir = jobs_dir / ".trash"
    m = _manager(tmp_path, max_retained_jobs=0)
    try:
        old = _seed(tmp_path, 1)
        if trash_dir.exists():
            trash_dir.rmdir()
        trash_dir.symlink_to(outside, target_is_directory=True)
        with m._lock:
            trash = m._prune()
        # moved into a real .trash in the jobs root, never into the link's target
        assert len(trash) == 1 and trash[0].parent == trash_dir
        assert not trash_dir.is_symlink() and trash_dir.is_dir()
        assert trash_dir.stat().st_mode & 0o777 == 0o700
        assert trash[0].resolve().parent == trash_dir.resolve()
        assert _snapshot(outside) == before
        assert not (jobs_dir / old).exists()
        assert [r["status"] for r in _db_rows(tmp_path)] == ["expired"]

        # .trash swapped for a symlink between the move and the delete: nothing outside goes
        (outside / trash[0].name).mkdir()
        (outside / trash[0].name / "keep.txt").write_text("keep")
        moved_away = tmp_path / "moved-trash"
        trash_dir.rename(moved_away)
        trash_dir.symlink_to(outside, target_is_directory=True)
        m._empty_trash(trash)
        assert (outside / trash[0].name / "keep.txt").read_text() == "keep"
        assert (outside / "precious.txt").read_text() == "keep"
    finally:
        m.shutdown()


def test_history_files_are_private(tmp_path: Path, home: Path, hello_src: str) -> None:
    with _make_client(tmp_path) as c:
        _wait(c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"])
        db = _db(tmp_path)
        files = [db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")]
        assert all(f.exists() for f in files)
        for f in [*files, db.with_name("server.lock")]:
            assert f.stat().st_mode & 0o777 == 0o600, f


def test_redactor_keys_file_urls_and_user_homes(tmp_path: Path, home: Path) -> None:
    r = Redactor(Settings(jobs_dir=home / "api" / "jobs"))
    assert r({"/Users/someone/a/b.wav": 1}) == {"<path>": 1}
    assert r("see file:///opt/x/y.wav now") == "see <path> now"
    assert r("open ~alice/Music/a.wav") == "open <path>"
    assert r("open ~/a.wav") == "open <path>"
    for keep in ("about ~5/8 of the bar", "meter 3/4", "stems/a.wav"):
        assert r(keep) == keep


def test_retention_flags_must_be_finite() -> None:
    for flag in ("--max-jobs-gib", "--job-ttl-days"):
        for bad in ("nan", "inf", "-1"):
            assert main(["serve", flag, bad]) == 2, (flag, bad)


def test_rehydrated_symlinked_job_dir_not_served(
    tmp_path: Path, home: Path, hello_src: str
) -> None:
    with _make_client(tmp_path) as c:
        job_id = _wait(
            c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        )["id"]
    job_dir = _jobs_dir(tmp_path) / job_id
    elsewhere = tmp_path / "elsewhere"
    job_dir.rename(elsewhere)
    job_dir.symlink_to(elsewhere, target_is_directory=True)
    with _make_client(tmp_path) as c:
        assert c.get(f"/jobs/{job_id}/files/mix.wav").status_code == 404
        assert c.post("/analyze", json={"job_id": job_id}).status_code in (404, 409)
    assert (elsewhere / "mix.wav").is_file()  # retention did not follow the link either

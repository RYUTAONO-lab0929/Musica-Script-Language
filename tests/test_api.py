"""Local HTTP API tests (TestClient, no network, no real LLM; rule-based provider only)."""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from musicascript import assets
from musicascript.api import Settings, create_app, is_loopback
from musicascript.api.app import openapi_json
from musicascript.cli import main
from musicascript.ir import music_ir_schema, schema_filename
from musicascript.lang.parser import MAX_SOURCE_BYTES

ROOT = Path(__file__).resolve().parents[1]
FINAL = {"completed", "failed", "cancelled", "timed_out", "interrupted", "expired"}
FAKE_KEY = "sk-test-not-a-real-key-0123456789"

# Long enough (about 5 s of rendering, ~0.5 GB peak) to still be running when we cancel / time out.
LONG_SRC = """piece "long" {
  instrument grain = synth.granular(source: "sine", grain: 80ms, density: 2000, jitter: 0.5)
  part tex on grain {
    at 0s: tone 120s at 330hz
  }
}
"""


def _forbidden_strings(tmp_path: Path) -> list[str]:
    return [str(tmp_path), str(tmp_path.resolve()), str(Path.home()), FAKE_KEY]


def _make_client(tmp_path: Path, **overrides: Any) -> TestClient:
    # Tests must not depend on the host's free disk space (#74): the 507 guard is off unless
    # a test sets min_free_bytes itself (see test_low_disk_space_refuses_new_jobs).
    overrides.setdefault("min_free_bytes", 0)
    settings = Settings(
        jobs_dir=tmp_path / "home" / "api" / "jobs",
        allowed_hosts=("127.0.0.1", "localhost", "testserver"),
        **overrides,
    )
    client = TestClient(create_app(settings))
    forbidden = _forbidden_strings(tmp_path)

    def no_local_paths(resp: httpx.Response) -> None:
        if resp.headers.get("content-type", "").startswith("application/json"):
            text = resp.read().decode("utf-8")
            for s in forbidden:
                assert s not in text, f"response leaks {s!r}: {text[:300]}"

    client.event_hooks = {"request": [], "response": [no_local_paths]}
    return client


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(h))
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)  # must never appear in any response
    return h


@pytest.fixture
def client(tmp_path: Path, home: Path) -> Iterator[TestClient]:
    with _make_client(tmp_path) as c:
        yield c


def _wait(client: TestClient, job_id: str, timeout: float = 120.0) -> dict[str, Any]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        job: dict[str, Any] = client.get(f"/jobs/{job_id}").json()
        if job["status"] in FINAL:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish in {timeout}s")


def _wait_running(client: TestClient, job_id: str, timeout: float = 60.0) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if client.get(f"/jobs/{job_id}").json()["status"] == "running":
            return
        time.sleep(0.05)
    raise AssertionError("job never started")


def _wav_from(client: TestClient, url: str) -> tuple[np.ndarray, int]:
    r = client.get(url)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")
    x, sr = sf.read(io.BytesIO(r.content), always_2d=True)
    return x, sr


def _rms_dbfs(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(x**2)) + 1e-12))


# ---------------------------------------------------------------- meta endpoints
def test_health_and_schema(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}
    schema = client.get("/schema").json()
    assert schema == music_ir_schema()
    committed = json.loads((ROOT / "schemas" / schema_filename()).read_text())
    assert schema == committed


def test_diagnostics_has_versions_and_no_secrets(client: TestClient) -> None:
    r = client.get("/diagnostics")
    d = r.json()
    assert d["versions"]["music_ir_schema"]
    assert d["default_provider"] == "rule-based"
    names = {p["name"]: p for p in d["providers"]}
    assert names["rule-based"]["available"] is True
    assert names["anthropic"]["available"] is True  # key present -> boolean only
    assert FAKE_KEY not in r.text and "API_KEY" not in r.text
    assert {rt["name"] for rt in d["runtimes"]} >= {"standalone", "plugin"}
    assert d["limits"]["max_source_bytes"] == MAX_SOURCE_BYTES


def test_committed_openapi_is_current() -> None:
    committed = (ROOT / "schemas" / "openapi.json").read_text(encoding="utf-8")
    assert committed == openapi_json(), "regenerate: uv run python -m musicascript.api.openapi"


# ---------------------------------------------------------------- language endpoints
def test_check_compile_format(client: TestClient, hello_src: str) -> None:
    r = client.post("/check", json={"source": hello_src}).json()
    assert r["ok"] is True
    bad = client.post("/check", json={"source": 'piece "x" { part p on nope { } }'}).json()
    assert bad["ok"] is False and bad["diagnostics"][0]["severity"] == "error"

    c = client.post("/compile", json={"source": hello_src}).json()
    assert c["ok"] is True and c["ir"]["title"] == "Hello, MusicaScript"
    c_bad = client.post("/compile", json={"source": "piece {"}).json()
    assert c_bad["ok"] is False and c_bad["ir"] is None and c_bad["diagnostics"]

    messy = "\n".join("   " + line for line in hello_src.splitlines())
    f = client.post("/format", json={"source": messy}).json()
    assert f["changed"] is True
    again = client.post("/format", json={"source": f["source"]}).json()
    assert again == {"source": f["source"], "changed": False}


def test_unknown_fields_rejected(client: TestClient, hello_src: str) -> None:
    r = client.post("/check", json={"source": hello_src, "api_key": "x"})
    assert r.status_code == 422


# ---------------------------------------------------------------- render + analyze
def test_render_source_then_analyze(client: TestClient, hello_src: str) -> None:
    r = client.post("/render", json={"source": hello_src, "sample_rate": 22050})
    assert r.status_code == 202
    job = _wait(client, r.json()["id"])
    assert job["status"] == "completed", job["error"]
    res = job["result"]
    assert res["render"]["sample_rate"] == 22050
    assert res["analysis"]["rms_dbfs"] > -50
    assert res["analysis"]["true_peak_dbfs"] <= -0.5
    files = job["files"]
    assert files["mix"] == f"/jobs/{job['id']}/files/mix.wav"
    assert set(files["stems"]) == {"melody", "wind"}
    x, sr = _wav_from(client, files["mix"])
    assert sr == 22050 and _rms_dbfs(x) > -50
    stem, _ = _wav_from(client, files["stems"]["melody"])
    assert _rms_dbfs(stem) > -60
    ir = client.get(files["ir"]).json()
    assert ir["title"] == "Hello, MusicaScript"

    a = client.post("/analyze", json={"job_id": job["id"], "max_frames": 64, "n_bands": 32})
    assert a.status_code == 200
    body = a.json()
    spec = body["spectrogram"]
    assert len(spec["frame_times_s"]) == 64 and len(spec["db"]) == 64
    assert len(spec["db"][0]) == 32 and len(spec["band_edges_hz"]) == 33
    assert max(max(col) for col in spec["db"]) > -60
    assert body["analysis"]["duration_s"] == pytest.approx(res["analysis"]["duration_s"])
    stem_a = client.post("/analyze", json={"job_id": job["id"], "file": "stems/wind.wav"})
    assert stem_a.status_code == 200
    assert (
        client.post("/analyze", json={"job_id": job["id"], "file": "piece.ir.json"}).status_code
        == 404
    )


def test_render_from_ir_and_bad_inputs(client: TestClient, hello_src: str) -> None:
    ir = client.post("/compile", json={"source": hello_src}).json()["ir"]
    r = client.post("/render", json={"ir": ir, "sample_rate": 22050})
    assert r.status_code == 202
    job = _wait(client, r.json()["id"])
    assert job["status"] == "completed", job["error"]
    assert job["files"]["source"] is None and job["files"]["mix"]

    assert client.post("/render", json={"ir": {"title": "x"}}).status_code == 422
    assert client.post("/render", json={}).status_code == 422
    assert client.post("/render", json={"source": hello_src, "ir": ir}).status_code == 422
    assert (
        client.post("/render", json={"source": hello_src, "sample_rate": 12345}).status_code == 422
    )


def test_render_warnings_reach_the_top_level_warnings(client: TestClient) -> None:
    """#147 item 4: the renderer's warnings (here the Nyquist guard, #137) were only in
    `result.render.warnings`; a client reading the top-level `warnings` missed them. They are
    now in both, after the compiler's diagnostics, in the same shape."""
    src = (
        'piece "nyquist" { instrument s = synth.sine() '
        "part p on s { at 0s: seq [20000hz:0.5s] } }\n"
    )
    job = _wait(
        client, client.post("/render", json={"source": src, "sample_rate": 22050}).json()["id"]
    )
    assert job["status"] == "completed", job["error"]
    res = job["result"]
    reported = res["render"]["warnings"]
    assert reported and all(isinstance(w, str) for w in reported)
    top = [w for w in res["warnings"] if w["code"] == "render"]
    assert [w["message"] for w in top] == reported
    assert all(w["severity"] == "warning" and w["line"] == 0 for w in top)


def test_render_without_render_warnings_adds_none(client: TestClient, hello_src: str) -> None:
    job = _wait(
        client,
        client.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"],
    )
    assert job["status"] == "completed", job["error"]
    assert "warnings" not in job["result"]["render"]
    assert not [w for w in job["result"]["warnings"] if w["code"] == "render"]


def test_render_compile_error_is_failed_job(client: TestClient) -> None:
    r = client.post("/render", json={"source": "piece {"})
    job = _wait(client, r.json()["id"])
    assert job["status"] == "failed"
    assert job["error"]["type"] == "MusicaError" and job["error"]["diagnostics"]
    assert client.post("/analyze", json={"job_id": job["id"]}).status_code == 409


# ---------------------------------------------------------------- compose
def test_compose_rule_based_end_to_end(client: TestClient) -> None:
    r = client.post(
        "/compose", json={"prompt": "a slow waltz", "max_iters": 2, "sample_rate": 22050}
    )
    assert r.status_code == 202
    first = r.json()
    assert first["kind"] == "compose" and first["progress"]["max_iters"] == 2
    job = _wait(client, first["id"])
    assert job["status"] == "completed", job["error"]
    res = job["result"]
    assert res["ok"] is True
    assert res["provider"] == "rule-based" and res["ai_generated"] is False
    # #161: the exported version's render report, where a render job has it (`result.render`)
    assert res["render"]["sample_rate"] == 22050 and res["render"]["midi_used"] is False
    assert "warnings" not in res["render"]  # nothing to warn about, as in a render job's report
    assert job["progress"]["iteration"] >= 1
    x, sr = _wav_from(client, job["files"]["mix"])
    assert sr == 22050 and _rms_dbfs(x) > -50 and np.max(np.abs(x)) <= 10 ** (-1 / 20) + 1e-3
    src = client.get(job["files"]["source"])
    assert src.status_code == 200 and "meter 3/4" in src.text
    assert client.post("/analyze", json={"job_id": job["id"]}).status_code == 200


def test_compose_validation(client: TestClient) -> None:
    assert client.post("/compose", json={"prompt": "x", "provider": "auto"}).status_code == 422
    assert client.post("/compose", json={"prompt": "x", "max_iters": 7}).status_code == 422
    assert client.post("/compose", json={"prompt": ""}).status_code == 422
    assert client.post("/compose", json={"prompt": "x", "api_key": "k"}).status_code == 422
    assert client.post("/compose", json={"prompt": "x" * 4001}).status_code == 413


# ---------------------------------------------------------------- jobs: cancel / timeout / limits
def test_cancel_running_job(client: TestClient) -> None:
    job_id = client.post("/render", json={"source": LONG_SRC, "sample_rate": 22050}).json()["id"]
    _wait_running(client, job_id)
    t0 = time.monotonic()
    r = client.post(f"/jobs/{job_id}/cancel")
    assert r.status_code == 200
    job = r.json()
    assert job["status"] == "cancelled" and job["error"]["type"] == "Cancelled"
    assert time.monotonic() - t0 < 10
    assert job["files"]["mix"] is None
    # cancelling again is a no-op
    assert client.post(f"/jobs/{job_id}/cancel").json()["status"] == "cancelled"


def test_job_timeout_and_concurrency_limit(tmp_path: Path, home: Path) -> None:
    with _make_client(tmp_path, render_timeout_s=1.0, max_pending_jobs=1, max_running_jobs=1) as c:
        job_id = c.post("/render", json={"source": LONG_SRC, "sample_rate": 22050}).json()["id"]
        busy = c.post("/render", json={"source": LONG_SRC})
        assert busy.status_code == 429
        job = _wait(c, job_id, timeout=30)
        assert job["status"] == "timed_out" and job["error"]["type"] == "Timeout"
        # the slot is free again
        again = c.post("/compose", json={"prompt": "x", "max_iters": 1, "sample_rate": 22050})
        assert again.status_code == 202
        c.post(f"/jobs/{again.json()['id']}/cancel")


def test_cancel_queued_compose(tmp_path: Path, home: Path) -> None:
    with _make_client(tmp_path, max_running_jobs=1, max_pending_jobs=3) as c:
        long_id = c.post("/render", json={"source": LONG_SRC, "sample_rate": 22050}).json()["id"]
        _wait_running(c, long_id)
        queued = c.post("/compose", json={"prompt": "texture", "max_iters": 1}).json()
        assert queued["status"] == "queued" and queued["progress"]["stage"] == "queued"
        job = c.post(f"/jobs/{queued['id']}/cancel").json()
        assert job["status"] == "cancelled" and job["started_at"] is None
        assert c.post(f"/jobs/{long_id}/cancel").json()["status"] == "cancelled"
        time.sleep(0.5)
        job_dir = tmp_path / "home" / "api" / "jobs"
        assert not (job_dir / long_id / "result.json").exists()
        assert not any((job_dir / queued["id"]).iterdir())


def test_unknown_job(client: TestClient) -> None:
    assert client.get("/jobs/" + "0" * 32).status_code == 404
    assert client.get("/jobs/not-a-job").status_code == 404
    assert client.post("/jobs/../cancel").status_code == 404
    assert client.post("/analyze", json={"job_id": "../../etc"}).status_code == 422


# ---------------------------------------------------------------- file access
def test_path_traversal_rejected(client: TestClient, tmp_path: Path, hello_src: str) -> None:
    job = _wait(
        client,
        client.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"],
    )
    base = f"/jobs/{job['id']}/files/"
    secret = tmp_path / "home" / "secret.json"
    secret.write_text('{"secret": true}')
    job_dir = tmp_path / "home" / "api" / "jobs" / job["id"]
    (job_dir / "link.json").symlink_to(secret)
    (job_dir / "stems" / "up.wav").symlink_to(job_dir / "mix.wav")
    attempts = [
        "../../secret.json",
        "..%2F..%2Fsecret.json",
        "%2e%2e/%2e%2e/secret.json",
        "stems/../../../secret.json",
        "/etc/passwd",
        "%2Fetc%2Fpasswd",
        "link.json",
        "stems/up.wav",
        ".hidden.json",
        "a/b/c.wav",
        "mix.wav%00.json",
        "stems",
        "nonexistent.wav",
    ]
    for rel in attempts:
        r = client.get(base + rel)
        assert r.status_code == 404, (rel, r.status_code)
        assert "secret" not in r.text
    assert client.get(base + "mix.wav").status_code == 200
    other = "f" * 32
    assert client.get(f"/jobs/{other}/files/mix.wav").status_code == 404


# ---------------------------------------------------------------- request limits
def test_oversize_requests_rejected(client: TestClient) -> None:
    limit = client.app.state.settings.max_request_bytes  # type: ignore[attr-defined]
    huge = json.dumps({"source": "x" * (limit + 10)})
    r = client.post("/check", content=huge, headers={"content-type": "application/json"})
    assert r.status_code == 413

    def chunks() -> Iterator[bytes]:  # no Content-Length: streamed body
        yield b'{"source": "'
        for _ in range(limit // 65536 + 2):
            yield b"x" * 65536
        yield b'"}'

    r = client.post("/check", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413
    big_src = "// " + "x" * MAX_SOURCE_BYTES
    for path in ("/check", "/compile", "/format", "/render"):
        assert client.post(path, json={"source": big_src}).status_code == 413, path


# ---------------------------------------------------------------- host / CORS
def test_host_allow_list_and_cors(client: TestClient) -> None:
    assert client.get("/health", headers={"host": "evil.example"}).status_code == 400
    ok = client.get("/health", headers={"origin": "http://localhost:3000"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:3000"
    bad = client.get("/health", headers={"origin": "https://evil.example"})
    assert bad.status_code == 403 and "access-control-allow-origin" not in bad.headers
    pre = client.options(
        "/render",
        headers={"origin": "http://evil.example", "access-control-request-method": "POST"},
    )
    assert pre.status_code == 403
    local_pre = client.options(
        "/render",
        headers={"origin": "http://127.0.0.1:3000", "access-control-request-method": "POST"},
    )
    assert local_pre.status_code == 200
    # [::1] is not offered (Starlette cannot parse "[::1]:port")
    assert client.get("/health", headers={"host": "[::1]:8765"}).status_code == 400


def _cors_probe(client: TestClient, origin: str) -> tuple[int, str | None, int]:
    """(GET status, its allow-origin header, POST /check status) for a browser `origin`."""
    r = client.get("/health", headers={"origin": origin})
    post = client.post("/check", json={"source": "x"}, headers={"origin": origin})
    return r.status_code, r.headers.get("access-control-allow-origin"), post.status_code


def test_cors_allows_only_the_studio_ui_origin(client: TestClient) -> None:
    """#192 L1: the Studio UI origin is allowed; another local port is not."""
    for ui in ("http://127.0.0.1:3000", "http://localhost:3000"):
        status, allow, _ = _cors_probe(client, ui)
        assert status == 200 and allow == ui
    for other in (
        "http://127.0.0.1:3001",
        "http://localhost:8080",
        "http://localhost",
        "http://[::1]:3000",
        "https://127.0.0.1:3000",
        "http://127.0.0.1:3000/",
    ):
        status, allow, post_status = _cors_probe(client, other)
        assert (status, allow, post_status) == (403, None, 403), other
        pre = client.options(
            "/render", headers={"origin": other, "access-control-request-method": "POST"}
        )
        assert pre.status_code == 403 and "access-control-allow-origin" not in pre.headers


def test_cors_opt_in_origin(tmp_path: Path, home: Path) -> None:
    extra = "http://127.0.0.1:3123"
    origins = (*Settings().allowed_origins, extra)
    with _make_client(tmp_path, allowed_origins=origins) as c:
        status, allow, _ = _cors_probe(c, extra)
        assert status == 200 and allow == extra
        assert _cors_probe(c, "http://127.0.0.1:3000")[:2] == (200, "http://127.0.0.1:3000")
        assert _cors_probe(c, "http://127.0.0.1:3124") == (403, None, 403)


def test_parse_origin_accepts_only_exact_loopback_origins() -> None:
    from musicascript.api.settings import OriginError, parse_origin

    ok = {
        "http://127.0.0.1:3123": "http://127.0.0.1:3123",
        "HTTP://LocalHost:4000": "http://localhost:4000",
        "http://[::1]:5173": "http://[::1]:5173",
        "https://localhost:443": "https://localhost",
        "http://127.0.0.1:80": "http://127.0.0.1",
        "http://localhost": "http://localhost",
    }
    for raw, want in ok.items():
        assert parse_origin(raw) == want, raw
    for bad in (
        "*",
        "http://*:3000",
        "http://localhost:*",
        "http://127.0.0.1:3000/",
        "http://127.0.0.1:3000/ui",
        "http://127.0.0.1:3000?x=1",
        "http://127.0.0.1:3000#x",
        "http://user@127.0.0.1:3000",
        "http://127.0.0.1:",
        "http://127.0.0.1:0",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:abc",
        "http://127.0.0.2:3000",
        "http://localhost.evil.example:3000",
        "http://evil.example",
        "https://example.com:3000",
        "ftp://localhost:3000",
        "null",
        "127.0.0.1:3000",
        "",
        "http://lоcalhost:3000",  # Cyrillic о
    ):
        with pytest.raises(OriginError):
            parse_origin(bad)


def test_serve_allow_origin(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    seen: list[tuple[str, ...]] = []

    def fake_run(app: Any, **_: Any) -> None:
        seen.append(app.state.settings.allowed_origins)
        app.state.jobs.shutdown()

    monkeypatch.setattr(uvicorn, "run", fake_run)
    args = ["serve", "--allow-origin", "http://127.0.0.1:3123", "--allow-origin"]
    assert main([*args, "HTTP://LOCALHOST:3000"]) == 0
    assert seen == [("http://127.0.0.1:3000", "http://localhost:3000", "http://127.0.0.1:3123")]
    assert main(["serve"]) == 0
    assert seen[-1] == ("http://127.0.0.1:3000", "http://localhost:3000")
    for bad in ("http://*:3000", "http://example.com:3000", "http://127.0.0.1:3000/x"):
        assert main(["serve", "--allow-origin", bad]) == 2
    assert len(seen) == 2


# ---------------------------------------------------------------- assets
def test_assets_empty_registry(client: TestClient, home: Path) -> None:
    r = client.get("/assets").json()
    assert r["total"] == 0 and r["assets"] == []
    assert not (home / "registry.sqlite").exists()
    assert client.get("/assets/audio_" + "0" * 20).status_code == 404
    assert client.get("/assets?kind=exe").status_code == 422


def test_assets_search_returns_ids_not_paths(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    lib = tmp_path / "lib"
    (lib / "drums").mkdir(parents=True)
    t = np.arange(4410) / 44100
    sf.write(str(lib / "drums" / "Kick One.wav"), 0.5 * np.sin(2 * np.pi * 60 * t), 44100)
    sf.write(str(lib / "Pad.wav"), 0.5 * np.sin(2 * np.pi * 220 * t), 44100)
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "lib"\npath = "{lib}"\n')
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
    r = client.get("/assets", params={"q": "kick"})
    body = r.json()
    assert body["total"] == 1
    item = body["assets"][0]
    assert item["kind"] == "audio" and item["id"].startswith("audio_")
    assert "abs_path" not in item and "rel_path" not in item
    assert "drums" not in r.text  # relative layout is private too
    one = client.get(f"/assets/{item['id']}")
    assert one.status_code == 200 and one.json()["id"] == item["id"]
    assert client.get("/assets", params={"limit": 1}).json()["total"] == 2
    assert len(client.get("/assets", params={"limit": 1}).json()["assets"]) == 1


# ---------------------------------------------------------------- serve
def test_serve_is_loopback_only() -> None:
    for h in ("127.0.0.1", "localhost", "127.0.0.2"):
        assert is_loopback(h)
    for h in ("0.0.0.0", "192.168.1.2", "::", "::1", "127.evil.example", "example.com"):
        assert not is_loopback(h)
    assert main(["serve", "--host", "0.0.0.0"]) == 2
    assert main(["serve", "--host", "::1"]) == 2


# ---------------------------------------------------------------- CSRF / cross-site (review #42)
def test_cross_site_requests_refused(client: TestClient, hello_src: str) -> None:
    body = json.dumps({"prompt": "x", "max_iters": 1}).encode()
    jobs_dir = client.app.state.settings.jobs_dir  # type: ignore[attr-defined]
    before = set(jobs_dir.iterdir())
    evil = "https://evil.example"
    # sendBeacon / no-cors fetch: no or simple content type, foreign Origin
    for headers in (
        {"origin": evil},
        {"origin": evil, "content-type": "text/plain"},
        {"origin": evil, "content-type": "application/json"},
        {"origin": "null", "content-type": "application/json"},
        {"origin": "http://localhost.evil.example:3000", "content-type": "application/json"},
        {"sec-fetch-site": "cross-site", "content-type": "application/json"},
    ):
        req = client.build_request("POST", "/compose", content=body, headers=headers)
        if "content-type" not in headers:
            req.headers.pop("content-type", None)
        assert client.send(req).status_code == 403, headers
    # same-origin-less requests still need a JSON content type (no simple CORS requests)
    for ctype in (None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        req = client.build_request("POST", "/render", content=json.dumps({"source": hello_src}))
        req.headers.pop("content-type", None)
        if ctype:
            req.headers["content-type"] = ctype
        assert client.send(req).status_code == 415, ctype
    assert set(jobs_dir.iterdir()) == before  # nothing was started
    ok = client.post(
        "/check", json={"source": hello_src}, headers={"origin": "http://localhost:3000"}
    )
    assert ok.status_code == 200


def test_ai_providers_need_server_side_opt_in(client: TestClient) -> None:
    for name in ("claude-code", "anthropic", "openai"):
        r = client.post("/compose", json={"prompt": "x", "provider": name})
        assert r.status_code == 403 and "--allow-provider" in r.text
    d = {p["name"]: p for p in client.get("/diagnostics").json()["providers"]}
    assert d["rule-based"]["enabled"] is True
    assert d["anthropic"]["enabled"] is False and d["anthropic"]["available"] is True


# ---------------------------------------------------------------- served files (review #42)
def test_bookkeeping_json_not_served_and_json_redacted(client: TestClient) -> None:
    job = _wait(
        client,
        client.post("/compose", json={"prompt": "x", "max_iters": 1, "sample_rate": 22050}).json()[
            "id"
        ],
    )
    base = f"/jobs/{job['id']}/files/"
    for rel in ("result.json", "error.json", "report.json", "stems/x.json", "piece.wav.json"):
        assert client.get(base + rel).status_code == 404, rel
    assert client.get(base + "iter1.msc").status_code == 200
    ir = client.get(base + "piece.ir.json")
    assert ir.status_code == 200 and ir.json()["schema_version"]


def test_ir_file_keeps_slash_strings(client: TestClient) -> None:
    src = 'piece "Etude /a/b for ~/x" { instrument s = synth.sine() part p on s { at 0s: seq [A4:1s] } }'
    job = _wait(
        client, client.post("/render", json={"source": src, "sample_rate": 22050}).json()["id"]
    )
    assert job["status"] == "completed", job["error"]
    ir = client.get(job["files"]["ir"]).json()
    assert ir["title"] == "Etude /a/b for ~/x"


def test_asset_error_paths_redacted(client: TestClient, home: Path, tmp_path: Path) -> None:
    """repro2: a corrupt registered sample must not leak its root path via the job error."""
    lib = tmp_path / "lib" / "private-folder"
    lib.mkdir(parents=True)
    t = np.arange(4410) / 44100
    sf.write(str(lib / "tone.wav"), 0.5 * np.sin(2 * np.pi * 220 * t), 44100)
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "lib"\npath = "{lib}"\n')
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
        aid = assets.list_assets(con, "audio")[0]["id"]
    (lib / "tone.wav").write_bytes(b"RIFF" + b"\0" * 100)
    src = (
        'piece "s" { length 1s '
        f'instrument smp = sampler(asset: "{aid}", root: 440hz) '
        "part p on smp { at 0s: seq [A4:500ms] } }"
    )
    job = _wait(
        client, client.post("/render", json={"source": src, "sample_rate": 22050}).json()["id"]
    )
    assert job["status"] == "failed"
    text = json.dumps(job)
    assert "private-folder" not in text and str(lib) not in text
    assert client.get(f"/jobs/{job['id']}/files/error.json").status_code == 404


def test_redactor_paths(tmp_path: Path, home: Path) -> None:
    from musicascript.api.security import Redactor

    root = tmp_path / "Volumes" / "Samples"
    root.mkdir(parents=True)
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "ext"\npath = "{root}"\n')
    r = Redactor(Settings(jobs_dir=home / "api" / "jobs"))
    assert r(f"cannot read {root}/drums/kick.wav") == "cannot read <root:ext>/drums/kick.wav"
    assert r("x /private/var/folders/ab/T/y.wav z") == "x <path> z"
    assert r("open ~/Music/secret/a.wav") == "open <path>"
    assert r(f"{home}/api/jobs/abc") == "<jobs>/abc"
    for keep in ("meter 3/4", "1/2 step", "stems/a.wav", "http://localhost:3000"):
        assert r(keep) == keep


# ---------------------------------------------------------------- /analyze memory (review #42)
def test_analyze_reuses_job_analysis_and_caps_stems(
    tmp_path: Path, home: Path, hello_src: str
) -> None:
    with _make_client(tmp_path, max_sync_analyze_samples=1000) as c:
        job = _wait(
            c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        )
        a = c.post("/analyze", json={"job_id": job["id"], "max_frames": 16}).json()
        assert a["analysis"] == job["result"]["analysis"] and a["analysis_note"] is None
        s = c.post("/analyze", json={"job_id": job["id"], "file": "stems/wind.wav"}).json()
        assert s["analysis"] is None and "samples" in s["analysis_note"]
        assert len(s["spectrogram"]["db"]) == 256


def test_analyze_note_when_the_job_stored_no_mix_analysis(
    tmp_path: Path, home: Path, hello_src: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#174: a large file without a stored analysis gets an accurate note: it does not claim the
    analysis is "kept for the mix (computed by the job)" when the job has none."""
    with _make_client(tmp_path, max_sync_analyze_samples=1000) as c:
        job = _wait(
            c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        )
        monkeypatch.setattr("musicascript.api.app.mix_analysis", lambda result: None)
        a = c.post("/analyze", json={"job_id": job["id"], "max_frames": 16}).json()
        assert a["analysis"] is None
        note = a["analysis_note"]
        assert "more than 1000 samples" in note and "stored no analysis" in note
        assert "kept for the mix" not in note and "computed by the job" not in note
        assert a["spectrogram"]["db"]  # the spectrogram is still computed


# ---------------------------------------------------------------- /analyze supersede (#161)
def _slow_spectrogram(
    monkeypatch: pytest.MonkeyPatch, started: threading.Event, release: threading.Event
) -> None:
    """The first `/analyze` blocks inside the spectrogram (as a long one would) until it is
    superseded or `release` is set; later ones run normally."""
    from musicascript.analysis import AnalysisCancelled, spectrogram_file

    calls = {"n": 0}

    def slow(path: str, **kw: Any) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            stop = kw["should_stop"]
            started.set()
            t0 = time.monotonic()
            while not release.is_set() and time.monotonic() - t0 < 20:
                if stop():
                    raise AnalysisCancelled
                time.sleep(0.01)
        return spectrogram_file(path, **kw)

    monkeypatch.setattr("musicascript.api.app.spectrogram_file", slow)


def _two_rendered_jobs(c: TestClient, src: str) -> list[str]:
    ids = [c.post("/render", json={"source": src, "sample_rate": 22050}).json()["id"] for _ in "ab"]
    for i in ids:
        assert _wait(c, i)["status"] == "completed"
    return ids


def test_analyze_for_a_newer_job_supersedes_a_stale_one(
    tmp_path: Path, home: Path, hello_src: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A quick re-render used to wait 30 s for the old job's analysis, then get 429."""
    started, release = threading.Event(), threading.Event()
    _slow_spectrogram(monkeypatch, started, release)
    with _make_client(tmp_path) as c:
        old, new = _two_rendered_jobs(c, hello_src)
        stale: dict[str, httpx.Response] = {}
        t = threading.Thread(
            target=lambda: stale.setdefault("r", c.post("/analyze", json={"job_id": old}))
        )
        t.start()
        assert started.wait(30)
        t0 = time.monotonic()
        fresh = c.post("/analyze", json={"job_id": new, "max_frames": 16})
        assert fresh.status_code == 200 and fresh.json()["job_id"] == new
        assert time.monotonic() - t0 < 10  # not the 30 s wait
        t.join(30)
        release.set()
        assert stale["r"].status_code == 409 and "superseded" in stale["r"].json()["detail"]


def test_analyze_for_the_same_job_still_queues(
    tmp_path: Path, home: Path, hello_src: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two views of the shown job (mix, then a stem) do not cancel each other."""
    started, release = threading.Event(), threading.Event()
    _slow_spectrogram(monkeypatch, started, release)
    with _make_client(tmp_path) as c:
        job = c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        assert _wait(c, job)["status"] == "completed"
        first: dict[str, httpx.Response] = {}
        t = threading.Thread(
            target=lambda: first.setdefault("r", c.post("/analyze", json={"job_id": job}))
        )
        t.start()
        assert started.wait(30)
        threading.Timer(0.5, release.set).start()
        stem = c.post("/analyze", json={"job_id": job, "file": "stems/wind.wav"})
        t.join(30)
        assert stem.status_code == 200 and first["r"].status_code == 200


# ---------------------------------------------------------------- retention (review #42)
def test_retention_prunes_old_jobs(tmp_path: Path, home: Path, hello_src: str) -> None:
    jobs_dir = tmp_path / "home" / "api" / "jobs"
    stale = jobs_dir / ("a" * 32)
    stale.mkdir(parents=True)
    (stale / "mix.wav").write_bytes(b"0" * 1000)  # left over from an earlier server run
    old = time.time() - 30 * 24 * 3600
    import os

    os.utime(stale, (old, old))
    with _make_client(tmp_path, max_retained_jobs=2) as c:
        ids = []
        for _ in range(3):
            j = c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()
            ids.append(_wait(c, j["id"])["id"])
        assert not stale.exists()  # TTL
        # count limit: oldest pruned, its history row is kept as `expired` without files
        pruned = c.get(f"/jobs/{ids[0]}").json()
        assert pruned["status"] == "expired" and pruned["files"]["mix"] is None
        assert not (jobs_dir / ids[0]).exists()
        assert c.get(f"/jobs/{ids[2]}").json()["status"] == "completed"
        # job dirs only: the (empty) .trash dir stays while the server runs (#61)
        assert len([d for d in jobs_dir.iterdir() if d.name != ".trash"]) <= 2
        assert oct(jobs_dir.stat().st_mode & 0o777) == "0o700"
    with _make_client(tmp_path, max_jobs_bytes=1) as c:
        c.post("/render", json={"source": hello_src, "sample_rate": 22050})
        assert not (jobs_dir / ids[2]).exists()  # byte limit
    with _make_client(tmp_path, min_free_bytes=1 << 62) as c:
        assert c.post("/render", json={"source": hello_src}).status_code == 507


def test_low_disk_space_refuses_new_jobs(
    tmp_path: Path, home: Path, hello_src: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 507 guard, with a faked free-space probe instead of the host's real disk (#74)."""
    from musicascript.api import jobs as jobs_mod

    assert Settings().min_free_bytes == 1024**3  # production default unchanged
    limit = 1024**3
    free = {"bytes": limit - 1}
    probed: list[Path] = []

    def fake_free_bytes(path: Path) -> int:
        probed.append(path)
        return free["bytes"]

    monkeypatch.setattr(jobs_mod, "_free_bytes", fake_free_bytes)
    jobs_dir = tmp_path / "home" / "api" / "jobs"
    with _make_client(tmp_path, min_free_bytes=limit) as c:
        r = c.post("/render", json={"source": hello_src, "sample_rate": 22050})
        assert r.status_code == 507 and "disk space" in r.json()["detail"]
        assert probed and all(p == jobs_dir for p in probed)
        assert c.get("/jobs").json()["total"] == 0  # refused: no row, no job dir
        assert [d for d in jobs_dir.iterdir() if d.name != ".trash"] == []
        free["bytes"] = limit  # exactly at the limit is enough
        job = _wait(
            c, c.post("/render", json={"source": hello_src, "sample_rate": 22050}).json()["id"]
        )
        assert job["status"] == "completed", job["error"]


# ---------------------------------------------------------------- orphan worker (review #42)
ORPHAN_SCRIPT = """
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
    print(job.pid, flush=True)
    time.sleep(1.0)
    os.kill(os.getpid(), 9)  # server dies without cleaning up
"""


def test_worker_dies_with_server(tmp_path: Path, home: Path) -> None:
    import os
    import subprocess
    import sys

    script = tmp_path / "server.py"
    script.write_text(ORPHAN_SCRIPT)
    # Popen + wait(): the orphan inherits stdout, so waiting for EOF would wait for it too
    p = subprocess.Popen(
        [sys.executable, str(script), str(tmp_path / "jobs"), LONG_SRC],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert p.stdout is not None
    pid = int(p.stdout.readline())
    assert p.wait(timeout=60) == -9
    t0 = time.monotonic()
    # the orphan would otherwise keep rendering for several more seconds
    while time.monotonic() - t0 < 2.0:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.killpg(pid, 9)
        raise AssertionError("worker outlived the server")


def test_analyze_gate_busy_and_supersede_without_http() -> None:
    from musicascript.api.analyze_gate import AnalyzeBusy, AnalyzeGate, AnalyzeSuperseded

    gate = AnalyzeGate(wait_s=0.2)
    with gate.enter("a") as held:
        with pytest.raises(AnalyzeBusy):  # same job: waits, then gives up (429)
            with gate.enter("a"):
                pass
        assert not held.should_stop()
        with pytest.raises(AnalyzeBusy):  # another job: the holder (this thread) ignores ...
            with gate.enter("b"):
                pass
        assert held.should_stop()  # ... that it has been told to stop
        with pytest.raises(AnalyzeSuperseded):
            held.check()
    with gate.enter("b") as t:  # the slot was released
        assert not t.should_stop()

    # a request still waiting for the slot gives up as soon as one for another job arrives
    waiting: dict[str, BaseException] = {}
    gate = AnalyzeGate(wait_s=10)

    def wait_for_a() -> None:
        try:
            with gate.enter("a"):
                pass
        except BaseException as e:
            waiting["e"] = e

    def wait_for_b() -> None:
        with gate.enter("b"):
            pass

    with gate.enter("a"):
        t1 = threading.Thread(target=wait_for_a)
        t1.start()
        time.sleep(0.2)
        t2 = threading.Thread(target=wait_for_b)
        t2.start()
        t1.join(5)
        assert isinstance(waiting.get("e"), AnalyzeSuperseded)
    t2.join(5)
    assert not t2.is_alive()

"""Local HTTP API tests (TestClient, no network, no real LLM; rule-based provider only)."""

from __future__ import annotations

import io
import json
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
FINAL = {"completed", "failed", "cancelled", "timed_out"}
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
    assert "access-control-allow-origin" not in bad.headers
    pre = client.options(
        "/render",
        headers={"origin": "http://evil.example", "access-control-request-method": "POST"},
    )
    assert pre.status_code == 400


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
    for h in ("127.0.0.1", "localhost", "::1", "127.0.0.2"):
        assert is_loopback(h)
    for h in ("0.0.0.0", "192.168.1.2", "::", "127.evil.example", "example.com"):
        assert not is_loopback(h)
    assert main(["serve", "--host", "0.0.0.0"]) == 2

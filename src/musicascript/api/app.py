"""Local HTTP API for the MusicaScript UI. Thin layer over lang / ir / runtime / analysis /
agent / assets: no musical logic lives here.

Security model (see docs/SECURITY.md): loopback only, Host header allow-list (DNS rebinding),
CORS for local dev origins only, request size limit, bounded killable jobs, file access only
inside a job's own directory, no credentials in requests, no absolute paths in responses.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import ipaddress
import json
import platform
import re
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import soundfile as sf
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from musicascript import assets
from musicascript.agent import providers as prov
from musicascript.agent.loop import MAX_ITERS_HARD
from musicascript.analysis import analyze, spectrogram
from musicascript.assets.registry import PUBLIC_SCHEMA
from musicascript.assets.scanner import safe_lstat
from musicascript.ir import SCHEMA_VERSION, MigrationError, load_ir, music_ir_schema
from musicascript.lang import compiler
from musicascript.lang.compiler import check_source, compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.formatter import format_source
from musicascript.lang.parser import MAX_SOURCE_BYTES
from musicascript.runtime.standalone import renderer

from .jobs import FINAL, Job, JobLimitError, JobManager
from .models import AnalyzeBody, ComposeBody, RenderBody, SourceBody
from .settings import Settings

API_VERSION = "0.1.0"
_FILE_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}(/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99})?$")
_MEDIA = {".wav": "audio/wav", ".msc": "text/plain; charset=utf-8", ".json": "application/json"}

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class _TooLarge(Exception):
    pass


class BodyLimitMiddleware:
    """Reject request bodies above `max_bytes` (declared or streamed) with 413."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app, self.max_bytes = app, max_bytes

    async def _reject(self, send: Send) -> None:
        body = json.dumps({"detail": f"request body exceeds {self.max_bytes} bytes"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.max_bytes):
            await self._reject(send)
            return
        seen = 0
        started = overflow = False

        async def limited_receive() -> Message:
            nonlocal seen, overflow
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > self.max_bytes:
                    overflow = True
                    raise _TooLarge
            return msg

        async def tracking_send(msg: Message) -> None:
            nonlocal started
            if overflow:
                # the app may have turned _TooLarge into its own error response: replace it
                if not started and msg["type"] == "http.response.start":
                    started = True
                    await self._reject(send)
                return
            started = started or msg["type"] == "http.response.start"
            await send(msg)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _TooLarge:
            if not started:
                started = True
                await self._reject(send)


def _check_source_size(source: str) -> None:
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise HTTPException(413, f"source exceeds {MAX_SOURCE_BYTES} bytes")


class _Redactor:
    """Replace local absolute prefixes in outgoing data with placeholders."""

    def __init__(self, settings: Settings) -> None:
        pairs = {
            str(settings.jobs_dir.expanduser()): "<jobs>",
            str(settings.jobs_dir.expanduser().resolve()): "<jobs>",
            str(assets.home_dir().expanduser()): "<musicascript-home>",
            str(assets.home_dir().expanduser().resolve()): "<musicascript-home>",
            str(Path.home()): "~",
        }
        self.pairs = sorted(pairs.items(), key=lambda kv: -len(kv[0]))

    def __call__(self, v: Any) -> Any:
        if isinstance(v, str):
            for prefix, repl in self.pairs:
                v = v.replace(prefix, repl)
            return v
        if isinstance(v, dict):
            return {k: self(x) for k, x in v.items()}
        if isinstance(v, list | tuple):
            return [self(x) for x in v]
        return v


def _version(dist: str) -> str | None:
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    jobs = JobManager(cfg)
    redact = _Redactor(cfg)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        jobs.shutdown()

    app = FastAPI(
        title="MusicaScript local API",
        version=API_VERSION,
        description="Local-only API used by the MusicaScript UI. Binds to loopback.",
        lifespan=lifespan,
    )
    app.state.jobs = jobs
    app.state.settings = cfg
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=cfg.cors_origin_regex,
        allow_methods=["GET", "POST"],
        allow_headers=["content-type"],
        allow_credentials=False,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(cfg.allowed_hosts))
    app.add_middleware(BodyLimitMiddleware, max_bytes=cfg.max_request_bytes)

    # ------------------------------------------------------------ helpers
    def job_url(job: Job, rel: str) -> str:
        return f"/jobs/{job.id}/files/{rel}"

    def job_files(job: Job) -> dict[str, Any]:
        mix = "mix.wav" if job.kind == "render" else "piece.wav"
        out: dict[str, Any] = {"mix": None, "stems": {}, "ir": None, "source": None}
        if (job.dir / mix).is_file():
            out["mix"] = job_url(job, mix)
        stems = job.dir / "stems"
        if stems.is_dir():
            out["stems"] = {
                p.stem: job_url(job, f"stems/{p.name}") for p in sorted(stems.glob("*.wav"))
            }
        if (job.dir / "piece.ir.json").is_file():
            out["ir"] = job_url(job, "piece.ir.json")
        if (job.dir / "piece.msc").is_file():
            out["source"] = job_url(job, "piece.msc")
        return out

    def job_view(job: Job) -> dict[str, Any]:
        view = {
            "id": job.id,
            "kind": job.kind,
            "status": job.status,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "timeout_s": job.timeout_s,
            "progress": job.progress(),
            "result": job.result,
            "error": job.error,
            "files": job_files(job) if job.status in FINAL else None,
            "url": f"/jobs/{job.id}",
        }
        return redact(view)  # type: ignore[no-any-return]

    def get_job(job_id: str) -> Job:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "unknown job id")
        return job

    def submit(kind: Any, payload: dict[str, Any]) -> JSONResponse:
        try:
            job = jobs.submit(kind, payload)
        except JobLimitError as e:
            raise HTTPException(429, str(e)) from e
        return JSONResponse(job_view(job), status_code=202)

    def resolve_job_file(job: Job, rel: str) -> Path:
        parts = rel.split("/")
        if not _FILE_RE.match(rel) or any(p in ("", ".", "..") for p in parts):
            raise HTTPException(404, "no such file")
        base = job.dir.resolve()
        target = base.joinpath(*parts)
        if (
            target.suffix not in _MEDIA
            or safe_lstat(base, target) is None  # symlinks / missing
            or not target.resolve().is_relative_to(base)
            or not target.is_file()
        ):
            raise HTTPException(404, "no such file")
        return target

    # ------------------------------------------------------------ meta
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/diagnostics")
    def diagnostics() -> dict[str, Any]:
        """Versions, available providers/runtimes and limits. Never env values or paths."""
        providers = [
            {"name": "rule-based", "available": True, "is_ai": False, "paid_api": False},
            {
                "name": "claude-code",
                "available": shutil.which("claude") is not None,
                "is_ai": True,
                "paid_api": False,
            },
            {
                "name": "anthropic",
                "available": prov.AnthropicProvider.available(),
                "is_ai": True,
                "paid_api": True,
            },
            {
                "name": "openai",
                "available": prov.OpenAIProvider.available(),
                "is_ai": True,
                "paid_api": True,
            },
        ]
        return {
            "api_version": API_VERSION,
            "versions": {
                "musicascript": _version("musicascript"),
                "python": platform.python_version(),
                "music_ir_schema": SCHEMA_VERSION,
                "standalone_engine": renderer.ENGINE_ID,
                "fastapi": _version("fastapi"),
                "numpy": _version("numpy"),
                "scipy": _version("scipy"),
            },
            "providers": providers,
            "default_provider": "rule-based",
            "runtimes": [
                {"name": "standalone", "available": True},
                {"name": "plugin", "available": importlib.util.find_spec("pedalboard") is not None},
            ],
            "limits": {
                "max_source_bytes": MAX_SOURCE_BYTES,
                "max_request_bytes": cfg.max_request_bytes,
                "max_prompt_chars": cfg.max_prompt_chars,
                "max_events": compiler.MAX_EVENTS,
                "max_duration_s": compiler.MAX_DURATION_S,
                "max_compose_iters": MAX_ITERS_HARD,
                "max_running_jobs": cfg.max_running_jobs,
                "max_pending_jobs": cfg.max_pending_jobs,
                "render_timeout_s": cfg.render_timeout_s,
                "compose_timeout_s": cfg.compose_timeout_s,
                "renderer_wall_clock_s": renderer.MAX_RENDER_SECONDS_WALL,
                "sample_rates": [22050, 44100, 48000, 96000],
            },
        }

    @app.get("/schema")
    def schema() -> dict[str, Any]:
        return music_ir_schema()

    # ------------------------------------------------------------ language
    @app.post("/check")
    def check(body: SourceBody) -> dict[str, Any]:
        _check_source_size(body.source)
        diags = check_source(body.source)
        return {
            "ok": not any(d.severity == "error" for d in diags),
            "diagnostics": [d.to_dict() for d in diags],
        }

    @app.post("/compile")
    def compile_(body: SourceBody) -> dict[str, Any]:
        _check_source_size(body.source)
        try:
            ir, diags = compile_source(body.source)
        except MusicaError as e:
            return {"ok": False, "ir": None, "diagnostics": [d.to_dict() for d in e.diagnostics]}
        return {
            "ok": True,
            "ir": ir.model_dump(mode="json"),
            "diagnostics": [d.to_dict() for d in diags],
        }

    @app.post("/format")
    def format_(body: SourceBody) -> dict[str, Any]:
        _check_source_size(body.source)
        out = format_source(body.source)
        return {"source": out, "changed": out != body.source}

    # ------------------------------------------------------------ jobs
    @app.post("/render", status_code=202)
    def render_(body: RenderBody) -> JSONResponse:
        payload: dict[str, Any] = {"sample_rate": body.sample_rate, "source": None}
        if body.source is not None:
            _check_source_size(body.source)
            payload["source"] = body.source
        else:
            ir_json = json.dumps(body.ir)
            try:
                load_ir(ir_json)
            except (ValidationError, MigrationError, ValueError) as e:
                raise HTTPException(422, f"invalid Music IR: {str(e)[:1000]}") from e
            payload["ir_json"] = ir_json
        return submit("render", payload)

    @app.post("/compose", status_code=202)
    def compose_(body: ComposeBody) -> JSONResponse:
        if len(body.prompt) > cfg.max_prompt_chars:
            raise HTTPException(413, f"prompt exceeds {cfg.max_prompt_chars} characters")
        return submit("compose", body.model_dump())

    @app.get("/jobs/{job_id}")
    def job_status(job_id: str) -> dict[str, Any]:
        return job_view(get_job(job_id))

    @app.post("/jobs/{job_id}/cancel")
    def job_cancel(job_id: str) -> dict[str, Any]:
        job = get_job(job_id)
        if job.status not in FINAL:
            jobs.cancel(job)
            job.done.wait(10)
        return job_view(job)

    @app.get("/jobs/{job_id}/files/{rel:path}")
    def job_file(job_id: str, rel: str) -> FileResponse:
        job = get_job(job_id)
        path = resolve_job_file(job, rel)
        return FileResponse(path, media_type=_MEDIA[path.suffix], filename=path.name)

    @app.post("/analyze")
    def analyze_(body: AnalyzeBody) -> dict[str, Any]:
        job = get_job(body.job_id)
        if job.status != "completed":
            raise HTTPException(409, f"job is {job.status}, not completed")
        rel = body.file or ("mix.wav" if job.kind == "render" else "piece.wav")
        if not rel.endswith(".wav"):
            raise HTTPException(404, "no such file")
        path = resolve_job_file(job, rel)
        x, sr = sf.read(str(path), always_2d=True)
        return {
            "job_id": job.id,
            "file": rel,
            "analysis": analyze(x, sr),
            "spectrogram": spectrogram(x, sr, max_frames=body.max_frames, n_bands=body.n_bands),
        }

    # ------------------------------------------------------------ assets
    @app.get("/assets")
    def assets_list(
        q: str = Query(default="", max_length=200),
        kind: str | None = Query(default=None, max_length=16),
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> dict[str, Any]:
        """Search the local registry. Public view only: stable ids, never paths."""
        if kind is not None and kind not in assets.KINDS:
            raise HTTPException(422, f"kind must be one of {', '.join(assets.KINDS)}")
        if not assets.registry_path().is_file():
            return {"schema": PUBLIC_SCHEMA, "total": 0, "assets": []}
        with assets.connect() as con:
            items = assets.list_assets(con, kind)
        needle = q.casefold()
        hits = [a for a in items if needle in a["name"].casefold()]
        return {
            "schema": PUBLIC_SCHEMA,
            "total": len(hits),
            "assets": [redact(assets.to_public(a)) for a in hits[:limit]],
        }

    @app.get("/assets/{asset_id}")
    def asset_get(asset_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[a-z0-9]{2,8}_[0-9a-f]{20}", asset_id):
            raise HTTPException(404, "unknown asset id")
        if not assets.registry_path().is_file():
            raise HTTPException(404, "unknown asset id")
        with assets.connect() as con:
            item = assets.get_asset(con, asset_id)
        if item is None:
            raise HTTPException(404, "unknown asset id")
        return redact(assets.to_public(item))  # type: ignore[no-any-return]

    return app


def is_loopback(host: str) -> bool:
    """True for `localhost` and literal loopback IPs (127.0.0.0/8, ::1); not for hostnames."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    """Run the API with uvicorn. Only loopback addresses are accepted."""
    import uvicorn

    if not is_loopback(host):
        raise ValueError(f"refusing to bind {host!r}: the API is local-only (use 127.0.0.1)")
    uvicorn.run(create_app(), host=host, port=port, log_level="info", access_log=True)


def openapi_json() -> str:
    """Deterministic OpenAPI document (committed as schemas/openapi.json, drift-tested)."""
    spec = create_app(Settings()).openapi()
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

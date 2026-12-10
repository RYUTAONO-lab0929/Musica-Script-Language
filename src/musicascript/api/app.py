"""Local HTTP API for the MusicaScript UI. Thin layer over lang / ir / runtime / analysis /
agent / assets: no musical logic lives here.

Security model (see docs/SECURITY.md): loopback only, Host header allow-list (DNS rebinding),
CORS for local dev origins only, request size limit, bounded killable jobs, file access only
inside a job's own directory, no credentials in requests, no absolute paths in responses.
"""

from __future__ import annotations

import dataclasses
import importlib.metadata
import importlib.util
import ipaddress
import json
import math
import platform
import re
import shutil
import stat
import sys
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import soundfile as sf
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from musicascript import assets, confine
from musicascript.agent import providers as prov
from musicascript.agent.loop import MAX_ITERS_HARD
from musicascript.analysis import AnalysisCancelled, analyze, spectrogram_file
from musicascript.assets.registry import PUBLIC_SCHEMA
from musicascript.assets.scanner import safe_lstat
from musicascript.ir import SCHEMA_VERSION, MigrationError, load_ir, music_ir_schema
from musicascript.ir.models import safe_errors, validation_text
from musicascript.lang import compiler
from musicascript.lang.compiler import check_source, compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.formatter import format_source
from musicascript.lang.parser import MAX_SOURCE_BYTES
from musicascript.runtime.standalone import renderer

from .analyze_gate import AnalyzeBusy, AnalyzeGate, AnalyzeSuperseded
from .jobs import (
    FINAL,
    JOB_KINDS,
    JOB_STATUSES,
    SERVABLE_FILE_RE,
    Job,
    JobLimitError,
    JobManager,
    JobStorageError,
    _tree_bytes,
    is_job_dir,
    mix_analysis,
)
from .library import EVIDENCE_ID_RE, PROFILE_ID_MAX, PROFILE_ID_RE, PROFILE_KINDS, Library
from .models import AnalyzeBody, ComposeBody, RenderBody, SourceBody
from .security import BodyLimitMiddleware, LocalRequestGuard, Redactor
from .settings import AI_PROVIDERS, Settings, parse_origin

API_VERSION = "0.3.0"
# Distributions reported by GET /diagnostics/system (names only; never paths).
_CORE_DISTS = ("lark", "pydantic", "numpy", "scipy", "soundfile", "fastapi", "uvicorn", "pyyaml")
_OPTIONAL_DISTS = (
    ("pedalboard", "plugins", "VST3/AU plugin host (GPL-3.0, opt-in)"),
    ("pyobjc-framework-AVFoundation", "au", "AU plugin host via AVAudioEngine (macOS)"),
    ("music21", "corpus", "derives corpus statistics in scripts/knowledge (never imported by src)"),
)
_MEDIA = {".wav": "audio/wav", ".msc": "text/plain; charset=utf-8", ".json": "application/json"}


def _check_source_size(source: str) -> None:
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise HTTPException(413, f"source exceeds {MAX_SOURCE_BYTES} bytes")


def _version(dist: str) -> str | None:
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    redact = Redactor(cfg)
    jobs = JobManager(cfg, redact)
    library = Library(cfg.evidence_dir, redact)
    analyze_gate = AnalyzeGate()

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
        allow_origins=list(cfg.allowed_origins),
        allow_methods=["GET", "POST"],
        allow_headers=["content-type"],
        allow_credentials=False,
    )
    app.add_middleware(LocalRequestGuard, origins=cfg.allowed_origins)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(cfg.allowed_hosts))
    app.add_middleware(BodyLimitMiddleware, max_bytes=cfg.max_request_bytes)

    # ------------------------------------------------------------ 422 without echo (#207)
    # FastAPI's default 422 body repeats each error's `input` (the caller's whole value, which
    # may hold local paths), `ctx` and a documentation `url`. Every validation error is
    # reduced to `loc` + `msg` instead: caller-chosen keys become `<key>`, a bad tag is not
    # repeated, and both parts go through the Redactor like every other error.
    def validation_response(errors: list[Any]) -> JSONResponse:
        detail = [
            {
                "loc": [redact.text(x) if isinstance(x, str) else x for x in loc],
                "msg": redact.text(msg),
            }
            for loc, msg in safe_errors(errors)
        ]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.exception_handler(RequestValidationError)
    async def request_validation_error(_: Request, e: RequestValidationError) -> JSONResponse:
        return validation_response(list(e.errors()))

    @app.exception_handler(ValidationError)
    async def pydantic_validation_error(_: Request, e: ValidationError) -> JSONResponse:
        # a model validated inside an endpoint and not handled there (none today)
        return validation_response(list(e.errors(include_url=False)))

    base_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        # document the reduced 422 item: `loc` and `msg` only (no `type`, `input`, `ctx`)
        if app.openapi_schema is None:
            spec = base_openapi()
            item = spec.get("components", {}).get("schemas", {}).get("ValidationError")
            if item is not None:
                # keep only loc and msg: newer FastAPI also documents `input` and `ctx`
                props = item["properties"]
                item["properties"] = {k: props[k] for k in ("loc", "msg")}
                item["required"] = ["loc", "msg"]
        return app.openapi_schema  # type: ignore[return-value]

    app.openapi = openapi  # type: ignore[method-assign]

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
            "expired_at": job.expired_at,
            "timeout_s": job.timeout_s,
            "progress": job.progress(),
            "source_hash": job.source_hash,
            "provider": job.provider,
            "iterations": job.iterations,
            "analysis_summary": job.analysis_summary,
            # job output may quote local paths (e.g. an asset error): redact those parts only
            "result": redact(job.result),
            "error": redact(job.error),
            "files": job_files(job) if job.status in FINAL else None,
            "url": f"/jobs/{job.id}",
        }
        return view

    def history_item(row: dict[str, Any]) -> dict[str, Any]:
        """Compact history entry: no result body, file names relative to the job."""
        keys = (
            "id",
            "kind",
            "status",
            "created_at",
            "started_at",
            "finished_at",
            "expired_at",
            "source_hash",
            "provider",
            "max_iters",
            "iterations",
            "analysis_summary",
            "files",
            "bytes",
        )
        item = {k: row[k] for k in keys}
        err = row["error"]
        item["error"] = redact(
            {"type": err.get("type"), "message": err.get("message")}
            if isinstance(err, dict)
            else None
        )
        item["url"] = f"/jobs/{row['id']}"
        return item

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
        except JobStorageError as e:
            raise HTTPException(507, str(e)) from e
        return JSONResponse(job_view(job), status_code=202)

    def resolve_job_file(job: Job, rel: str) -> Path:
        parts = rel.split("/")
        if not SERVABLE_FILE_RE.match(rel) or any(p in ("", ".", "..") for p in parts):
            raise HTTPException(404, "no such file")
        # a job dir read back from the history must still be a real, direct child of the root
        if not is_job_dir(cfg.jobs_dir, job.dir):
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
                "available": confine.which_absolute("claude") is not None,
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
        for p in providers:
            p["enabled"] = p["name"] == "rule-based" or p["name"] in cfg.enabled_providers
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
                "max_retained_jobs": cfg.max_retained_jobs,
                "max_jobs_bytes": cfg.max_jobs_bytes,
                "job_ttl_s": cfg.job_ttl_s,
                "max_sync_analyze_samples": cfg.max_sync_analyze_samples,
                "compose_timeout_s": cfg.compose_timeout_s,
                "renderer_wall_clock_s": renderer.MAX_RENDER_SECONDS_WALL,
                "output_ceiling_dbfs": renderer.CEILING_DBFS,
                "sample_rates": [22050, 44100, 48000, 96000],
            },
        }

    @app.get("/diagnostics/system")
    def system_diagnostics() -> dict[str, Any]:
        """What this machine actually provides: installed dependencies, plugin hosts, external
        tools, the local asset registry, knowledge profiles and job storage. Detected now,
        never assumed; names, counts and byte sizes only (no paths, no env values)."""
        from musicascript.export.pdf import find_engraver

        engraver = find_engraver()
        plugin_hosts = [
            {
                "name": "pedalboard",
                "formats": ["vst3", "au"],
                "available": importlib.util.find_spec("pedalboard") is not None,
            },
            {
                "name": "avfoundation",
                "formats": ["au"],
                "available": sys.platform == "darwin"
                and importlib.util.find_spec("AVFoundation") is not None,
            },
        ]
        registry: dict[str, Any] = {"present": assets.registry_path().is_file(), "total": 0}
        by_kind: Counter[str] = Counter()
        if registry["present"]:
            with assets.connect() as con:
                by_kind.update(a["kind"] for a in assets.list_assets(con))
        registry["total"] = sum(by_kind.values())
        registry["by_kind"] = {k: by_kind.get(k, 0) for k in assets.KINDS}
        cat = library.catalog()
        errors = sum(1 for i in cat.issues if i.level == "error")
        storage: dict[str, Any] = {
            "jobs_bytes": None,
            "max_jobs_bytes": cfg.max_jobs_bytes,
            "max_retained_jobs": cfg.max_retained_jobs,
            "disk_free_bytes": None,
            "disk_total_bytes": None,
            "min_free_bytes": cfg.min_free_bytes,
            "low_disk": None,
        }
        try:
            usage = shutil.disk_usage(cfg.jobs_dir)
            storage["jobs_bytes"] = _tree_bytes(cfg.jobs_dir)
            storage["disk_free_bytes"] = usage.free
            storage["disk_total_bytes"] = usage.total
            storage["low_disk"] = usage.free < cfg.min_free_bytes
        except OSError:
            pass
        return {
            "platform": {
                "system": platform.system(),
                "machine": platform.machine(),
                "python": platform.python_version(),
                "python_implementation": platform.python_implementation(),
            },
            "dependencies": {
                "core": [{"name": d, "version": _version(d)} for d in _CORE_DISTS],
                "optional": [
                    {"name": d, "extra": extra, "purpose": purpose, "version": _version(d)}
                    for d, extra, purpose in _OPTIONAL_DISTS
                ],
            },
            "plugin_hosts": plugin_hosts,
            "tools": [
                {
                    "name": "claude",
                    "purpose": "claude-code provider",
                    "available": confine.which_absolute("claude") is not None,
                    "found": "claude" if confine.which_absolute("claude") else None,
                },
                {
                    "name": "engraver",
                    "purpose": "PDF score export (MuseScore, or LilyPond with musicxml2ly)",
                    "available": engraver is not None,
                    "found": engraver[0] if engraver else None,
                },
            ],
            "assets": registry,
            "knowledge": {
                "profiles": len(cat.profiles),
                "sources": len(cat.sources),
                "errors": errors,
                "warnings": len(cat.issues) - errors,
                "evidence_reports": len(library.reports()),
            },
            "storage": storage,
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
        payload: dict[str, Any] = {
            "sample_rate": body.sample_rate,
            "source": None,
            "plugin_fallback": body.plugin_fallback,
        }
        if body.source is not None:
            _check_source_size(body.source)
            payload["source"] = body.source
        else:
            ir_json = json.dumps(body.ir)
            try:
                load_ir(ir_json)
            except (ValidationError, MigrationError, ValueError) as e:
                # #198: `field: reason` items only (never pydantic's `input_value`), with
                # local paths redacted like every other error
                detail = redact.text(validation_text(e))
                raise HTTPException(422, f"invalid Music IR: {detail[:1000]}") from e
            payload["ir_json"] = ir_json
        return submit("render", payload)

    @app.post("/compose", status_code=202)
    def compose_(body: ComposeBody) -> JSONResponse:
        if len(body.prompt) > cfg.max_prompt_chars:
            raise HTTPException(413, f"prompt exceeds {cfg.max_prompt_chars} characters")
        if body.provider in AI_PROVIDERS and body.provider not in cfg.enabled_providers:
            raise HTTPException(
                403,
                f"provider {body.provider!r} is not enabled on this server; start it with "
                f"`musica serve --allow-provider {body.provider}`",
            )
        if body.dossier is not None:
            from musicascript.references.store import DossierError, ReferenceStore

            try:
                # lstat: a symlinked dossier file is never followed (#230), so it is "no dossier"
                st = ReferenceStore().dossier_path(body.dossier).lstat()
                found = stat.S_ISREG(st.st_mode)
            except (DossierError, OSError):
                found = False
            if not found:
                raise HTTPException(404, f"no dossier {body.dossier} in the local reference store")
        return submit("compose", body.model_dump())

    @app.get("/jobs")
    def jobs_history(
        status: Annotated[list[str] | None, Query(description="repeatable")] = None,
        kind: Annotated[list[str] | None, Query(description="repeatable")] = None,
        created_after: float | None = Query(default=None, ge=0, description="unix time, incl."),
        created_before: float | None = Query(default=None, ge=0, description="unix time, excl."),
        limit: int = Query(default=min(20, cfg.max_history_page), ge=1, le=cfg.max_history_page),
        offset: int = Query(default=0, ge=0, le=1_000_000),
    ) -> dict[str, Any]:
        """Job history (this and earlier server runs), newest first, paginated."""
        bad = [s for s in status or [] if s not in JOB_STATUSES]
        if bad:
            raise HTTPException(422, f"status must be one of {', '.join(JOB_STATUSES)}")
        if any(k not in JOB_KINDS for k in kind or []):
            raise HTTPException(422, f"kind must be one of {', '.join(JOB_KINDS)}")
        total, rows = jobs.history(
            statuses=status or (),
            kinds=kind or (),
            created_after=created_after,
            created_before=created_before,
            limit=limit,
            offset=offset,
        )
        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "jobs": [history_item(r) for r in rows],
        }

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
    def job_file(job_id: str, rel: str) -> Response:
        job = get_job(job_id)
        path = resolve_job_file(job, rel)
        if path.suffix == ".json":
            # piece.ir.json is user content: only known local prefixes are replaced
            data = json.loads(path.read_text(encoding="utf-8"))
            return JSONResponse(redact(data, generic=False))
        return FileResponse(path, media_type=_MEDIA[path.suffix], filename=path.name)

    @app.post("/analyze")
    def analyze_(body: AnalyzeBody) -> dict[str, Any]:
        job = get_job(body.job_id)
        if job.status != "completed":
            raise HTTPException(409, f"job is {job.status}, not completed")
        mix = "mix.wav" if job.kind == "render" else "piece.wav"
        rel = body.file or mix
        if not rel.endswith(".wav"):
            raise HTTPException(404, "no such file")
        path = resolve_job_file(job, rel)
        try:
            # a request for another job supersedes this one (#161): see analyze_gate
            with analyze_gate.enter(job.id) as ticket:
                note = None
                if rel == mix and job.result is not None:
                    analysis = mix_analysis(job.result)  # computed by the job itself
                else:
                    analysis = None
                if analysis is None:
                    info = sf.info(str(path))
                    if info.frames * info.channels <= cfg.max_sync_analyze_samples:
                        x, sr = sf.read(str(path), always_2d=True)
                        analysis = analyze(x, sr)
                        del x
                        ticket.check()
                    else:
                        note = (
                            f"file has more than {cfg.max_sync_analyze_samples} samples and "
                            "the job stored no analysis for it, so the full analysis is "
                            "skipped (the spectrogram is still computed)"
                        )
                spec = spectrogram_file(
                    str(path),
                    max_frames=body.max_frames,
                    n_bands=body.n_bands,
                    should_stop=ticket.should_stop,
                )
        except AnalyzeBusy:
            raise HTTPException(429, "another analysis is running; retry later") from None
        except (AnalyzeSuperseded, AnalysisCancelled):
            raise HTTPException(
                409, "superseded by a newer analysis request for another job"
            ) from None
        return {
            "job_id": job.id,
            "file": rel,
            "analysis": analysis,
            "analysis_note": note,
            "spectrogram": spec,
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

    # ------------------------------------------------------------ knowledge
    @app.get("/profiles")
    def profiles_list(
        q: str = Query(default="", max_length=200),
        kind: str | None = Query(default=None, max_length=16),
    ) -> dict[str, Any]:
        """Knowledge profiles (built-in and plugin packs) with scope, period and claim counts."""
        if kind is not None and kind not in PROFILE_KINDS:
            raise HTTPException(422, f"kind must be one of {', '.join(PROFILE_KINDS)}")
        return library.list_profiles(q, kind)

    @app.get("/profiles/{profile_id}")
    def profile_get(profile_id: str) -> dict[str, Any]:
        """One profile: claims, every cited source (title, licence, access date) and the
        measured data its claims cite. Sources are only those in the source registries."""
        if len(profile_id) > PROFILE_ID_MAX or not PROFILE_ID_RE.match(profile_id):
            raise HTTPException(404, "unknown profile id")
        out = library.get_profile(profile_id)
        if out is None:
            raise HTTPException(404, "unknown profile id")
        return out

    @app.get("/evidence")
    def evidence_list() -> dict[str, Any]:
        """Evidence reports (docs/evidence) of a source checkout; empty otherwise."""
        return library.report_list()

    @app.get("/evidence/{report_id}")
    def evidence_get(report_id: str) -> dict[str, Any]:
        if not EVIDENCE_ID_RE.match(report_id):
            raise HTTPException(404, "unknown evidence report")
        out = library.report(report_id)
        if out is None:
            raise HTTPException(404, "unknown evidence report")
        return out

    # ------------------------------------------------------------ references (#196)
    @app.get("/dossiers")
    def dossiers_list() -> dict[str, Any]:
        """Reference dossiers in the local store (ids, requests, item counts, licence flags)
        for the compose form. Read-only; never paths."""
        from .dossiers import list_dossiers

        return redact(list_dossiers())  # type: ignore[no-any-return]

    @app.get("/dossiers/{dossier_id}")
    def dossier_get(dossier_id: str) -> dict[str, Any]:
        """One dossier by id: each item's title, citation and licence flags (no excerpts,
        no derived data, no note data)."""
        from .dossiers import get_dossier

        out = get_dossier(dossier_id)
        if out is None:
            raise HTTPException(404, "unknown dossier id")
        return redact(out)  # type: ignore[no-any-return]

    return app


def is_loopback(host: str) -> bool:
    """True for `localhost` and literal IPv4 loopback (127.0.0.0/8). IPv6 (`::1`) is refused:
    Starlette's Host check cannot parse `[::1]:port`, so every request would fail."""
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.version == 4 and ip.is_loopback


def serve(
    host: str = "127.0.0.1",
    port: int = 8765,
    enabled_providers: tuple[str, ...] = (),
    max_jobs_gib: float | None = 4.0,
    job_ttl_days: float | None = 7.0,
    max_render_bytes: int | None = None,
    allow_origins: tuple[str, ...] = (),
) -> None:
    """Run the API with uvicorn. Only loopback addresses are accepted. LLM providers are
    usable only if listed in `enabled_providers` (server-side opt-in, never per request).
    Job output retention: total size and age limits (None or 0 = no limit).
    `max_render_bytes`: audio-buffer budget of one render job (None = the default, #188).
    `allow_origins`: exact loopback browser origins allowed besides the Studio UI (#192 L1);
    each is checked by `parse_origin` (raises `OriginError`, a ValueError)."""
    import uvicorn

    if not is_loopback(host):
        raise ValueError(f"refusing to bind {host!r}: the API is local-only (use 127.0.0.1)")
    for name, v in (("max_jobs_gib", max_jobs_gib), ("job_ttl_days", job_ttl_days)):
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError(f"{name} must be a finite number >= 0 (0 = no limit)")
    unknown = set(enabled_providers) - set(AI_PROVIDERS)
    if unknown:
        raise ValueError(f"unknown provider(s): {', '.join(sorted(unknown))}")
    settings = Settings(
        enabled_providers=tuple(enabled_providers),
        max_jobs_bytes=int(max_jobs_gib * 1024**3) if max_jobs_gib else None,
        job_ttl_s=job_ttl_days * 24 * 3600.0 if job_ttl_days else None,
    )
    if max_render_bytes is not None:
        if max_render_bytes <= 0:
            raise ValueError("max_render_bytes must be > 0")
        settings = dataclasses.replace(settings, max_render_bytes=max_render_bytes)
    if allow_origins:
        extra = tuple(parse_origin(o) for o in allow_origins)
        origins = tuple(dict.fromkeys(settings.allowed_origins + extra))
        settings = dataclasses.replace(settings, allowed_origins=origins)
    app = create_app(settings)
    uvicorn.run(app, host=host, port=port, log_level="info", access_log=True)


def openapi_json() -> str:
    """Deterministic OpenAPI document (committed as schemas/openapi.json, drift-tested)."""
    import tempfile

    # a throwaway home: generating the document must not touch the user's MUSICASCRIPT_HOME
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Settings(jobs_dir=Path(tmp) / "api" / "jobs"))
        try:
            spec = app.openapi()
        finally:
            app.state.jobs.shutdown()
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

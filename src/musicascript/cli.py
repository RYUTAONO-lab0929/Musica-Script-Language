"""`musica` command line interface."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

import soundfile as sf
from pydantic import ValidationError

from musicascript import __version__
from musicascript.analysis import analyze
from musicascript.ir.models import MusicIR, validation_text
from musicascript.ir.schema import schema_json
from musicascript.lang.compiler import check_source, compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.formatter import format_source
from musicascript.runtime.standalone.renderer import (
    DEFAULT_MAX_RENDER_BYTES,
    RenderError,
    check_render_budget,
    export,
    render,
)

SEED_HELP = "seed for choose(...); overrides meta { seed: n } (same seed = same IR)"
# #243: `auto` never picks a paid API; naming `anthropic` / `openai` is the opt-in, like
# `musica serve --allow-provider` on the server.
PROVIDER_HELP = (
    "claude-code | anthropic | openai | rule-based | auto (default). auto uses claude-code "
    "(your Claude plan) if the claude CLI is installed, else rule-based; it never uses a paid "
    "API. anthropic and openai are paid APIs billed to your API key and run only when named here"
)
log = logging.getLogger(__name__)
# #228: `MUSICASCRIPT_DEBUG=1` re-raises a validation error `main` would otherwise reduce to
# one line, so a programming bug that surfaces as a `ValidationError` keeps its traceback.
DEBUG_ENV = "MUSICASCRIPT_DEBUG"
# An output path of `-` means stdout (#207): the command then prints only that JSON document
# there. A file named `-` is never created.
STDOUT = "-"


def _load_ir_file(file: str, command: str) -> MusicIR | None:
    """The Music IR JSON in `file` (older schema versions are migrated), or None after
    printing `<command> error: invalid Music IR: <field>: <reason>; ...` to stderr.

    #222: the report is `validation_text` (location and reason only, as the API's 422 since
    #207): never pydantic's `input_value`, its documentation URL or a repr of the IR, so a
    caller's value (a track id, a bus id, a meta key) is not echoed."""
    from musicascript.ir import MigrationError, load_ir

    try:
        return load_ir(_read(file))
    except (MigrationError, ValueError) as e:  # e.g. an unsafe track id (#187)
        print(f"{command} error: invalid Music IR: {validation_text(e)}", file=sys.stderr)
        return None


def _render_gib(text: str) -> int:
    """argparse type of `--max-render-gib`: a finite number of GiB > 0, as bytes (#188)."""
    import math

    try:
        v = float(text)
    except ValueError:
        v = math.nan
    if not (math.isfinite(v) and v > 0):
        raise argparse.ArgumentTypeError(f"must be a finite number of GiB > 0, got {text!r}")
    return int(v * 1024**3)


_RENDER_GIB_HELP = (
    f"refuse renders whose audio buffers would exceed this many GiB "
    f"(default {DEFAULT_MAX_RENDER_BYTES / 1024**3:g}; checked before rendering)"
)


def _read(path: str) -> str:
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


def _print_diags(diags: list, name: str, as_json: bool) -> None:
    if as_json:
        print(json.dumps([d.to_dict() for d in diags], ensure_ascii=False, indent=2))
    else:
        for d in diags:
            print(d.format(name), file=sys.stderr)


def _dossier_args(c: argparse.ArgumentParser) -> None:
    c.add_argument(
        "--dossier", metavar="ID", help="reference dossier id (dos-...) from `musica ref` (#157)"
    )
    c.add_argument("--ref-root", help="reference library root (default as in `musica ref`)")
    c.add_argument(
        "--corpora",
        help="corpora root for the anti-copy check's note data "
        "(default: $MUSICASCRIPT_CORPORA_ROOT; read-only)",
    )
    c.add_argument(
        "--reference-file",
        action="append",
        default=[],
        metavar="PATH",
        help="a user file of the dossier (matched by sha256) to give the anti-copy check its "
        "notes (repeatable)",
    )


def _load_dossier(a: argparse.Namespace) -> tuple[Any, int]:
    """(DossierContext or None, exit code). 2 for a malformed id, 1 for a missing dossier."""
    if a.dossier is None:
        if a.reference_file:
            print("error: --reference-file needs --dossier", file=sys.stderr)
            return None, 2
        return None, 0
    from musicascript.agent.dossier import DossierUnavailable, load_dossier_context
    from musicascript.references.models import DOSSIER_ID_RE

    if not DOSSIER_ID_RE.fullmatch(a.dossier):
        print("error: --dossier: not a dossier id (dos- and 16 hex digits)", file=sys.stderr)
        return None, 2
    corpora = a.corpora or os.environ.get("MUSICASCRIPT_CORPORA_ROOT")
    try:
        ctx = load_dossier_context(
            a.dossier,
            store_root=Path(a.ref_root) if a.ref_root else None,
            corpora_root=Path(corpora).expanduser() if corpora else None,
            reference_files=[Path(f).expanduser() for f in a.reference_file],
        )
    except DossierUnavailable as e:
        print(f"error: --dossier: {e}", file=sys.stderr)
        return None, 1
    return ctx, 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="musica", description="MusicaScript toolchain")
    ap.add_argument("--version", action="version", version=f"musica {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="parse and type-check a .msc file")
    c.add_argument("file")
    c.add_argument("--json", action="store_true")
    c.add_argument("--seed", type=int, help=SEED_HELP)

    c = sub.add_parser("compile", help="compile .msc to Music IR JSON")
    c.add_argument("file")
    c.add_argument("-o", "--out", help="write the IR here (default or '-': stdout)")
    c.add_argument("--seed", type=int, help=SEED_HELP)

    c = sub.add_parser("render", help="render .msc or .ir.json to WAV (standalone runtime)")
    c.add_argument("file")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--stems", help="directory for per-track stems")
    c.add_argument("--sr", type=int, default=48000)
    c.add_argument(
        "--ir-out", help="also write the Music IR here ('-': stdout, instead of the summary)"
    )
    c.add_argument(
        "--report",
        help="write render+analysis report JSON here ('-': stdout, instead of the summary)",
    )
    c.add_argument("--seed", type=int, help=SEED_HELP + " (.msc only)")
    c.add_argument(
        "--plugin-fallback",
        choices=("error", "standalone"),
        default="error",
        help="when a plugin.* device is unavailable: fail (default) or substitute and report",
    )
    c.add_argument(
        "--max-render-gib",
        type=_render_gib,
        default=DEFAULT_MAX_RENDER_BYTES,
        help=_RENDER_GIB_HELP,
    )

    c = sub.add_parser("validate", help="check .msc or .ir.json against a theory ruleset")
    c.add_argument("file")
    c.add_argument("--ruleset", required=True, help="ruleset name, e.g. generic.ranges")
    c.add_argument("--json", action="store_true", help="print the full JSON report")

    c = sub.add_parser(
        "export", help="export .msc or .ir.json to MIDI / MusicXML / MEI / PDF + report"
    )
    c.add_argument("file")
    c.add_argument(
        "--format",
        default="midi,musicxml,mei,pdf,report",
        help="comma-separated: midi, musicxml, mei, pdf, report (default: all)",
    )
    c.add_argument(
        "-o",
        "--out",
        required=True,
        help="output directory, or '-': write one text format (musicxml, mei or report JSON) "
        "to stdout",
    )

    c = sub.add_parser("analyze", help="analyze a WAV file")
    c.add_argument("wav")
    c.add_argument(
        "--v2", action="store_true", help="evaluation v2: + BS.1770 loudness/LRA and structure"
    )
    c.add_argument("--png", help="also write a log-frequency spectrogram PNG here")

    c = sub.add_parser("fmt", help="format a .msc file")
    c.add_argument("file")
    c.add_argument("-w", "--write", action="store_true")

    c = sub.add_parser("schema", help="print or write the Music IR JSON Schema")
    c.add_argument(
        "-o", "--out", help="write the schema to this file instead of stdout ('-': stdout)"
    )

    c = sub.add_parser("compose", help="natural language -> MusicaScript -> WAV (AI agent)")
    c.add_argument("prompt")
    c.add_argument("-o", "--out", required=True, help="output directory")
    c.add_argument("--provider", default="auto", help=PROVIDER_HELP)
    c.add_argument("--max-iters", type=int, default=3)
    _dossier_args(c)

    c = sub.add_parser(
        "repair", help="AI agent fixes a MusicaScript draft that does not compile -> WAV"
    )
    c.add_argument("file", help="draft .msc that fails to compile (the seed)")
    c.add_argument("-o", "--out", required=True, help="output directory")
    c.add_argument("--provider", default="auto", help=PROVIDER_HELP)
    c.add_argument("--max-iters", type=int, default=3, help="provider calls (hard max 6)")
    c.add_argument("--prompt", help="intent of the draft (default: keep its musical intent)")

    c = sub.add_parser(
        "compose-team", help="multi-role AI agent (historian ... critic) -> MusicaScript -> WAV"
    )
    c.add_argument("prompt")
    c.add_argument("-o", "--out", required=True, help="output directory")
    c.add_argument(
        "--provider",
        default="scripted-fake",
        help="claude-code | anthropic | openai | scripted-fake (non-AI dry run, default). "
        "anthropic and openai are paid APIs billed to your API key",
    )
    c.add_argument("--profile", action="append", default=[], help="knowledge profile id")
    c.add_argument("--max-iters", type=int, default=4, help="program versions (hard max 8)")
    c.add_argument("--max-calls", type=int, default=12, help="LLM calls (hard max 30)")
    c.add_argument("--max-wall-s", type=float, default=900.0, help="wall time (hard max 3600)")
    c.add_argument("--max-est-tokens", type=int, default=400_000)
    c.add_argument("--review-rounds", type=int, default=1, help="critic -> arranger rounds")
    c.add_argument(
        "--min-improvement",
        type=float,
        default=0.05,
        help="objective-check deficit improvement that counts as progress",
    )
    c.add_argument("--patience", type=int, default=2, help="non-improving versions before stopping")
    c.add_argument("--no-assets", action="store_true", help="do not search the asset registry")
    c.add_argument("--sample-rate", type=int, default=48000)
    _dossier_args(c)

    c = sub.add_parser("assets", help="local asset registry (read-only scan of allow-listed roots)")
    asub = c.add_subparsers(dest="assets_cmd", required=True)
    s = asub.add_parser("scan", help="scan the roots listed in ~/.musicascript/config.toml")
    s.add_argument("--root", help="only scan the root with this label")
    s = asub.add_parser("list", help="list registered assets")
    s.add_argument("--kind", help="vst3 | au | adg | adv | amxd | nki | audio")
    s.add_argument("--public", action="store_true", help="publishable metadata (no paths)")
    s.add_argument("--json", action="store_true")
    s = asub.add_parser("show", help="show one asset (local view, includes its path)")
    s.add_argument("id")
    s = asub.add_parser("analyze", help="measure descriptors of registered audio samples")
    s.add_argument("--id", action="append", dest="ids", help="only this asset id (repeatable)")
    s.add_argument("--force", action="store_true", help="re-analyse unchanged files")
    s.add_argument("--limit", type=int, help="analyse at most N files in this run")
    s = asub.add_parser("search", help="find analysed samples by descriptive words")
    s.add_argument("query", help="e.g. 'dark sustained granular texture'")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--json", action="store_true", help="full per-descriptor evidence")
    asub.add_parser("vocabulary", help="list the words `assets search` understands")

    c = sub.add_parser("plugins", help="VST3/AU plugin runtime (local only)")
    psub = c.add_subparsers(dest="plugins_cmd", required=True)
    s = psub.add_parser(
        "params", help="load a registered plugin and record the parameters it reports"
    )
    s.add_argument("id", help="registry id of a vst3/au asset")
    s.add_argument("--component", help="AU component / VST3 sub-plugin name")
    s.add_argument("--role", choices=("instrument", "effect"), default="effect")
    s = psub.add_parser(
        "discover",
        help="list installed AU/VST3 plugins (standard macOS folders + configured roots): "
        "name, format, vendor and registry id only",
    )
    s.add_argument("--json", action="store_true")

    c = sub.add_parser("serve", help="run the local HTTP API for the UI (loopback only)")
    c.add_argument("--host", default="127.0.0.1", help="loopback address (default 127.0.0.1)")
    c.add_argument("--port", type=int, default=8765)
    c.add_argument(
        "--allow-provider",
        action="append",
        default=[],
        choices=["claude-code", "anthropic", "openai"],
        help="enable an LLM provider for /compose (repeatable; default: rule-based only)",
    )
    c.add_argument(
        "--allow-origin",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="also allow this exact loopback browser origin, e.g. http://127.0.0.1:3123 "
        "(repeatable; default: the Studio UI on port 3000 only)",
    )
    c.add_argument(
        "--max-jobs-gib",
        type=float,
        default=4.0,
        help="delete the oldest finished job outputs beyond this total size (0 = no limit)",
    )
    c.add_argument(
        "--job-ttl-days",
        type=float,
        default=7.0,
        help="delete finished job outputs older than this (0 = no limit)",
    )
    c.add_argument(
        "--max-render-gib",
        type=_render_gib,
        default=DEFAULT_MAX_RENDER_BYTES,
        help=_RENDER_GIB_HELP + " (per render job)",
    )

    c = sub.add_parser("profiles", help="composer/period/culture knowledge profiles")
    psub = c.add_subparsers(dest="profiles_cmd", required=True)
    s = psub.add_parser("list", help="list built-in and plugin profiles")
    s.add_argument("--json", action="store_true")
    s = psub.add_parser("show", help="show one profile with its resolved sources")
    s.add_argument("id")
    s = psub.add_parser("validate", help="validate a pack dir, profile file or sources.yaml")
    s.add_argument("path", nargs="?", help="default: all built-in and plugin profiles")
    s.add_argument("--sources", help="source registry for a single profile file")
    s.add_argument("--json", action="store_true")

    from musicascript.corpus.cli import add_parser as _add_corpus_parser

    _add_corpus_parser(sub)

    from musicascript.references.cli import add_parser as _ref_parser

    _ref_parser(sub)

    from musicascript.cli_ableton import add_parser as _ableton_parser

    _ableton_parser(sub)

    a = ap.parse_args(argv)
    try:
        if a.cmd == "check":
            diags = check_source(_read(a.file), seed=a.seed)
            _print_diags(diags, a.file, a.json)
            return 1 if any(d.severity == "error" for d in diags) else 0
        if a.cmd == "compile":
            ir, diags = compile_source(_read(a.file), seed=a.seed)
            _print_diags(diags, a.file, False)
            js = ir.to_json()
            if a.out and a.out != STDOUT:  # #207: `-o -` is stdout, never a file named `-`
                _write_output(a.out, js)
            else:
                print(js)
            return 0
        if a.cmd == "render":
            if a.out == STDOUT:  # #198: never a file named `-`; streaming to stdout is unsupported
                print(
                    "render error: '-o -' (write to stdout) is not supported; "
                    "give a file path, e.g. -o out.wav",
                    file=sys.stderr,
                )
                return 2
            if a.stems == STDOUT:  # #207: stems are a directory of WAVs, never stdout
                print(
                    "render error: '--stems -' is not supported; give a directory",
                    file=sys.stderr,
                )
                return 2
            if a.ir_out == STDOUT and a.report == STDOUT:
                print(
                    "render error: only one of --ir-out and --report can be '-' (stdout)",
                    file=sys.stderr,
                )
                return 2
            # #207: with `--ir-out -` or `--report -` stdout holds that JSON document only
            stdout_taken = STDOUT in (a.ir_out, a.report)
            if a.file.endswith(".json"):
                loaded = _load_ir_file(a.file, "render")
                if loaded is None:
                    return 2
                ir = loaded
            else:
                ir, diags = compile_source(_read(a.file), seed=a.seed)
                _print_diags(diags, a.file, False)
            if a.ir_out == STDOUT:
                print(ir.to_json(), flush=True)
            elif a.ir_out:
                _write_output(a.ir_out, ir.to_json())
            # #188: the budget also covers `analyze` of the mix below
            check_render_budget(ir, a.sr, bool(a.stems), a.max_render_gib, analysis=True)
            if _uses_plugins(ir):
                from musicascript.runtime.plugin import render as plugin_render

                res = plugin_render(
                    ir,
                    sr=a.sr,
                    load_asset=_asset_loader(),
                    fallback=a.plugin_fallback,
                    stems=bool(a.stems),
                    max_bytes=a.max_render_gib,
                )
                # fallbacks and plugin requirements are printed with the warnings below
            else:
                res = render(
                    ir,
                    sr=a.sr,
                    load_asset=_asset_loader(),
                    stems=bool(a.stems),
                    max_bytes=a.max_render_gib,
                )
            for w in list(res.report.get("warnings") or []):  # type: ignore[call-overload]
                print(f"warning: render: {w}", file=sys.stderr)
            files = export(res, Path(a.out), Path(a.stems) if a.stems else None)
            res.stems.clear()  # written; frees them before the analysis
            rep = {"render": res.report, "analysis": analyze(res.mix, res.sr)}
            if a.report == STDOUT:
                print(json.dumps(rep, indent=2, default=float))
            elif a.report:
                _write_output(a.report, json.dumps(rep, indent=2, default=float))
            if not stdout_taken:
                summary = {"written": [str(f) for f in files], **rep}
                print(json.dumps(summary, indent=2, default=float))
            return 0
        if a.cmd == "validate":
            return _validate(a.file, a.ruleset, a.json)
        if a.cmd == "export":
            return _export(a.file, a.format, a.out)
        if a.cmd == "analyze":
            if a.v2:
                from musicascript.analysis.evaluate import MAX_EVAL_SECONDS, evaluate

                info = sf.info(a.wav)
                if info.frames > MAX_EVAL_SECONDS * info.samplerate:
                    print(
                        f"error: {info.duration:.0f} s is longer than the {MAX_EVAL_SECONDS:.0f} s "
                        "limit of analyze --v2",
                        file=sys.stderr,
                    )
                    return 1
            x, sr = sf.read(a.wav, always_2d=True)
            if a.v2:
                rep = evaluate(x, sr)
            else:
                rep = analyze(x, sr)
            if a.png:
                from musicascript.analysis import spectrogram_file
                from musicascript.analysis.image import spectrogram_png

                _write_output(a.png, spectrogram_png(spectrogram_file(a.wav)))
            print(json.dumps(rep, indent=2, default=float))
            return 0
        if a.cmd == "fmt":
            out = format_source(_read(a.file))
            if a.write:
                Path(a.file).write_text(out, encoding="utf-8")
            else:
                print(out, end="")
            return 0
        if a.cmd == "schema":
            js = schema_json()
            if a.out and a.out != STDOUT:  # #217: `-o -` is stdout, never a file named `-`
                _write_output(a.out, js)
            else:
                print(js, end="")
            return 0
        if a.cmd == "compose":
            from musicascript.agent.loop import compose

            dossier, code = _load_dossier(a)
            if code:
                return code
            result = compose(
                a.prompt, Path(a.out), provider=a.provider, max_iters=a.max_iters, dossier=dossier
            )
            print(json.dumps(result, indent=2, ensure_ascii=False, default=float))
            return 0 if result.get("ok") else 1
        if a.cmd == "repair":
            from musicascript.agent.loop import REPAIR_PROMPT, RepairRefused, repair

            try:
                result = repair(
                    _read(a.file),
                    Path(a.out),
                    provider=a.provider,
                    max_iters=a.max_iters,
                    prompt=a.prompt or REPAIR_PROMPT,
                )
            except RepairRefused as e:
                print(f"musica repair: {e}", file=sys.stderr)
                return 2
            print(json.dumps(result, indent=2, ensure_ascii=False, default=float))
            return 0 if result.get("ok") else 1
        if a.cmd == "compose-team":
            from musicascript.agent.team import Budget, compose_team

            dossier, code = _load_dossier(a)
            if code:
                return code

            budget = Budget(
                max_iterations=a.max_iters,
                max_llm_calls=a.max_calls,
                max_wall_s=a.max_wall_s,
                max_est_tokens=a.max_est_tokens,
                review_rounds=a.review_rounds,
                min_improvement=a.min_improvement,
                patience=a.patience,
            )
            result = compose_team(
                a.prompt,
                Path(a.out),
                provider=a.provider,
                budget=budget,
                profiles=a.profile,
                asset_search=not a.no_assets,
                sr=a.sample_rate,
                dossier=dossier,
            )
            summary = {k: result[k] for k in ("ok", "provider", "ai_generated", "stop_reason")}
            for k in ("dossier", "warnings"):
                if k in result:
                    summary[k] = result[k]
            summary["usage"] = result["usage"]
            summary["report"] = str(Path(a.out) / "report.json")
            print(json.dumps(summary, indent=2, ensure_ascii=False, default=float))
            return 0 if result.get("ok") else 1
        if a.cmd == "assets":
            return _assets(a)
        if a.cmd == "plugins":
            return _plugins(a)
        if a.cmd == "profiles":
            from musicascript.knowledge.cli import run as _profiles

            return _profiles(a)
        if a.cmd == "corpus":
            from musicascript.corpus.cli import run as _corpus

            return _corpus(a)

        if a.cmd == "ref":
            from musicascript.references.cli import run as _ref

            return _ref(a)
        if a.cmd == "ableton":
            from musicascript.cli_ableton import run as _ableton

            return _ableton(a)
        if a.cmd == "serve":
            from musicascript.api import is_loopback, serve

            if not is_loopback(a.host):
                print(
                    f"refusing to bind {a.host}: use 127.0.0.1 or localhost "
                    "(local-only API; IPv6 ::1 is not supported)",
                    file=sys.stderr,
                )
                return 2
            import math

            from musicascript.api.jobs import JobHomeLockedError
            from musicascript.api.settings import OriginError

            if not all(math.isfinite(v) and v >= 0 for v in (a.max_jobs_gib, a.job_ttl_days)):
                print(
                    "--max-jobs-gib / --job-ttl-days must be finite numbers >= 0 (0 = no limit)",
                    file=sys.stderr,
                )
                return 2
            try:
                serve(
                    a.host,
                    a.port,
                    tuple(a.allow_provider),
                    a.max_jobs_gib,
                    a.job_ttl_days,
                    max_render_bytes=a.max_render_gib,
                    allow_origins=tuple(a.allow_origin),
                )
            except OriginError as e:
                print(f"--allow-origin: {e}", file=sys.stderr)
                return 2
            except JobHomeLockedError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
            return 0
    except MusicaError as e:
        _print_diags(e.diagnostics, getattr(a, "file", "<source>"), getattr(a, "json", False))
        return 1
    except RenderError as e:
        print(f"render error: {e}", file=sys.stderr)
        return 2
    except OutputError as e:  # #245: one line, never a traceback
        print(f"{a.cmd} error: {e}", file=sys.stderr)
        return 2
    except ValidationError as e:
        # #222: a validation failure no path above reports gets the same location-and-reason
        # text, never pydantic's report (`input_value`, documentation URL, model repr).
        # #228: the full traceback (which does hold the input) is only for an explicit debug
        # run: a DEBUG-level log handler, or `MUSICASCRIPT_DEBUG=1` to re-raise.
        log.debug("%s: validation error not handled by the command", a.cmd, exc_info=True)
        if os.environ.get(DEBUG_ENV) == "1":
            raise
        print(f"{a.cmd} error: invalid data: {validation_text(e)}", file=sys.stderr)
        return 2
    return 0


class OutputError(Exception):
    """An output file of a CLI flag could not be written (#245)."""


def _write_output(path: str, data: str | bytes) -> None:
    """Write one CLI output file (`compile -o`, `schema -o`, `render --ir-out/--report`,
    `analyze --png`) the way `render -o` writes its WAV (#245): the missing parent folders
    named in `path` are created, and the file is replaced atomically without following a
    symlink at `path`. Text is UTF-8."""
    from musicascript.export.result import ExportError, safe_write_file

    raw = data.encode("utf-8") if isinstance(data, str) else data
    try:
        safe_write_file(Path(path), raw)
    except ExportError as e:
        raise OutputError(str(e)) from e


# #217: export formats that are one text document and can go to stdout with `-o -`. The
# report is written as its JSON half. MIDI and PDF are binary: they always need a directory.
_TEXT_EXPORTS = {"musicxml": ".musicxml", "mei": ".mei", "report": ".export-report.json"}


def _export(file: str, formats: str, out: str) -> int:
    """Exit 0 = every requested format written or deliberately skipped, 2 = a format failed
    or the request was invalid.

    With `-o -` (#217) exactly one text format is exported and its document is the only
    thing printed to stdout; the per-format status goes to stderr. A binary format, more
    than one format, or a format that produced no document (skipped or failed) is exit 2,
    and no file named `-` is ever created."""
    from musicascript.export import ExportError, export_ir, parse_formats

    try:
        fmts = parse_formats(formats)
    except ExportError as e:
        print(f"export error: {e}", file=sys.stderr)
        return 2
    to_stdout = out == STDOUT
    if to_stdout:  # checked before the input is read or anything is built
        binary = [f for f in fmts if f not in _TEXT_EXPORTS]
        if binary or len(fmts) != 1:
            why = (
                f"{', '.join(binary)} {'is' if len(binary) == 1 else 'are'} binary"
                if binary
                else "stdout holds one document"
            )
            print(
                f"export error: '-o -' (write to stdout) needs exactly one text format "
                f"({why}); give --format one of {', '.join(_TEXT_EXPORTS)}, "
                "or an output directory",
                file=sys.stderr,
            )
            return 2
    if file.endswith(".json"):
        loaded = _load_ir_file(file, "export")
        if loaded is None:
            return 2
        ir = loaded
        kind = "ir"
    else:
        ir, diags = compile_source(_read(file))
        _print_diags(diags, file, False)
        kind = "msc"
    name = None if file == "-" else Path(file).name
    if to_stdout:
        return _export_to_stdout(ir, fmts[0], name, kind)
    try:
        outcome = export_ir(ir, Path(out), fmts, source_name=name, source_kind=kind)
    except ExportError as e:
        print(f"export error: {e}", file=sys.stderr)
        return 2
    _print_export_status(outcome.results)
    print(json.dumps([r.to_dict() for r in outcome.results], indent=2, ensure_ascii=False))
    return 0 if outcome.ok else 2


def _print_export_status(results: list[Any]) -> None:
    for r in results:
        line = f"{r.format}: {r.status}"
        if r.files:
            line += " -> " + ", ".join(r.files)
        if r.reason:
            line += f" ({r.reason})"
        print(line, file=sys.stderr)
        for w in r.warnings:
            print(f"  warning: {w}", file=sys.stderr)


def _export_to_stdout(ir: MusicIR, fmt: str, name: str | None, kind: str) -> int:
    """`musica export -o -` (#217): export `fmt` (a text format) into a private temporary
    directory, which is removed again, and print that one document to stdout."""
    import tempfile

    from musicascript.export import ExportError, export_ir

    with tempfile.TemporaryDirectory(prefix="musica-export-") as tmp:
        try:
            outcome = export_ir(ir, Path(tmp), [fmt], source_name=name, source_kind=kind)
        except ExportError as e:
            print(f"export error: {e}", file=sys.stderr)
            return 2
        doc = [f for r in outcome.results for f in r.files if f.endswith(_TEXT_EXPORTS[fmt])]
        ok = outcome.ok and len(doc) == 1
        if ok:
            text = (Path(tmp) / doc[0]).read_text(encoding="utf-8")
            for r in outcome.results:  # the temporary file names mean nothing to the caller
                r.files = ["stdout"]
        _print_export_status(outcome.results)
    if not ok:
        print(f"export error: no {fmt} document was written to stdout", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    sys.stdout.flush()
    return 0


def _validate(file: str, ruleset: str, as_json: bool) -> int:
    """Exit 0 = passed, 1 = unexcepted hard violations, 2 = ruleset unknown / out of scope
    or the Music IR file is invalid."""
    from musicascript.theory import TheoryError, validate

    if file.endswith(".json"):
        # #222: an invalid IR is reported like `render`/`export` (it was a traceback that
        # echoed pydantic's `input_value`)
        loaded = _load_ir_file(file, "validate")
        if loaded is None:
            return 2
        ir = loaded
    else:
        ir, diags = compile_source(_read(file))
        _print_diags(diags, file, False)
    try:
        report = validate(ir, ruleset)
    except TheoryError as e:
        if as_json:
            print(json.dumps({"error": str(e), "ruleset": ruleset}, indent=2))
        print(f"validate error: {e}", file=sys.stderr)
        return 2
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for v in report["violations"]:
            loc = v["location"]
            line = loc["line"] if loc["line"] is not None else "?"
            print(f"{file}:{line}: {v['severity']} [{v['rule']}] {v['reason']}")
        for d in report.get("diagnostics", ()):
            print(f"{file}: {d['severity']} {d['reason']}")
        c = report["counts"]
        verdict = "passed" if report["passed"] else "FAILED"
        print(
            f"{report['ruleset']}: {verdict} (hard {c['hard']}, soft {c['soft']}, "
            f"statistical {c['statistical']}, aesthetic {c['aesthetic']}, "
            f"excepted {c['excepted']}, not analysed {c['not_analysed']})"
        )
    return 0 if report["passed"] else 1


def _assets(a: argparse.Namespace) -> int:
    from musicascript import assets
    from musicascript.assets import analysis as sample_analysis
    from musicascript.assets import search as sample_search

    try:
        roots = assets.load_roots()
    except assets.AssetConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    with assets.connect() as con:
        if a.assets_cmd == "scan":
            if a.root:
                roots = [r for r in roots if r.label == a.root]
            if not roots:
                print(
                    f"no roots to scan: add [[roots]] label/path entries to {assets.config_path()}",
                    file=sys.stderr,
                )
                return 1
            summary = [
                {
                    "root": res.root_label,
                    "files_seen": res.files_seen,
                    "truncated": res.truncated,
                    "errors": res.errors,
                    "counts": {
                        k: n for k in assets.KINDS if (n := sum(x.kind == k for x in res.assets))
                    },
                }
                for res in assets.scan_all(roots, con)
            ]
            print(json.dumps(summary, indent=2))
            return 0
        if a.assets_cmd == "list":
            if a.public:
                print(json.dumps(assets.public_export(con, a.kind), indent=2, ensure_ascii=False))
                return 0
            items = assets.list_assets(con, a.kind)
            if a.json:
                print(json.dumps(items, indent=2, ensure_ascii=False))
            else:
                for it in items:
                    print(f"{it['id']}\t{it['kind']}\t{it['name']}")
            return 0
        if a.assets_cmd == "show":
            item = assets.get_asset(con, a.id)
            if item is None:
                print(f"unknown asset id '{a.id}'", file=sys.stderr)
                return 1
            if item["kind"] == "audio":
                item["analysis"] = sample_analysis.get_analysis(con, a.id)
            print(json.dumps(item, indent=2, ensure_ascii=False))
            return 0
        if a.assets_cmd == "analyze":
            if a.limit is not None and a.limit < 1:
                print("--limit must be >= 1", file=sys.stderr)
                return 2
            if a.ids:
                audio_ids = {x["id"] for x in assets.list_assets(con, "audio")}
                missing = [i for i in a.ids if i not in audio_ids]
                if missing:
                    print(
                        f"unknown audio asset id(s): {', '.join(missing)}"
                        " (run `musica assets scan`)",
                        file=sys.stderr,
                    )
                    return 1
            done = sample_analysis.analyze_registry(
                con, force=a.force, asset_ids=a.ids, limit=a.limit
            )
            print(json.dumps(done.to_dict(), indent=2))
            return 0
        if a.assets_cmd == "search":
            res = sample_search.search(con, a.query, limit=max(1, min(a.limit, 1000)))
            if a.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
                return 0
            if res["unknown_terms"]:
                print(f"not in vocabulary (ignored): {', '.join(res['unknown_terms'])}")
            if not res["terms"]:
                print("no known descriptive words; see `musica assets vocabulary`")
                return 1
            if not res["results"]:
                print("no analysed samples match (run `musica assets analyze` first?)")
                return 0
            for r in res["results"]:
                print(f"{r['score']:.3f}\t{r['id']}\t{r['name']}\n\t{r['explanation']}")
            return 0
        if a.assets_cmd == "vocabulary":
            for t in sample_search.VOCABULARY.values():
                rules = ", ".join(f"{r.descriptor} {r.describe()}" for r in t.rules)
                aliases = f" (also: {', '.join(t.aliases)})" if t.aliases else ""
                print(f"{t.name}{aliases}: {t.meaning} -> {rules}")
            return 0
    return 0


def _uses_plugins(ir: MusicIR) -> bool:
    devices = [*ir.instruments, *(fx for b in ir.buses for fx in b.effects)]
    return any(d.kind.startswith("plugin.") for d in devices)


def _discover(a: argparse.Namespace) -> int:
    from musicascript import assets
    from musicascript.assets.discovery import discover_plugins, standard_plugin_roots

    try:
        configured = assets.load_roots()
    except assets.AssetConfigError as e:
        print(f"asset config error: {e}", file=sys.stderr)
        return 2
    roots = list(configured)
    paths = {r.path for r in roots}
    labels = {r.label for r in roots}
    roots += [r for r in standard_plugin_roots() if r.path not in paths and r.label not in labels]
    found = discover_plugins(roots)
    if a.json:
        print(json.dumps(found, indent=2, ensure_ascii=False))
        return 0
    for p in found:
        vendor = p["vendor"] or "?"
        kind = f" [{p['type']}]" if p.get("type") else ""
        print(f"{p['name']}\t{p['format']}{kind}\t{vendor}\t{p['id']}")
    if not any(r.label.startswith("plugins-") for r in configured):
        print(
            "note: add `system_plugins = true` to config.toml and run `musica assets scan` "
            "to use these as plugin.<id>",
            file=sys.stderr,
        )
    return 0


def _plugins(a: argparse.Namespace) -> int:
    if a.plugins_cmd == "discover":
        return _discover(a)
    from musicascript.runtime.plugin import PluginError, SubprocessExecutor
    from musicascript.runtime.plugin.executor import Job
    from musicascript.runtime.plugin.resolve import record_parameters, resolve_spec

    try:
        spec = resolve_spec(a.id, a.role, a.component)
        job = Job(spec, a.role, a.id, {}, [], 48000, 1, enumerate_only=True)
        res = SubprocessExecutor().run(job, timeout=60.0)
    except PluginError as e:
        print(f"plugin error: {e}", file=sys.stderr)
        return 2
    record_parameters(spec, res.parameters)
    out = {
        "id": a.id,
        "component": spec.component,
        "parameters": [p.to_dict() for p in res.parameters],
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def _asset_loader():  # type: ignore[no-untyped-def]
    try:
        from musicascript.assets import load_asset

        return load_asset
    except ImportError:
        return None


if __name__ == "__main__":
    raise SystemExit(main())

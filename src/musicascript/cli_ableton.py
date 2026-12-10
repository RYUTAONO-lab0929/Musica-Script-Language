"""`musica ableton ...`: check the bridge, build a piece in the test Set, install the script.

The CLI layer may use the language (to compile `.msc`); `musicascript.runtime.ableton` itself
only ever sees Music IR. Verified against Live 12.4.16 by the ADR-0004 smoke test
(docs/evidence/15-ableton-live.md; docs/USER_GUIDE.md, "Ableton Live").
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

SCRIPT_NAME = "MusicaScript"
# macOS default location of the User Library's Remote Scripts folder. Only printed as a
# suggestion: nothing is ever written there unless the user passes it as --dest.
DEFAULT_REMOTE_SCRIPTS = Path("~/Music/Ableton/User Library/Remote Scripts")
_MARKER = "MusicaScript bridge"


def add_parser(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    c = sub.add_parser("ableton", help="Ableton Live bridge (test Set only; render/save manual)")
    asub = c.add_subparsers(dest="ableton_cmd", required=True)
    s = asub.add_parser("check", help="connect to the bridge; print the guard and capabilities")
    s.add_argument("--port", type=int, help="bridge port (default: bridge.json or 9201)")
    s.add_argument("--json", action="store_true")
    s = asub.add_parser("build", help="compile FILE and build it in the MusicaScript test Set")
    s.add_argument("file", help=".msc source or Music IR .json")
    s.add_argument("--port", type=int, help="bridge port (default: bridge.json or 9201)")
    s.add_argument("--seed", type=int, help="seed for choose(...) (.msc only)")
    s = asub.add_parser(
        "install-script", help="copy the MusicaScript Remote Script into a folder you choose"
    )
    s.add_argument(
        "--dest",
        help=f"your Remote Scripts folder, e.g. {DEFAULT_REMOTE_SCRIPTS} (required)",
    )
    s.add_argument("--force", action="store_true", help="replace an earlier MusicaScript copy")


def _print_manual() -> None:
    from musicascript.runtime.ableton import MANUAL_STEPS

    for step in MANUAL_STEPS:  # stderr, so `--json` output on stdout stays one document
        print(f"note: {step}", file=sys.stderr)


def script_source() -> Path | None:
    """The Remote Script folder: packaged in the wheel, or `integrations/` of a checkout."""
    here = Path(__file__).resolve().parent
    for cand in (
        here / "_integrations" / "ableton" / SCRIPT_NAME,
        here.parents[1] / "integrations" / "ableton" / SCRIPT_NAME,
    ):
        if (cand / "__init__.py").is_file():
            return cand
    return None


def _install(dest_arg: str | None, force: bool) -> int:
    default = DEFAULT_REMOTE_SCRIPTS.expanduser()
    if not dest_arg:
        print(
            "install-script error: --dest is required; nothing was copied.\n"
            "Live's default User Library Remote Scripts folder on macOS is:\n"
            f"  {default}\nTo install there, run:\n"
            f'  musica ableton install-script --dest "{default}"',
            file=sys.stderr,
        )
        return 2
    src = script_source()
    if src is None:
        print("install-script error: the Remote Script files were not found", file=sys.stderr)
        return 2
    dest_dir = Path(dest_arg).expanduser()
    if dest_dir.exists() and not dest_dir.is_dir():
        print("install-script error: --dest is not a folder", file=sys.stderr)
        return 2
    target = dest_dir / SCRIPT_NAME
    if target.exists() or target.is_symlink():
        init = target / "__init__.py"
        ours = (
            target.is_dir()
            and not target.is_symlink()
            and init.is_file()
            and _MARKER in init.read_text(encoding="utf-8", errors="replace")
        )
        if not (force and ours):
            why = "use --force to replace it" if ours else "it is not a MusicaScript copy"
            print(f"install-script error: {target} already exists ({why})", file=sys.stderr)
            return 2
        shutil.rmtree(target)
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    print(f"installed the MusicaScript Remote Script to {target}")
    print(
        "next: restart Live, choose MusicaScript under Settings > Link, Tempo & MIDI > "
        "Control Surface, then run `musica ableton check` (docs/USER_GUIDE.md)"
    )
    return 0


def _check(port: int | None, as_json: bool) -> int:
    from musicascript.runtime.ableton import BridgeBackend, BridgeError

    backend = BridgeBackend(port)
    try:
        info = backend.hello()
        caps = backend.capabilities()
    except BridgeError as e:
        print(f"ableton check error: {e}", file=sys.stderr)
        _print_manual()
        return 2
    finally:
        backend.close()
    out = {
        "port": backend.port,
        "live_version": info.live_version,
        "protocol": info.protocol,
        "test_set": {
            "ok": info.test_set_ok,
            "expected_file": backend.marker.file_name,
            "file_name": info.file_name,
            "reason": info.test_set_reason,
        },
        "capabilities": caps.to_dict(),
    }
    if as_json:
        print(json.dumps(out, indent=2))
    else:
        status = "OK" if info.test_set_ok else f"REFUSED ({info.test_set_reason})"
        print(f"bridge: 127.0.0.1:{backend.port}, Live {info.live_version or 'unknown'}")
        print(f"test Set guard: {status}")
        for k, v in caps.to_dict().items():
            print(f"  {k}: {'yes' if v else 'no'}")
    _print_manual()
    return 0 if info.test_set_ok else 1


def _build(file: str, port: int | None, seed: int | None) -> int:
    from musicascript.ir import MigrationError, load_ir
    from musicascript.ir.models import validation_text
    from musicascript.lang.compiler import compile_source
    from musicascript.runtime.ableton import (
        BridgeBackend,
        BridgeError,
        NotTestSetError,
        apply_plan,
        plan_from_ir,
    )

    text = Path(file).read_text(encoding="utf-8")
    if file.endswith(".json"):
        try:
            ir = load_ir(text)
        except (MigrationError, ValueError) as e:
            print(f"ableton build error: invalid Music IR: {validation_text(e)}", file=sys.stderr)
            return 2
    else:
        ir, diags = compile_source(text, seed=seed)
        for d in diags:
            print(d.format(file), file=sys.stderr)
    backend = BridgeBackend(port)
    try:
        backend.connect()  # authenticates and refuses unless the test Set is open
        caps = backend.capabilities()
        plan = plan_from_ir(ir, caps)
        report = apply_plan(plan, backend)
    except NotTestSetError as e:
        print(f"ableton build refused: {e}; nothing was written", file=sys.stderr)
        _print_manual()
        return 1
    except BridgeError as e:
        print(f"ableton build error: {e}", file=sys.stderr)
        _print_manual()
        return 2
    finally:
        backend.close()
    print(json.dumps(report.to_dict(), indent=2))
    if report.aborted:
        print(f"ableton build stopped: {report.aborted}", file=sys.stderr)
    _print_manual()
    return 0 if report.ok else 1


def run(a: argparse.Namespace) -> int:
    if a.ableton_cmd == "install-script":
        return _install(a.dest, a.force)
    if a.ableton_cmd == "check":
        return _check(a.port, a.json)
    return _build(a.file, a.port, a.seed)

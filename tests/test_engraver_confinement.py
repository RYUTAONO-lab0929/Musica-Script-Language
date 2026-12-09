"""#189: the PDF engravers run confined (allow-listed env, temp HOME, sandbox-exec on macOS).

Only fake engraver scripts are used; no real LilyPond or MuseScore is ever started here.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path

import pytest

from musicascript.export import export_ir
from musicascript.export import pdf as pdf_mod
from musicascript.ir import MusicIR, load_ir

FIX = Path(__file__).parent / "fixtures" / "ir"
SECRET = "sk-planted-secret-189"
# what a shell may add to the environment it passes on, besides what we gave it
SHELL_VARS = {"PWD", "OLDPWD", "SHLVL", "_"}
ALLOWED = {
    "PATH",
    "LANG",
    "HOME",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "QT_QPA_PLATFORM",
}
# a fake `mscore -o out.pdf in.musicxml` that writes its own environment into the "PDF"
DUMP_ENV_PDF = "{ printf '%%PDF-1.4\\n'; env; printf 'startxref\\n0\\n%%%%EOF\\n'; } > \"$2\"\n"


def _hello() -> MusicIR:
    return load_ir((FIX / "hello.json").read_text(encoding="utf-8"))


def _script(bindir: Path, name: str, body: str) -> Path:
    bindir.mkdir(exist_ok=True)
    p = bindir / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


def _only_on_path(monkeypatch: pytest.MonkeyPatch, bindir: Path) -> None:
    """The fakes first and only the system directories after them (no real engraver)."""
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + "/usr/bin:/bin")


def test_engraver_sees_only_allow_listed_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setenv("MUSICA_PLANTED_SECRET", SECRET)
    monkeypatch.setenv("LC_ALL", "C")
    bindir = tmp_path / "bin"
    _script(bindir, "mscore", DUMP_ENV_PDF)
    _only_on_path(monkeypatch, bindir)
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"], source_name="hello.json").results
    assert r.status == "written", r.reason
    text = (tmp_path / "out" / "hello.pdf").read_text(errors="replace")
    assert SECRET not in text
    names = set(re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)=", text, re.MULTILINE))
    assert "ANTHROPIC_API_KEY" not in names and "MUSICA_PLANTED_SECRET" not in names
    assert "LC_ALL=C" in text  # LC_* is passed through
    unexpected = {n for n in names if not n.startswith("LC_")} - ALLOWED - SHELL_VARS
    assert not unexpected
    assert "confinement" in r.details


def test_engraver_home_and_tmpdir_are_in_the_work_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bindir = tmp_path / "bin"
    _script(
        bindir,
        "mscore",
        'w="$(dirname "$2")"\n'
        '[ "$HOME" = "$w/home" ] || { echo "HOME=$HOME" >&2; exit 7; }\n'
        '[ "$TMPDIR" = "$w/tmp/" ] || { echo "TMPDIR=$TMPDIR" >&2; exit 8; }\n'
        '[ -d "$HOME" ] && [ -d "$TMPDIR" ] || exit 9\n'
        '[ "$HOME" != "' + str(Path.home()) + '" ] || exit 10\n'
        "printf '%%PDF-1.4\\nstartxref\\n0\\n%%%%EOF\\n' > \"$2\"\n",
    )
    _only_on_path(monkeypatch, bindir)
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"]).results
    assert r.status == "written", r.reason


@pytest.mark.skipif(sys.platform != "darwin", reason="write sandbox (sandbox-exec) is macOS only")
def test_engraver_cannot_write_outside_the_work_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert pdf_mod.CONFINE
    outside = tmp_path / "outside.txt"
    bindir = tmp_path / "bin"
    _script(
        bindir,
        "mscore",
        f"echo pwned > '{outside}' 2>/dev/null && exit 5\n"
        'echo inside > "$(dirname "$2")/scratch.txt" || exit 6\n'
        "printf '%%PDF-1.4\\nstartxref\\n0\\n%%%%EOF\\n' > \"$2\"\n",
    )
    _only_on_path(monkeypatch, bindir)
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"]).results
    assert not outside.exists()
    assert r.status == "written", r.reason  # writes inside the work dir still work
    assert "sandbox-exec" in r.details["confinement"]


BROKEN_SANDBOXES = {
    "missing": None,
    "unconfined": 'shift 2\nexec "$@"\n',  # runs the command but enforces nothing
    "fails": "exit 71\n",
}


@pytest.mark.parametrize("kind", sorted(BROKEN_SANDBOXES))
def test_pdf_fails_closed_without_confinement_and_other_formats_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    body = BROKEN_SANDBOXES[kind]
    bindir = tmp_path / "bin"
    tool = (
        str(tmp_path / "no-such-sandbox-exec")
        if body is None
        else str(_script(tmp_path / "sb", "sandbox-exec", body))
    )
    marker = tmp_path / "engraver-ran"
    _script(bindir, "mscore", f"touch '{marker}'\n" + DUMP_ENV_PDF)
    _only_on_path(monkeypatch, bindir)
    monkeypatch.setattr(pdf_mod, "CONFINE", True)
    monkeypatch.setattr(pdf_mod, "SANDBOX_EXEC", tool)
    out = export_ir(
        _hello(), tmp_path / "out", ["midi", "musicxml", "mei", "pdf"], source_name="h.json"
    )
    by = {r.format: r for r in out.results}
    assert by["pdf"].status == "failed" and by["pdf"].files == []
    assert (by["pdf"].reason or "").startswith("engraver confinement unavailable")
    assert not marker.exists()  # the engraver never started
    assert not list((tmp_path / "out").glob("*.pdf"))
    for fmt, ext in (("midi", ".mid"), ("musicxml", ".musicxml")):
        assert by[fmt].status == "written", (fmt, by[fmt].reason)
        assert (tmp_path / "out" / ("h" + ext)).is_file()
    # hello has off-grid notes, which the MEI writer skips with a reason; it never fails
    assert by["mei"].status != "failed", by["mei"].reason
    assert not out.ok


def _fake_lilypond(bindir: Path, has_safe: bool) -> None:
    _script(bindir, "musicxml2ly", '[ "$1" = "--output" ] || exit 3\necho "{ c4 }" > "$2"\n')
    help_line = "  safe                      #f                 Run in safer mode.\\n"
    _script(
        bindir,
        "lilypond",
        'if [ "$1" = "-dhelp" ]; then\n'
        f"  printf '  backend  ps  Select backend.\\n{help_line if has_safe else ''}'\n"
        "  exit 0\nfi\n"
        'case "$1" in -dsafe) s=safe;; *) s=unsafe;; esac\n'
        'while [ "$1" != "-o" ]; do shift; done\n'
        'printf \'%%PDF-1.4 mode=%s\\nstartxref\\n0\\n%%%%EOF\\n\' "$s" > "$2.pdf"\n',
    )


@pytest.mark.parametrize("has_safe", [True, False])
def test_lilypond_gets_dsafe_only_when_supported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_safe: bool
) -> None:
    bindir = tmp_path / "bin"
    _fake_lilypond(bindir, has_safe)
    _only_on_path(monkeypatch, bindir)
    (r,) = export_ir(_hello(), tmp_path / "out", ["pdf"], source_name="h.json").results
    assert r.status == "written", r.reason
    assert r.details["engraver"] == "lilypond"
    assert r.details["lilypond_safe_mode"] is has_safe
    pdf = (tmp_path / "out" / "h.pdf").read_bytes()
    assert (b"mode=safe" in pdf) is has_safe and (b"mode=unsafe" in pdf) is not has_safe


def test_engraver_profile_denies_writes_network_and_prefs() -> None:
    from musicascript import confine

    prof = confine.write_confined_profile("/tmp/x")
    assert "(deny file-write*)" in prof and "(deny network-outbound)" in prof
    assert "com.apple.cfprefsd.daemon" in prof and "com.apple.cfprefsd.agent" in prof
    assert '(subpath "' + os.path.realpath("/tmp/x") + '")' in prof


@pytest.mark.skipif(sys.platform != "darwin", reason="write sandbox (sandbox-exec) is macOS only")
def test_real_sandbox_exec_passes_the_engraver_probe() -> None:
    from musicascript import confine

    assert (
        confine.probe_write_confinement("/usr/bin/sandbox-exec", confine.write_confined_profile)
        is None
    )


def test_plugin_profile_unchanged_by_the_shared_deny_list() -> None:
    """The Mach deny list has one source (`confine.DENIED_MACH_SERVICES`) shared by the
    engraver and plugin profiles. The plugin profile must be exactly this text: #186's
    profile (main c737555) plus, deliberately, #190's additions: the mDNSResponder socket
    rule and the pasteboard, nsurlsessiond, securityd and mDNSResponder Mach services.
    Any other change to it must show up here."""
    from musicascript import confine
    from musicascript.runtime.plugin.executor import sandbox_profile

    expected = (
        '(version 1)\n(allow default)\n(deny file-write*)\n(allow file-write* (subpath "'
        '/nonexistent-189/job \\"q\\"") (literal "/dev/null"))\n'
        "(deny network-outbound (remote ip))\n"
        '(deny network-outbound (literal "/private/var/run/mDNSResponder"))\n'  # 190
        '(deny mach-lookup (global-name "com.apple.cfprefsd.daemon") '
        '(global-name "com.apple.cfprefsd.agent") '
        '(global-name-prefix "com.apple.pasteboard.") '  # 190
        '(global-name "com.apple.nsurlsessiond") '  # 190
        '(global-name "com.apple.SecurityServer") '  # 190
        '(global-name "com.apple.dnssd.service"))\n'  # 190
    )
    assert sandbox_profile('/nonexistent-189/job "q"') == expected
    mach = f"(deny mach-lookup {' '.join(confine.DENIED_MACH_SERVICES)})\n"
    assert mach in expected and mach in confine.write_confined_profile("/x")

"""#245: every CLI output flag into a missing parent folder behaves like `render -o`.

The missing folders named in the path are created and the file is written. When that is
impossible (a parent is a regular file, the target is a symlink) the command prints one line
`<cmd> error: ...` and exits 2 — never a traceback, never a write through the link. `-o -`
still means stdout and creates nothing. A second test keeps LANGUAGE_SPEC §6 in step with the
diagnostic codes in `src/`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from musicascript.cli import main

SRC = 'piece "x" { instrument inst = synth.sine() part lead on inst { at 0s: tone 0.2s } }'
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def piece(tmp_path: Path) -> Path:
    p = tmp_path / "x.msc"
    p.write_text(SRC, encoding="utf-8")
    return p


def _json(path: Path) -> object:
    assert path.is_file(), path
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- folders are created
def test_compile_o_creates_missing_parents(piece: Path, tmp_path: Path) -> None:
    out = tmp_path / "out" / "deep" / "x.json"
    assert main(["compile", str(piece), "-o", str(out)]) == 0
    assert isinstance(_json(out), dict)


def test_schema_o_creates_missing_parents(tmp_path: Path) -> None:
    out = tmp_path / "out" / "s.json"
    assert main(["schema", "-o", str(out)]) == 0
    assert isinstance(_json(out), dict)


def test_render_outputs_create_missing_parents(piece: Path, tmp_path: Path) -> None:
    wav = tmp_path / "a" / "x.wav"
    stems = tmp_path / "b" / "stems"
    ir_out = tmp_path / "c" / "x.ir.json"
    report = tmp_path / "d" / "report.json"
    rc = main(
        [
            "render",
            str(piece),
            "-o",
            str(wav),
            "--stems",
            str(stems),
            "--ir-out",
            str(ir_out),
            "--report",
            str(report),
        ]
    )
    assert rc == 0
    assert wav.is_file()
    assert (stems / "lead.wav").is_file()
    assert isinstance(_json(ir_out), dict)
    rep = _json(report)
    assert isinstance(rep, dict) and set(rep) == {"render", "analysis"}


def test_analyze_png_creates_missing_parents(piece: Path, tmp_path: Path) -> None:
    wav = tmp_path / "x.wav"
    assert main(["render", str(piece), "-o", str(wav)]) == 0
    png = tmp_path / "img" / "deep" / "x.png"
    assert main(["analyze", str(wav), "--png", str(png)]) == 0
    assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_export_o_creates_missing_parents(tmp_path: Path) -> None:
    piece = tmp_path / "notes.msc"
    piece.write_text(
        'piece "n" { instrument b = synth.sine() part p on b { at 0b: seq [C4:1b, E4:1b] } }',
        encoding="utf-8",
    )
    out = tmp_path / "exp" / "deep"
    assert main(["export", str(piece), "--format", "musicxml", "-o", str(out)]) == 0
    assert any(p.suffix == ".musicxml" for p in out.iterdir())


# ---------------------------------------------------------------- one line, exit 2
@pytest.mark.parametrize(
    "argv",
    [
        ["compile", "{piece}", "-o", "{out}"],
        ["schema", "-o", "{out}"],
        ["render", "{piece}", "-o", "{tmp}/x.wav", "--ir-out", "{out}"],
        ["render", "{piece}", "-o", "{out}"],
    ],
    ids=["compile-o", "schema-o", "render-ir-out", "render-o"],
)
def test_parent_that_is_a_file_is_one_line_exit_2(
    argv: list[str], piece: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    out = blocker / "x.json"
    args = [a.format(piece=piece, out=out, tmp=tmp_path) for a in argv]
    assert main(args) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err
    lines = [line for line in err.splitlines() if " error: " in line]
    assert len(lines) == 1, err
    assert lines[0].startswith(f"{argv[0]} error: ")
    assert blocker.read_text(encoding="utf-8") == "not a folder"


def test_report_into_a_file_parent_is_one_line_exit_2(
    piece: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    rc = main(["render", str(piece), "-o", str(tmp_path / "x.wav"), "--report", str(blocker / "r")])
    assert rc == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err and "render error: " in err


@pytest.mark.skipif(not hasattr(Path, "symlink_to"), reason="no symlinks")
def test_output_never_writes_through_a_symlink(
    piece: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    link = tmp_path / "out" / "x.json"
    link.parent.mkdir()
    try:
        link.symlink_to(victim)
    except OSError:  # pragma: no cover - e.g. Windows without the privilege
        pytest.skip("cannot create a symlink here")
    assert main(["compile", str(piece), "-o", str(link)]) == 2
    assert "compile error: " in capsys.readouterr().err
    assert victim.read_text(encoding="utf-8") == "keep"
    assert link.is_symlink()


def test_dash_is_still_stdout_and_creates_nothing(
    piece: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["compile", str(piece), "-o", "-"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), dict)
    assert main(["schema", "-o", "-"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), dict)
    assert not (tmp_path / "-").exists()


# ---------------------------------------------------------------- LANGUAGE_SPEC §6
_CODE = re.compile(r"\bMS(\d{3})\b")
_ROW = re.compile(r"^\|\s*MS(\d{3})(?:\s*[–-]\s*(?:MS)?(\d{3}))?\s*\|", re.MULTILINE)


def _spec_codes() -> set[str]:
    text = (ROOT / "docs" / "LANGUAGE_SPEC.md").read_text(encoding="utf-8")
    section = text.split("## 6. Diagnostics", 1)[1].split("\n## ", 1)[0]
    codes: set[str] = set()
    for lo, hi in _ROW.findall(section):
        codes.update(f"MS{n:03d}" for n in range(int(lo), int(hi or lo) + 1))
    return codes


def test_every_diagnostic_code_in_src_is_in_the_spec_table() -> None:
    used = {
        f"MS{m}"
        for p in (ROOT / "src").rglob("*")
        if p.suffix in {".py", ".md"} and p.is_file()
        for m in _CODE.findall(p.read_text(encoding="utf-8"))
    }
    assert used, "no diagnostic codes found in src/"
    missing = sorted(used - _spec_codes())
    assert not missing, f"codes used in src/ but missing from LANGUAGE_SPEC §6: {missing}"

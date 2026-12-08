import json
from pathlib import Path

import soundfile as sf

from musicascript.agent.loop import compose, extract_code
from musicascript.agent.providers import RuleBasedProvider
from musicascript.cli import main
from musicascript.lang.compiler import compile_source
from musicascript.lang.formatter import format_source
from musicascript.lang.parser import parse

ROOT = Path(__file__).resolve().parents[1]


def _strip(p):  # type: ignore[no-untyped-def]
    d = compile_source(p)[0].model_dump(exclude={"provenance"})
    for t in d["tracks"]:
        for e in t["events"]:
            e.pop("source")
    return d


def test_formatter_idempotent_and_semantics_preserving(hello_src: str) -> None:
    messy = "\n\n".join("   " + line.strip() + "   " for line in hello_src.splitlines())
    f1 = format_source(messy)
    assert format_source(f1) == f1
    assert _strip(f1) == _strip(hello_src)
    parse(f1)


def test_examples_all_compile() -> None:
    for p in sorted((ROOT / "examples").glob("*.msc")):
        compile_source(p.read_text())


def test_cli_check_and_render(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    ex = str(ROOT / "examples" / "hello.msc")
    assert main(["check", ex]) == 0
    out = tmp_path / "h.wav"
    assert (
        main(
            [
                "render",
                ex,
                "-o",
                str(out),
                "--stems",
                str(tmp_path / "st"),
                "--sr",
                "22050",
                "--ir-out",
                str(tmp_path / "h.ir.json"),
            ]
        )
        == 0
    )
    x, sr = sf.read(out)
    assert sr == 22050 and x.shape[1] == 2 and abs(x).max() > 0.01
    assert (tmp_path / "st" / "melody.wav").exists()
    capsys.readouterr()
    bad = tmp_path / "bad.msc"
    bad.write_text('piece "x" { part p on nope { at 0s: tone 1s } }')
    assert main(["check", str(bad), "--json"]) == 1
    diags = json.loads(capsys.readouterr().out)
    assert diags[0]["code"] == "MS202"


def test_extract_code() -> None:
    assert extract_code('bla\n```musicascript\npiece "a" {}\n```\nend').startswith('piece "a"')


class _FlakyThenFixed:
    """Scripted provider (test double): first returns broken code, then fixed code."""

    name = "scripted"
    is_ai = False

    def __init__(self) -> None:
        self.calls: list[str] = []

    def complete(self, system: str, prompt: str) -> str:
        self.calls.append(prompt)
        if len(self.calls) == 1:
            return '```\npiece "x" { instrument s = synth.sine() part p on wrong { at 0s: seq [A4:1s] } }\n```'
        return (
            '```\npiece "x" { instrument s = synth.sine() part p on s { at 0s: seq [A4:1s] } }\n```'
        )


def test_compose_loop_repairs_compile_errors(tmp_path: Path) -> None:
    prov = _FlakyThenFixed()
    res = compose("a tone", tmp_path, provider=prov, max_iters=3, sr=22050)
    assert res["ok"] and res["iterations"] == 2
    assert "MS202" in prov.calls[1]  # diagnostics were fed back
    assert (tmp_path / "piece.wav").exists() and (tmp_path / "piece.ir.json").exists()


def test_compose_rule_based_is_labelled_non_ai(tmp_path: Path) -> None:
    res = compose("granular texture", tmp_path, provider=RuleBasedProvider(), sr=22050)
    assert res["ok"] and res["ai_generated"] is False

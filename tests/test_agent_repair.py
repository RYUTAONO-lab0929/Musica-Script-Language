"""Repair entry point (DoD #10): the loop starts from a draft that does not compile.

Scripted providers only; CI never calls a real LLM.
"""

import json
from pathlib import Path

import pytest

from musicascript.agent.loop import repair, seed_diagnostics
from musicascript.cli import main

ROOT = Path(__file__).resolve().parents[1]
BROKEN = (ROOT / "examples" / "repair" / "broken_draft.msc.txt").read_text(encoding="utf-8")
FIXED = (
    BROKEN.replace("on belll", "on bell").replace("theem", "theme").replace("-> hal ", "-> hall ")
)
STILL_BROKEN = BROKEN.replace("on belll", "on bell")  # fixes one error, leaves the bus
SR = 22050


class _Seq:
    """Scripted, non-AI provider returning fixed replies in order."""

    name = "scripted-seq"
    is_ai = False

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.calls: list[str] = []

    def complete(self, system: str, prompt: str) -> str:
        self.calls.append(prompt)
        return (
            "```musicascript\n" + self.replies[min(len(self.calls), len(self.replies)) - 1] + "```"
        )


def _codes(diags: list[dict[str, object]]) -> set[object]:
    return {d["code"] for d in diags}


def test_committed_broken_draft_does_not_compile() -> None:
    assert {"MS202", "MS203"} <= _codes(seed_diagnostics(BROKEN))
    assert seed_diagnostics(FIXED) == []


def test_repair_feeds_seed_diagnostics_to_first_call(tmp_path: Path) -> None:
    prov = _Seq([FIXED])
    res = repair(BROKEN, tmp_path, provider=prov, max_iters=3, sr=SR)
    assert res["ok"] and res["mode"] == "repair" and res["iterations"] == 1
    assert res["ai_generated"] is False  # scripted provider is never reported as AI
    first = prov.calls[0]
    assert "Draft to repair" in first and "MS202" in first and "MS203" in first
    seed = res["seed_draft"]
    assert seed["file"] == "seed.msc" and {"MS202", "MS203"} <= _codes(seed["compile_errors"])
    assert (tmp_path / "seed.msc").read_text(encoding="utf-8") == BROKEN
    assert (tmp_path / "piece.wav").exists()
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["mode"] == "repair" and "seed_draft" in report


def test_repair_needs_two_revisions(tmp_path: Path) -> None:
    prov = _Seq([STILL_BROKEN, FIXED])
    res = repair(BROKEN, tmp_path, provider=prov, max_iters=3, sr=SR)
    assert res["ok"] and res["iterations"] == 2 and res["final_iteration"] == 2
    assert _codes(res["history"][0]["compile_errors"]) >= {"MS203"}
    assert "MS202" not in _codes(res["history"][0]["compile_errors"])
    assert "MS203" in prov.calls[1]


def test_repair_gives_up_at_cap(tmp_path: Path) -> None:
    prov = _Seq([BROKEN])
    res = repair(BROKEN, tmp_path, provider=prov, max_iters=2, sr=SR)
    assert not res["ok"] and res["iterations"] == 2 and len(prov.calls) == 2
    assert "piece.wav" not in res.get("files", [])


def test_repair_rejects_draft_that_compiles(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="already compiles"):
        repair(FIXED, tmp_path, provider=_Seq([FIXED]), sr=SR)


def test_cli_repair(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    draft = tmp_path / "draft.msc"
    draft.write_text(BROKEN, encoding="utf-8")
    out = tmp_path / "out"
    # rule-based is deterministic and non-AI; it ignores the draft but exercises the CLI path
    assert main(["repair", str(draft), "-o", str(out), "--provider", "rule-based"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["mode"] == "repair" and res["ai_generated"] is False
    assert {"MS202", "MS203"} <= _codes(res["seed_draft"]["compile_errors"])

    ok = tmp_path / "ok.msc"
    ok.write_text(FIXED, encoding="utf-8")
    assert main(["repair", str(ok), "-o", str(tmp_path / "o2"), "--provider", "rule-based"]) == 2

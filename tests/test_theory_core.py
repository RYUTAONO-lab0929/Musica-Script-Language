import ast
import json
from pathlib import Path

import pytest

from musicascript.cli import main
from musicascript.ir.models import MusicIR
from musicascript.lang.compiler import compile_source
from musicascript.theory import (
    Rule,
    Ruleset,
    RulesetScopeError,
    ScoreView,
    TheoryError,
    get_ruleset,
    ruleset_names,
    validate,
)

CP = "common_practice.basic"
P5 = f"{CP}.parallel_fifths"


def piece(parts: str, meta: str = "", decl: str = "tempo 60") -> MusicIR:
    meta_block = f"meta {{ {meta} }}\n" if meta else ""
    src = f'piece "t" {{\n{meta_block}{decl}\ninstrument s = synth.sine()\n{parts}\n}}'
    return compile_source(src)[0]


# line numbers: line 1 = `piece`, then (meta), decl, instrument, parts...
FIFTHS = "part up on s { at 0b: seq [C5:1b, D5:1b] }\npart lo on s { at 0b: seq [F4:1b, G4:1b] }"


def violations(rep: dict, rule: str) -> list[dict]:
    return [v for v in rep["violations"] if v["rule"] == rule]


def test_registry_lists_builtin_rulesets() -> None:
    assert {"generic.ranges", CP} <= set(ruleset_names())
    with pytest.raises(TheoryError, match="unknown ruleset"):
        get_ruleset("nope")


def test_parallel_fifths_detected_with_location_and_line() -> None:
    ir = piece(FIFTHS)
    rep = validate(ir, CP)
    assert rep["passed"] is False
    assert rep["counts"]["hard"] == 1
    (v,) = violations(rep, P5)
    assert v["kind"] == "hard" and v["severity"] == "error" and not v["excepted"]
    loc = v["location"]
    assert loc["track"] == "up" and loc["event_index"] == 1
    assert loc["time"] == pytest.approx(1.0) and loc["beat"] == pytest.approx(1.0)
    assert loc["line"] == 4  # `part up` is the 4th source line
    assert {r["track"] for r in v["related"]} == {"up", "lo"}
    assert any(r["track"] == "lo" and r["line"] == 5 for r in v["related"])
    assert "F4/C5 -> G4/D5" in v["reason"]
    assert v["fix_candidates"]


def test_contrary_motion_passes_even_into_fifths() -> None:
    # F4/C5 (P5) -> C4/G5 (P12, compound fifth) by contrary motion: not parallel.
    ir = piece(
        "part up on s { at 0b: seq [C5:1b, G5:1b] }\npart lo on s { at 0b: seq [F4:1b, C4:1b] }"
    )
    rep = validate(ir, CP)
    assert rep["passed"] is True
    assert rep["counts"] == {"hard": 0, "soft": 0, "statistical": 0, "aesthetic": 0, "excepted": 0}


def test_oblique_and_static_motion_not_parallel() -> None:
    ir = piece("part up on s { at 0b: seq [C5:1b, C5:1b] }\npart lo on s { at 0b: seq [F4:2b] }")
    assert validate(ir, CP)["passed"] is True


def test_parallel_octaves_including_compound() -> None:
    ir = piece(
        "part up on s { at 0b: seq [C5:1b, D5:1b] }\npart lo on s { at 0b: seq [C3:1b, D3:1b] }"
    )
    rep = validate(ir, CP)
    assert len(violations(rep, f"{CP}.parallel_octaves")) == 1
    assert not violations(rep, P5)


def test_intentional_exception_via_meta_allow() -> None:
    ir = piece(FIFTHS, meta=f'allow: "{P5}, other.rule"')
    rep = validate(ir, CP)
    assert rep["passed"] is True
    assert rep["counts"]["hard"] == 0 and rep["counts"]["excepted"] == 1
    (v,) = violations(rep, P5)
    assert v["excepted"] is True and v["severity"] == "excepted"
    assert P5 in rep["allow"]


def test_exception_wildcard() -> None:
    rep = validate(piece(FIFTHS, meta=f'allow: "{CP}.*"'), CP)
    assert rep["passed"] is True and rep["counts"]["excepted"] == 1


def test_voice_crossing_is_soft() -> None:
    # 'up' is higher on average but dips below 'lo' on beat 1.
    ir = piece(
        "part up on s { at 0b: seq [C6:1b, E4:1b, C6:1b] }\n"
        "part lo on s { at 0b: seq [C4:1b, G4:1b, C4:1b] }"
    )
    rep = validate(ir, CP)
    (v,) = violations(rep, f"{CP}.voice_crossing")
    assert v["kind"] == "soft" and v["location"]["time"] == pytest.approx(1.0)
    assert rep["passed"] is True  # soft violations never fail validation


def test_polyphonic_track_reduced_to_highest_note() -> None:
    ir = piece(
        "part up on s { at 0b: seq [C5:1b, D5:1b] }\npart lo on s { at 0b: chord [C3, F4]:1b\nat 1b: chord [C3, G4]:1b }"
    )
    view = ScoreView(ir)
    assert [s.notes["lo"].midi for s in view.slices] == [65, 67]
    assert len(violations(validate(ir, CP), P5)) == 1


def test_ruleset_refused_on_19_edo() -> None:
    ir = piece(FIFTHS, decl="tempo 60 tuning edo(19)")
    with pytest.raises(RulesetScopeError, match="edo19"):
        validate(ir, CP)
    # A tuning-neutral ruleset still applies.
    assert validate(ir, "generic.ranges")["tuning"] == "edo19"


def test_ruleset_refused_on_just_intonation_and_foreign_style() -> None:
    ji = "tempo 60 tuning ratios([1, 1.0667, 1.125, 1.2, 1.25, 1.3333, 1.40625, 1.5, 1.6, 1.6667, 1.8, 1.875])"
    with pytest.raises(RulesetScopeError):
        validate(piece(FIFTHS, decl=ji), CP)
    with pytest.raises(RulesetScopeError, match="style"):
        validate(piece(FIFTHS, meta='style: "serialism"'), CP)
    assert validate(piece(FIFTHS, meta='style: "baroque"'), CP)["passed"] is False


def test_ranges_hard_and_leap_soft() -> None:
    ir = piece(
        "part a on s { at 0b: seq [C2:1b, C5:1b] }\npart b on s { at 0b: seq [A4:1b] }",
        meta="range_a: [100hz, 2000hz]",
    )
    rep = validate(ir, "generic.ranges")
    (r,) = violations(rep, "generic.ranges.out_of_range")
    assert r["location"]["track"] == "a" and r["location"]["event_index"] == 0
    assert "below" in r["reason"] and "meta range_a" in r["reason"]
    (lp,) = violations(rep, "generic.ranges.extreme_leap")  # C2 -> C5 = 3 octaves
    assert lp["kind"] == "soft"
    assert rep["passed"] is False


def test_ranges_default_band_and_bad_meta() -> None:
    assert validate(piece("part a on s { at 0b: seq [C4:1b, 30hz:1b] }"), "generic.ranges")[
        "passed"
    ]
    rep = validate(piece("part a on s { at 0b: seq [10hz:1b] }"), "generic.ranges")
    assert rep["counts"]["hard"] == 1
    with pytest.raises(TheoryError, match="range"):
        validate(
            piece("part a on s { at 0b: seq [C4:1b] }", meta="range: [500hz, 100hz]"),
            "generic.ranges",
        )


def test_json_report_shape() -> None:
    rep = validate(piece(FIFTHS), CP)
    again = json.loads(json.dumps(rep))
    assert again == rep
    assert set(rep) >= {
        "report_version",
        "piece",
        "ruleset",
        "scope",
        "tuning",
        "passed",
        "counts",
        "rules",
        "allow",
        "violations",
    }
    assert rep["scope"] == {
        "tunings": ["edo12"],
        "styles": sorted(get_ruleset(CP).styles or []),
        "uses_12edo": True,
    }
    v = rep["violations"][0]
    assert set(v) == {
        "rule",
        "kind",
        "severity",
        "excepted",
        "location",
        "related",
        "reason",
        "fix_candidates",
    }
    assert set(v["location"]) == {"track", "event_index", "time", "beat", "line"}


def test_rule_model_guards() -> None:
    with pytest.raises(TheoryError):
        Rule(id="x.y", ruleset="x", kind="bogus", description="", check=lambda v: [])  # type: ignore[arg-type]
    with pytest.raises(TheoryError):
        Rule(id="other.y", ruleset="x", kind="hard", description="", check=lambda v: [])
    with pytest.raises(TheoryError, match="12-EDO"):
        Ruleset(name="x", description="", rules=(), uses_12edo=True)


def test_cli_validate_exit_codes(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    bad = tmp_path / "bad.msc"
    bad.write_text(f'piece "t" {{\ntempo 60\ninstrument s = synth.sine()\n{FIFTHS}\n}}')
    assert main(["validate", str(bad), "--ruleset", CP]) == 1
    out = capsys.readouterr().out
    assert f"bad.msc:4: error [{P5}]" in out and "FAILED" in out

    assert main(["validate", str(bad), "--ruleset", CP, "--json"]) == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["passed"] is False and rep["counts"]["hard"] == 1

    ok = tmp_path / "ok.msc"
    ok.write_text(
        f'piece "t" {{\nmeta {{ allow: "{P5}" }}\ntempo 60\ninstrument s = synth.sine()\n{FIFTHS}\n}}'
    )
    assert main(["validate", str(ok), "--ruleset", CP]) == 0

    ir_json = tmp_path / "p.ir.json"
    ir_json.write_text(piece(FIFTHS, decl="tempo 60 tuning edo(19)").to_json())
    capsys.readouterr()
    assert main(["validate", str(ir_json), "--ruleset", CP]) == 2
    assert "edo19" in capsys.readouterr().err
    assert main(["validate", str(ir_json), "--ruleset", "generic.ranges"]) == 0
    assert main(["validate", str(ok), "--ruleset", "missing.ruleset"]) == 2


def test_theory_does_not_import_lang_or_runtime() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "musicascript" / "theory"
    for f in root.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            mods: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            elif isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            for m in mods:
                if m.startswith("musicascript."):
                    assert m.split(".")[1] in {"ir", "tuning", "theory"}, f"{f.name} imports {m}"

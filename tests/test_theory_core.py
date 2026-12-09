import ast
import json
import time
from pathlib import Path

import pytest

from musicascript.cli import main
from musicascript.ir.models import MusicIR, NoteEvent, Track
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
from musicascript.theory.hindustani import raga_grammar_from_track
from musicascript.theory.posttonal import isorhythm_from_track
from musicascript.tuning import log2_ratio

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
    assert rep["counts"] == {
        "hard": 0,
        "soft": 0,
        "statistical": 0,
        "aesthetic": 0,
        "excepted": 0,
        "not_analysed": 0,
    }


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


def _imported_modules(f: Path, root: Path) -> list[str]:
    """Absolute module names imported by `f`, resolving relative and `from pkg import mod`."""
    pkg = ["musicascript", *f.relative_to(root).with_suffix("").parts[:-1]]
    if f.name == "__init__.py":
        pkg = ["musicascript", *f.relative_to(root).parts[:-1]]
    mods: list[str] = []
    for node in ast.walk(ast.parse(f.read_text())):
        if isinstance(node, ast.Import):
            mods += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - (node.level - 1)]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            mods.append(module)
            mods += [f"{module}.{a.name}" for a in node.names]  # `from musicascript import lang`
    return mods


def test_theory_does_not_import_lang_or_runtime() -> None:
    src = Path(__file__).resolve().parents[1] / "src" / "musicascript"
    files = list((src / "theory").rglob("*.py"))
    assert files
    for f in files:
        for m in _imported_modules(f, src):
            parts = m.split(".")
            if parts[0] == "musicascript" and len(parts) > 1:
                # `echo` (#124) is a dependency-free leaf shared with `ir` (message shortening)
                assert parts[1] in {"ir", "tuning", "theory", "echo"}, f"{f.name} imports {m}"


def test_layering_checker_catches_indirect_forms(tmp_path: Path) -> None:
    pkg = tmp_path / "theory"
    pkg.mkdir()
    bad = pkg / "x.py"
    bad.write_text(
        "from musicascript import lang\nfrom .. import runtime\nfrom ..lang import parser\n"
    )
    mods = _imported_modules(bad, tmp_path)
    assert {"musicascript.lang", "musicascript.runtime", "musicascript.lang.parser"} <= set(mods)


# ---------------------------------------------------------------- review fixes (PR #37)


def test_microtonal_notes_not_rounded_into_12edo() -> None:
    for up in ("C5+49c:1b, D5+49c:1b", "530hz:1b, 595hz:1b"):
        ir = piece(
            f"part up on s {{ at 0b: seq [{up}] }}\npart lo on s {{ at 0b: seq [F4:1b, G4:1b] }}"
        )
        rep = validate(ir, CP)
        assert rep["passed"] is True, up
        assert not violations(rep, P5)
        assert rep["counts"]["not_analysed"] == 2
        na = rep["not_analysed"][0]
        assert na["severity"] == "info" and na["location"]["track"] == "up"
        assert abs(na["cents_from_12edo"]) > 10
    # small deviations (<= 10 cents) are still on the grid
    ir = piece(
        "part up on s { at 0b: seq [C5+5c:1b, D5+5c:1b] }\npart lo on s { at 0b: seq [F4:1b, G4:1b] }"
    )
    rep = validate(ir, CP)
    assert len(violations(rep, P5)) == 1 and rep["counts"]["not_analysed"] == 0


def test_midi_relative_to_tuning_reference() -> None:
    ir = piece(FIFTHS, decl="tempo 60 tuning edo(12, a4: 415hz)")
    view = ScoreView(ir)
    assert [n.midi for n in view.track("up").notes] == [72, 74]
    assert all(abs(n.cents) < 1e-6 for t in view.tracks for n in t.notes)
    (v,) = violations(validate(ir, CP), P5)
    assert "F4/C5 -> G4/D5" in v["reason"]


def test_no_false_crossing_when_other_voice_rests() -> None:
    ir = piece(
        "part sop on s { at 0b: seq [E4:1b, F4:1b] }\n"
        "part alto on s { at 0b: seq [C4:1b, D4:1b, G5:1b, A5:1b, C6:1b, E6:1b] }"
    )
    rep = validate(ir, CP)
    assert not violations(rep, f"{CP}.voice_crossing")


def test_crossing_detected_past_resting_middle_voice() -> None:
    ir = piece(
        "part s1 on s { at 0b: seq [C6:1b, C3:1b, C6:1b] }\n"
        "part a on s { at 0b: seq [G4:1b, rest:1b, G4:1b] }\n"
        "part b on s { at 0b: seq [C4:1b, C4:1b, C4:1b] }"
    )
    rep = validate(ir, CP)
    (v,) = violations(rep, f"{CP}.voice_crossing")
    assert v["location"]["track"] == "s1" and v["location"]["time"] == pytest.approx(1.0)


def test_parallels_across_a_rest_are_flagged() -> None:
    ir = piece(
        "part up on s { at 0b: seq [C5:1b, rest:1b, D5:1b] }\npart lo on s { at 0b: seq [F4:1b, rest:1b, G4:1b] }"
    )
    (v,) = violations(validate(ir, CP), P5)
    assert v["location"]["time"] == pytest.approx(2.0)


def _big_ir(n_events: int, n_tracks: int = 4) -> MusicIR:
    base = piece("part t0 on s { at 0b: seq [C4:1b] }")
    per = n_events // n_tracks
    tracks = []
    for k in range(n_tracks):
        evs = [
            NoteEvent(
                start=i * 0.05, dur=0.05, freq=130.81 * 2 ** (((i * (k + 3)) % 24 + 12 * k) / 12)
            )
            for i in range(per)
        ]
        tracks.append(Track(id=f"t{k}", instrument="s", events=evs))
    return base.model_copy(update={"tracks": tracks, "duration": per * 0.05 + 1})


def test_validate_scales_to_compiler_event_limit() -> None:
    ir = _big_ir(50_000)
    t0 = time.perf_counter()
    validate(ir, CP)
    validate(ir, "generic.ranges")
    elapsed = time.perf_counter() - t0
    # Measured ~0.37 s locally (common_practice 0.29 s + generic 0.08 s); ~5x CI headroom.
    assert elapsed < 2, elapsed


# ---------------------------------------------------------------- #159 denormal external IR
@pytest.mark.parametrize("freq", [5e-324, 1e-322, 2.2e-321])
def test_denormal_freq_from_external_ir_does_not_crash_the_theory_tools(freq: float) -> None:
    """#159: below about 2.2e-321 Hz `freq / reference_hz` underflows to 0 and the view raised
    a raw "math domain error". The compiler never emits such a freq (MS240), but external IR
    only requires freq > 0."""
    base = piece("part a on s { at 0b: seq [A4:1b] }")
    events = [
        NoteEvent(start=0.0, dur=1.0, freq=freq),
        NoteEvent(start=0.0, dur=1.0, freq=440.0),
        NoteEvent(start=1.0, dur=1.0, freq=freq),
    ]
    track = base.tracks[0].model_copy(update={"events": events})
    ir = base.model_copy(update={"tracks": [track]})
    view = ScoreView(ir)
    notes = view.tracks[0].notes
    lo = min(notes, key=lambda n: n.freq)
    assert lo.freq == freq and lo.midi < -12_000
    assert lo.octaves_to(max(notes, key=lambda n: n.freq)) > 1000
    for name in ("generic.ranges", CP, "common_practice.chorale"):
        assert validate(ir, name)["ruleset"] == name
    assert isorhythm_from_track(ir, "a")["track"] == "a"
    assert raga_grammar_from_track(ir, "a", "yaman")["track"] == "a"


def test_log2_ratio_is_exact_for_ordinary_values_and_finite_for_extremes() -> None:
    import math

    for f, ref in ((440.0, 440.0), (261.6255653005986, 440.0), (1e-300, 415.0), (23999.0, 1.0)):
        assert log2_ratio(f, ref) == math.log2(f / ref)
    assert log2_ratio(5e-324, 440.0) == -1074 - math.log2(440.0)  # f / ref underflows
    assert log2_ratio(1e300, 5e-324) == math.log2(1e300) + 1074  # f / ref overflows

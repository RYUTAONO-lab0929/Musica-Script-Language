"""Hindustani rāg/tāl tools, the culture.hindustani profiles and the Yaman example (issue #19).

No network and no dataset: everything is checked against the data in
`musicascript.theory.hindustani`, the built-in profiles and a compiled example.
"""

from __future__ import annotations

import math
import shutil
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from musicascript.ir.models import MusicIR, Tuning
from musicascript.knowledge import load_catalog
from musicascript.knowledge.bindings import ANALYSIS_TOOLS, known_algorithms
from musicascript.knowledge.loader import RECORD_ONLY_ESTABLISHED_WARNING, builtin_pack_dir
from musicascript.lang.compiler import compile_source
from musicascript.runtime.standalone.renderer import render
from musicascript.theory import (
    COMMON_PRACTICE_STYLES,
    HINDUSTANI_STYLES,
    MEDIEVAL_STYLES,
    RulesetScopeError,
    TheoryError,
    analyze_harmony,
    hindustani,
    validate,
)
from musicascript.theory.hindustani import (
    JI_5LIMIT_SVARA_RATIOS,
    RAGAS,
    TALAS,
    check_raga_sequence,
    count_pakad,
    format_svaras,
    get_raga,
    get_tala,
    ji_svara_tuning,
    parse_svaras,
    raga_grammar_from_track,
    svara_tuning_table,
    tala_check_track,
    validate_tala_rhythm,
)
from musicascript.theory.view import tuning_key
from musicascript.tuning import degree_frequency
from musicascript.tuning.intervals import prime_limit

ROOT = Path(__file__).resolve().parents[1]
PROFILES = builtin_pack_dir() / "profiles"
EXAMPLE = ROOT / "examples" / "raga_yaman.msc"
CULTURE = "culture.hindustani"
RAGA_PROFILES = {
    "culture.hindustani.raga.yaman": "yaman",
    "culture.hindustani.raga.bhairav": "bhairav",
    "culture.hindustani.raga.bhimpalasi": "bhimpalasi",
}
ALL = (CULTURE, *RAGA_PROFILES)

# #255 warnings on established record-only claims in the built-in pack: 9 Machaut, 2 Machaut
# motets, 3 Bach, 4 Bach fugue, 1 Bach chorales. Update when a claim's sources change.
BUILTIN_RECORD_ONLY_ESTABLISHED = 19


@pytest.fixture(scope="module")
def catalog():  # type: ignore[no-untyped-def]
    return load_catalog(plugins=False)


@pytest.fixture(scope="module")
def yaman_ir() -> MusicIR:
    ir, diags = compile_source(EXAMPLE.read_text(encoding="utf-8"))
    assert not [d for d in diags if d.severity == "error"], diags
    return ir


# ------------------------------------------------------------------ tāl cycles
@pytest.mark.parametrize(
    ("name", "matras", "grouping", "labels", "khali"),
    [
        ("tintal", 16, (4, 4, 4, 4), ["x", "2", "0", "3"], (9,)),
        ("ektal", 12, (2, 2, 2, 2, 2, 2), ["x", "0", "2", "0", "3", "4"], (3, 7)),
        ("jhaptal", 10, (2, 3, 2, 3), ["x", "2", "0", "3"], (6,)),
        ("rupak", 7, (3, 2, 2), ["x/0", "1", "2"], (1,)),
    ],
)
def test_tala_cycle_lengths_and_vibhag_structure(
    name: str, matras: int, grouping: tuple[int, ...], labels: list[str], khali: tuple[int, ...]
) -> None:
    t = TALAS[name]
    assert t.matras == matras == sum(t.grouping)
    assert t.grouping == grouping
    assert [v.label for v in t.vibhags] == labels
    assert t.khali_matras == khali
    assert t.vibhag_starts[0] == 1
    assert set(t.tali_matras) | set(t.khali_matras) == set(t.vibhag_starts)
    # every mātrā belongs to exactly one vibhāg, in order
    owners = [t.vibhag_of(m) for m in range(1, matras + 1)]
    assert owners == sorted(owners) and len(set(owners)) == len(grouping)


def test_rupak_sam_is_khali_and_other_tals_start_with_a_clap() -> None:
    assert TALAS["rupak"].vibhags[0].clap == "khali"
    for name in ("tintal", "ektal", "jhaptal"):
        assert TALAS[name].vibhags[0].clap == "tali"
        assert TALAS[name].vibhags[0].label == "x"


def test_tala_aliases_and_unknown() -> None:
    assert get_tala("Teental") is TALAS["tintal"]
    assert get_tala("Tīntāl") is TALAS["tintal"]
    assert get_tala("rupak tal") is TALAS["rupak"]
    with pytest.raises(TheoryError):
        get_tala("adi")  # a Carnatic tāla, deliberately not modelled


def test_validate_tala_rhythm_positions_and_cycles() -> None:
    r = validate_tala_rhythm([2, 3, 2, 3], "jhaptal")
    assert r.ok and r.cycles == 1
    assert [(p.matra, p.label) for p in r.positions] == [(1, "x"), (3, "2"), (6, "0"), (8, "3")]
    two = validate_tala_rhythm([4] * 8, "tintal")
    assert two.ok and two.cycles == 2
    assert sum(p.on_sam for p in two.positions) == 2
    frac = validate_tala_rhythm(["1/2", "1/2", 1, 5], "rupak")
    assert frac.ok
    assert frac.positions[1].matra == 1 and frac.positions[1].offset == Fraction(1, 2)


def test_validate_tala_rhythm_reports_problems() -> None:
    bad = validate_tala_rhythm([4, 4, 4], "tintal")
    assert not bad.ok and "whole number" in bad.problems[0]
    assert validate_tala_rhythm([4, 4, 4], "tintal", complete_cycles=False).ok
    land = validate_tala_rhythm([3, 3], "ektal", complete_cycles=False, end_on_sam=True)
    assert any("not on sam" in p for p in land.problems)
    # a phrase starting on mātrā 13 of tīntāl that lands on the next sam
    mukhra = validate_tala_rhythm(
        [1, 1, 2], "tintal", start_matra=13, complete_cycles=False, end_on_sam=True
    )
    assert mukhra.ok and mukhra.positions[0].label == "3"
    assert not validate_tala_rhythm([0, 4], "tintal").ok
    assert not validate_tala_rhythm(["x"], "tintal").ok
    with pytest.raises(TheoryError):
        validate_tala_rhythm([1], "tintal", start_matra=17)


# ------------------------------------------------------------------ svaras + tuning
def test_svara_notation_round_trip() -> None:
    s = parse_svaras("N. R G M D N S'")
    assert s == (-1, 2, 4, 6, 9, 11, 12)
    assert format_svaras(s) == "N. R G M D N S'"
    assert parse_svaras("S, r; g  m''") == (0, 1, 3, 29)
    with pytest.raises(TheoryError):
        parse_svaras("Sa Re")


def test_ji_svara_model_is_5_limit_and_differs_from_12edo() -> None:
    ratios = JI_5LIMIT_SVARA_RATIOS
    assert len(ratios) == 12 and ratios[0] == 1 and list(ratios) == sorted(ratios)
    assert all(1 <= r < 2 and prime_limit(r) <= 5 for r in ratios)
    table = svara_tuning_table()
    devs = [row["ji_minus_edo12"] for row in table]
    assert min(devs) == pytest.approx(-15.641, abs=1e-3)  # Dha 5/3
    assert max(devs) == pytest.approx(17.596, abs=1e-3)  # komal Ni 9/5
    assert table[4]["ratio"] == "5/4" and table[4]["cents"] == pytest.approx(386.314, abs=1e-3)
    t = ji_svara_tuning(220.0)
    assert tuning_key(t) == "ratios12" and t.tonic_hz == 220.0


# ------------------------------------------------------------------ rāg grammar
def test_every_rag_is_consistent_with_its_own_specification() -> None:
    for rg in RAGAS.values():
        assert check_raga_sequence(rg.aroha, rg).conforms, rg.id
        assert check_raga_sequence(rg.avaroha, rg).conforms, rg.id
        for p in rg.pakad:
            assert check_raga_sequence(p, rg).conforms, (rg.id, format_svaras(p))
            assert count_pakad(p, rg) >= 1
        assert rg.vadi in rg.classes and rg.samvadi in rg.classes
        assert rg.vadi != rg.samvadi


def test_raga_pitch_sets() -> None:
    assert RAGAS["yaman"].classes == frozenset({0, 2, 4, 6, 7, 9, 11})  # tivra Ma
    assert RAGAS["bhairav"].classes == frozenset({0, 1, 4, 5, 7, 8, 11})  # komal Re, Dha
    assert RAGAS["bhimpalasi"].classes == frozenset({0, 2, 3, 5, 7, 9, 10})  # komal Ga, Ni
    assert RAGAS["bhimpalasi"].aroha_classes == frozenset({0, 3, 5, 7, 10})  # auḍav ascent
    assert get_raga("Bhīmpalāsī") is RAGAS["bhimpalasi"]
    with pytest.raises(TheoryError):
        get_raga("todi")


def test_grammar_reports_foreign_svaras_and_direction_violations() -> None:
    r = check_raga_sequence("S R G m P", "yaman")  # shuddh Ma; Pa in ascent
    assert [(i.index, i.rule) for i in r.issues] == [(3, "foreign_svara"), (4, "ascent")]
    # Yaman as taught by Rajput: Pa is not an ascent note; Bhatkhande's version allows it
    assert not check_raga_sequence("G M P", "yaman").conforms
    assert check_raga_sequence("G M P", "yaman_bhatkhande").conforms
    # Bhīmpalāsī: Re and Dha only in descent
    up = check_raga_sequence("n. S R g", "bhimpalasi")
    assert [i.rule for i in up.issues] == ["ascent"]
    assert check_raga_sequence("P D", "bhimpalasi").issues[0].rule == "ascent"
    assert check_raga_sequence("n D P", "bhimpalasi").conforms
    assert check_raga_sequence("S r G m", "bhairav").conforms
    assert check_raga_sequence("S R G", "bhairav").issues[0].rule == "foreign_svara"


def test_pakad_licenses_its_own_turns() -> None:
    # in Bhīmpalāsī's pakaḍ, g -> P ascends: P is an āroh note anyway; m -> g descends.
    r = check_raga_sequence("m g P m g m g R S", "bhimpalasi")
    assert r.conforms


def test_vadi_statistics_are_weighted_by_duration() -> None:
    seq = "N. R G R S"
    even = check_raga_sequence(seq, "yaman")
    assert even.vadi_share == pytest.approx(0.2) and even.samvadi_share == pytest.approx(0.2)
    long_ga = check_raga_sequence(seq, "yaman", durations=[1, 1, 6, 1, 1])
    assert long_ga.vadi_share == pytest.approx(0.6) and long_ga.vadi_rank == 1
    assert long_ga.pakad_occurrences == 1
    with pytest.raises(TheoryError):
        check_raga_sequence(seq, "yaman", durations=[1, 2])
    absent = check_raga_sequence("S R S", "yaman")
    assert absent.vadi_rank == 0 and absent.vadi_share == 0


# ------------------------------------------------------------------ example piece
def test_example_uses_its_own_ji_tuning_not_12edo(yaman_ir: MusicIR) -> None:
    t = yaman_ir.tuning
    assert tuning_key(t) == "ratios12" and t.tonic_hz == 220.0
    for got, want in zip(t.steps, JI_5LIMIT_SVARA_RATIOS, strict=True):
        assert got == pytest.approx(float(want), abs=1e-12)
    melody = next(tr for tr in yaman_ir.tracks if tr.id == "melody")
    allowed = [220.0 * float(r) * 2**k for r in JI_5LIMIT_SVARA_RATIOS for k in (-1, 0, 1)]
    for e in melody.events:
        assert min(abs(e.freq - a) for a in allowed) < 1e-9
    freqs = {round(e.freq, 6) for e in melody.events}
    assert 275.0 in freqs  # Ga = 5/4 above Sa 220 Hz; 12-EDO would be 277.183 Hz
    assert round(220 * 2 ** (4 / 12), 6) not in freqs


def test_example_conforms_to_yaman_and_tintal(yaman_ir: MusicIR) -> None:
    rep = raga_grammar_from_track(yaman_ir, "melody", "yaman")
    assert rep["conforms"] and rep["off_grid"] == []
    assert rep["vadi_rank"] == 1 and rep["pakad_occurrences"] >= 2
    tal = tala_check_track(yaman_ir, "tal", "tintal", sam_beat=24)
    assert tal["problems"] == [] and tal["onsets"] == 32 and tal["onsets_on_sam"] == 2
    assert tal["per_vibhag_label"] == {"x": 8, "2": 8, "0": 8, "3": 8}
    vel = {}
    for tr in yaman_ir.tracks:
        if tr.id == "tal":
            vel = {round(e.start, 6): e.velocity for e in tr.events}
    beat = 60 / 80
    khali = [vel[round((24 + 8 + k) * beat, 6)] for k in range(4)]
    tali = [vel[round((24 + k) * beat, 6)] for k in range(4)]
    assert max(khali) < min(tali)


def test_example_renders_in_its_tuning(yaman_ir: MusicIR) -> None:
    res = render(yaman_ir, sr=22050, stems=True)
    peak = float(np.max(np.abs(res.mix)))
    assert 0 < peak <= 10 ** (-1 / 20) + 1e-6
    x = res.stems["melody"].mean(axis=1)
    # sustained Ga in the opening (beats 3-6 at 80 bpm): measure its fundamental
    seg = x[int(2.4 * res.sr) : int(4.4 * res.sr)]
    n = 1 << 20
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), n))
    f = np.fft.rfftfreq(n, 1 / res.sr)
    band = (f > 250) & (f < 300)
    f0 = float(f[band][np.argmax(spec[band])])
    assert abs(1200 * math.log2(f0 / 275.0)) < 2.0  # within 2 cents of 5/4
    assert abs(1200 * math.log2(f0 / (220 * 2 ** (4 / 12)))) > 10.0  # clearly not 12-EDO


# ------------------------------------------------------------------ scope gates
def test_rag_tools_refuse_other_styles_and_tunings(yaman_ir: MusicIR) -> None:
    baroque = yaman_ir.model_copy(update={"meta": {**yaman_ir.meta, "style": "baroque"}})
    with pytest.raises(RulesetScopeError):
        raga_grammar_from_track(baroque, "melody", "yaman")
    with pytest.raises(RulesetScopeError):
        tala_check_track(baroque, "tal", "tintal")
    edo19 = yaman_ir.model_copy(
        update={"tuning": yaman_ir.tuning.model_copy(update={"kind": "edo", "divisions": 19})}
    )
    with pytest.raises(RulesetScopeError):
        raga_grammar_from_track(edo19, "melody", "yaman")


def test_common_practice_tools_refuse_the_hindustani_example(yaman_ir: MusicIR) -> None:
    for rs in ("common_practice.basic", "common_practice.chorale"):
        with pytest.raises(RulesetScopeError):
            validate(yaman_ir, rs)
    with pytest.raises(RulesetScopeError):
        analyze_harmony(yaman_ir)


def test_style_sets_are_disjoint() -> None:
    assert not HINDUSTANI_STYLES & COMMON_PRACTICE_STYLES
    assert not HINDUSTANI_STYLES & MEDIEVAL_STYLES


# ------------------------------------------------------------------ profiles
def test_hindustani_profiles_load_without_issues(catalog) -> None:  # type: ignore[no-untyped-def]
    # the only accepted issues are the #255 warnings on established record-only claims
    # (none of them in the Hindustani profiles: Clarke's §1/§2 citations were read; the one
    # mixed Clarke locator in common-tals is record-only (#259) but that claim also cites a
    # source read in full)
    other = [i for i in catalog.issues if RECORD_ONLY_ESTABLISHED_WARNING not in i.message]
    assert other == [], [i.format() for i in other]
    warned = [i for i in catalog.issues if RECORD_ONLY_ESTABLISHED_WARNING in i.message]
    assert all(i.level == "warning" for i in warned), [i.format() for i in warned]
    assert len(warned) == BUILTIN_RECORD_ONLY_ESTABLISHED, [i.format() for i in warned]
    assert not [i for i in catalog.issues if "culture.hindustani" in i.file]
    assert set(ALL) <= set(catalog.profiles)
    assert catalog.profiles[CULTURE].profile.kind == "culture"
    for pid in RAGA_PROFILES:
        p = catalog.profiles[pid].profile
        assert p.kind == "work-group" and p.parent == CULTURE


def test_hindustani_claims_cite_registered_real_sources(catalog) -> None:  # type: ignore[no-untyped-def]
    for pid in ALL:
        prof = catalog.profiles[pid].profile
        assert prof.limitations and prof.claims()
        assert "Supported features" in " ".join(prof.limitations)
        for _, claim in prof.claims():
            for c in claim.sources:
                src = catalog.sources[c.id]
                assert src.type != "synthetic-test"
                assert src.retrieved.isoformat() == "2026-12-09"
                assert src.license and (src.publisher or src.url)


def test_hindustani_scope_and_bindings(catalog) -> None:  # type: ignore[no-untyped-def]
    for pid in ALL:
        prof = catalog.profiles[pid].profile
        styles = set(prof.scope.styles)
        assert styles and styles <= HINDUSTANI_STYLES
        assert set(prof.scope.tunings) == {"ratios12", "edo12"}
        for _, claim in prof.claims():
            assert not claim.rules  # no theory ruleset is bound (none is Hindustani-scoped)
            for a in claim.algorithms:
                assert a.status == "implemented" and a.id in known_algorithms()
                tool = ANALYSIS_TOOLS[a.id]
                assert tool.styles is None or styles <= tool.styles
    bound = {
        a.id for pid in ALL for _, c in catalog.profiles[pid].profile.claims() for a in c.algorithms
    }
    assert {
        "theory.hindustani.check_raga_sequence",
        "theory.hindustani.raga_grammar_from_track",
        "theory.hindustani.validate_tala_rhythm",
        "theory.hindustani.tala_check_track",
    } <= bound
    assert ANALYSIS_TOOLS["theory.hindustani.check_raga_sequence"].func is (
        hindustani.check_raga_sequence
    )
    assert ANALYSIS_TOOLS["theory.hindustani.raga_grammar_from_track"].tunings == frozenset(
        {"edo12", "ratios12", "cents12"}
    )


def test_profile_text_matches_machine_readable_rag_data(catalog) -> None:  # type: ignore[no-untyped-def]
    for pid, rid in RAGA_PROFILES.items():
        rg = RAGAS[rid]
        claims = {c.id: c for _, c in catalog.profiles[pid].profile.claims()}
        text = " ".join(claims["aroh-avroh"].statement.split())
        flat = text.replace(",", "")
        assert format_svaras(rg.aroha) in flat, (pid, format_svaras(rg.aroha))
        assert format_svaras(rg.avaroha) in flat, (pid, format_svaras(rg.avaroha))
        vs = claims["vadi-samvadi"].statement
        names = {
            "S": "Sā",
            "r": "Re",
            "R": "Re",
            "g": "Ga",
            "G": "Ga",
            "m": "Ma",
            "M": "Ma",
            "P": "Pa",
            "d": "Dha",
            "D": "Dha",
            "n": "Ni",
            "N": "Ni",
        }
        letters = hindustani.SVARA_LETTERS
        assert f"vādī {names[letters[rg.vadi]]}".lower() in vs.lower(), pid
    bk = RAGAS["yaman_bhatkhande"]
    claims = {
        c.id: c for _, c in catalog.profiles["culture.hindustani.raga.yaman"].profile.claims()
    }
    text = " ".join(claims["bhatkhande-version"].statement.split()).replace(",", "")
    assert format_svaras(bk.aroha) in text and format_svaras(bk.avaroha) in text


def _pack_with(
    tmp_path: Path,
    profile_file: str,
    new_id: str,
    insert: str,
    anchor: str = "      status: established\n",
) -> Path:
    pack = tmp_path / "pack"
    (pack / "profiles").mkdir(parents=True)
    shutil.copy(builtin_pack_dir() / "sources.yaml", pack / "sources.yaml")
    text = (PROFILES / profile_file).read_text(encoding="utf-8")
    old_id = text.split("\nid: ", 1)[1].split("\n", 1)[0]
    text = text.replace(f"\nid: {old_id}\n", f"\nid: {new_id}\n", 1)
    text = text.replace("\nparent: culture.hindustani\n", "\n", 1)
    text = text.replace("\nparent: composer.bach\n", "\n", 1)
    assert anchor in text
    text = text.replace(anchor, anchor + insert, 1)
    (pack / "profiles" / "p.yaml").write_text(text, encoding="utf-8")
    return pack


@pytest.mark.parametrize(
    "binding",
    [
        "      rules: [{rule: common_practice.basic.parallel_fifths, kind: hard}]\n",
        "      rules: [{rule: common_practice.chorale.parallel_octaves, kind: hard}]\n",
        "      algorithms: [{id: theory.harmony.analyze_harmony, status: implemented}]\n",
        "      algorithms: [{id: theory.posttonal.isorhythm_from_track, status: implemented}]\n",
    ],
)
def test_loader_rejects_western_bindings_in_hindustani_scope(tmp_path: Path, binding: str) -> None:
    # insert into the bhatkhande-version claim, which has no bindings of its own
    anchor = (
        "more than one version.\n" + '      sources: [{id: SRC-CLARKE-2024, locator: "§2.5.9"}]\n'
    )
    anchor += "      status: supported\n      confidence: high\n"
    pack = _pack_with(
        tmp_path, "culture.hindustani.raga.yaman.yaml", "test.yaman-copy", binding, anchor=anchor
    )
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    msgs = [i.message for i in cat.errors]
    assert any("scoped to" in m for m in msgs), msgs


@pytest.mark.parametrize(
    "tool",
    [
        "theory.hindustani.check_raga_sequence",
        "theory.hindustani.raga_grammar_from_track",
        "theory.hindustani.validate_tala_rhythm",
        "theory.hindustani.tala_check_track",
    ],
)
def test_loader_rejects_hindustani_tools_in_western_scope(tmp_path: Path, tool: str) -> None:
    binding = f"      algorithms: [{{id: {tool}, status: implemented}}]\n"
    pack = _pack_with(tmp_path, "composer.bach.chorales.yaml", "test.bach-copy", binding)
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    msgs = [i.message for i in cat.errors]
    assert any("scoped to" in m for m in msgs), msgs


def test_unmodified_copy_is_valid(tmp_path: Path) -> None:
    pack = _pack_with(tmp_path, "culture.hindustani.raga.bhimpalasi.yaml", "test.bp-copy", "")
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    assert cat.errors == [], [i.format() for i in cat.errors]


# ------------------------------------------------------------------ input validation (review)
@pytest.mark.parametrize("tol", [math.nan, math.inf, -1.0, 50.0, 80.0])
def test_raga_grammar_rejects_bad_tolerance(yaman_ir: MusicIR, tol: float) -> None:
    with pytest.raises(TheoryError):
        raga_grammar_from_track(yaman_ir, "melody", "yaman", tolerance_cents=tol)


def test_raga_grammar_tolerance_zero_and_off_grid_reporting(yaman_ir: MusicIR) -> None:
    # the example's notes are exact JI degrees: a 0-cent tolerance still locates them all
    exact = raga_grammar_from_track(yaman_ir, "melody", "yaman", tolerance_cents=0.0)
    assert exact["off_grid"] == []
    # read against 12-EDO, the same JI frequencies are up to 15.6 cents off: reported
    edo = yaman_ir.model_copy(
        update={"tuning": yaman_ir.tuning.model_copy(update={"kind": "edo", "divisions": 12})}
    )
    rep = raga_grammar_from_track(edo, "melody", "yaman", tolerance_cents=10.0)
    assert rep["off_grid"] and rep["notes"] + len(rep["off_grid"]) == 41


@pytest.mark.parametrize("sam", [math.nan, math.inf, -math.inf])
def test_tala_check_track_rejects_non_finite_sam_beat(yaman_ir: MusicIR, sam: float) -> None:
    with pytest.raises(TheoryError):
        tala_check_track(yaman_ir, "tal", "tintal", sam_beat=sam)


def test_cents_tuning_positions_follow_how_the_tuning_sounds(yaman_ir: MusicIR) -> None:
    # a cents12 tuning whose first step is 10 cents: degree k sounds steps[k] cents above Sa
    steps = [10.0 + 100.0 * k for k in range(12)]
    t = Tuning(kind="cents", steps=steps, reference_hz=440.0, tonic_hz=220.0)
    melody = next(tr for tr in yaman_ir.tracks if tr.id == "melody")
    ji = [float(r) for r in JI_5LIMIT_SVARA_RATIOS]
    events = []
    for e in melody.events:
        ratio = e.freq / 220.0
        octave = math.floor(math.log2(ratio) + 1e-9)
        k = min(range(12), key=lambda i: abs(ji[i] * 2**octave - ratio))
        events.append(e.model_copy(update={"freq": degree_frequency(octave * 12 + k, t, 220.0)}))
    tracks = [
        tr.model_copy(update={"events": events}) if tr.id == "melody" else tr
        for tr in yaman_ir.tracks
    ]
    ir = yaman_ir.model_copy(update={"tuning": t, "tracks": tracks})
    rep = raga_grammar_from_track(ir, "melody", "yaman", tolerance_cents=1.0)
    assert rep["off_grid"] == [] and rep["conforms"]
    assert rep["svaras"] == raga_grammar_from_track(yaman_ir, "melody", "yaman")["svaras"]


@pytest.mark.parametrize("bad", [[0, 2.5], [0, math.nan], [0, "R"], [True]])
def test_check_raga_sequence_rejects_non_integral_svaras(bad: list[object]) -> None:
    with pytest.raises(TheoryError):
        check_raga_sequence(bad, "yaman")  # type: ignore[arg-type]


def test_check_raga_sequence_accepts_integral_numbers() -> None:
    seq: list[object] = [-1, 2.0, Fraction(4)]
    assert check_raga_sequence(seq, "yaman").conforms  # type: ignore[arg-type]

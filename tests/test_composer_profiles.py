"""Built-in Machaut and Bach profiles and the derived chorale statistics (issue #17).

No network and no music21: the statistics script runs on a synthetic fixture only; the
committed corpus numbers are checked for consistency with the profile claims.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
from collections import Counter
from pathlib import Path
from types import ModuleType

import pytest

from musicascript.ir.models import (
    DeviceDef,
    MusicIR,
    NoteEvent,
    Provenance,
    TempoSegment,
    Track,
    Tuning,
)
from musicascript.knowledge import load_catalog
from musicascript.knowledge.bindings import ANALYSIS_TOOLS, known_algorithms, rule_index
from musicascript.knowledge.chorale_stats import (
    VOICES,
    CorpusNote,
    CorpusPiece,
    classify_cadence,
    compute_stats,
    piece_to_ir,
    roman_base,
)
from musicascript.knowledge.loader import RECORD_ONLY_ESTABLISHED_WARNING, builtin_pack_dir
from musicascript.theory import (
    COMMON_PRACTICE_STYLES,
    MEDIEVAL_STYLES,
    RulesetScopeError,
    analyze_harmony,
    get_ruleset,
    isorhythm_from_track,
    modes,
    rhythm,
    validate,
)
from musicascript.theory.view import midi_name

ROOT = Path(__file__).resolve().parents[1]
PROFILES = builtin_pack_dir() / "profiles"
DERIVED = builtin_pack_dir() / "derived" / "bach-chorales-music21.json"
SCRIPT = ROOT / "scripts" / "knowledge" / "derive_bach_chorale_stats.py"
FIXTURE = ROOT / "tests" / "fixtures" / "knowledge" / "chorales" / "synthetic-chorales.json"

MACHAUT = ("composer.machaut", "composer.machaut.motets", "composer.machaut.messe")
BACH = ("composer.bach", "composer.bach.chorales", "composer.bach.fugue")

# #255 warnings on established record-only claims in the built-in pack: 9 Machaut, 2 Machaut
# motets, 3 Bach, 4 Bach fugue, 1 Bach chorales. Update when a claim's sources change.
BUILTIN_RECORD_ONLY_ESTABLISHED = 19


@pytest.fixture(scope="module")
def catalog():  # type: ignore[no-untyped-def]
    return load_catalog(plugins=False)


def stats() -> dict:  # type: ignore[type-arg]
    return json.loads(DERIVED.read_text(encoding="utf-8"))


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("derive_bach_chorale_stats", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ schema + sources
def test_profiles_validate_without_errors_or_warnings(catalog) -> None:  # type: ignore[no-untyped-def]
    # the only accepted issues are the #255 warnings on established record-only claims
    other = [i for i in catalog.issues if RECORD_ONLY_ESTABLISHED_WARNING not in i.message]
    assert other == [], [i.format() for i in other]
    warned = [i for i in catalog.issues if RECORD_ONLY_ESTABLISHED_WARNING in i.message]
    assert all(i.level == "warning" for i in warned), [i.format() for i in warned]
    assert len(warned) == BUILTIN_RECORD_ONLY_ESTABLISHED, [i.format() for i in warned]
    per_file = Counter(Path(i.file).stem for i in warned)
    assert per_file == {
        "composer.machaut": 9,
        "composer.machaut.motets": 2,
        "composer.bach": 3,
        "composer.bach.fugue": 4,
        "composer.bach.chorales": 1,
    }
    assert set(MACHAUT + BACH) <= set(catalog.profiles)


def test_work_groups_point_to_their_composer(catalog) -> None:  # type: ignore[no-untyped-def]
    for pid in MACHAUT[1:]:
        p = catalog.profiles[pid].profile
        assert p.kind == "work-group" and p.parent == "composer.machaut"
    for pid in BACH[1:]:
        p = catalog.profiles[pid].profile
        assert p.kind == "work-group" and p.parent == "composer.bach"


def test_every_claim_cites_a_real_registered_source(catalog) -> None:  # type: ignore[no-untyped-def]
    for pid in MACHAUT + BACH:
        prof = catalog.profiles[pid].profile
        assert prof.claims(), pid
        assert prof.limitations, pid
        for dim, claim in prof.claims():
            assert claim.sources, (pid, dim, claim.id)
            for c in claim.sources:
                src = catalog.sources[c.id]
                assert src.type != "synthetic-test"
                assert src.license and src.retrieved
                assert src.publisher or src.url


def test_profiles_state_supported_features_and_limitations(catalog) -> None:  # type: ignore[no-untyped-def]
    for pid in ("composer.machaut", "composer.bach.chorales", "composer.bach.fugue"):
        text = " ".join(catalog.profiles[pid].profile.limitations)
        assert "Supported features" in text, pid


# ------------------------------------------------------------------ bindings
def test_bindings_resolve_to_existing_rules_and_tools(catalog) -> None:  # type: ignore[no-untyped-def]
    rules = rule_index()
    for pid in MACHAUT + BACH:
        for _, claim in catalog.profiles[pid].profile.claims():
            for b in claim.rules:
                assert b.rule in rules, b.rule
            for a in claim.algorithms:
                assert a.status == "implemented", a.id
                assert a.id in ANALYSIS_TOOLS and a.id in known_algorithms()


def test_analysis_tool_table_names_real_functions() -> None:
    assert ANALYSIS_TOOLS["theory.posttonal.isorhythm_from_track"].func is isorhythm_from_track
    assert ANALYSIS_TOOLS["theory.rhythm.detect_isorhythm"].func is rhythm.detect_isorhythm
    assert ANALYSIS_TOOLS["theory.modes.diatonic_mode"].func is modes.diatonic_mode
    assert ANALYSIS_TOOLS["theory.harmony.analyze_harmony"].func is analyze_harmony
    for tool_id, tool in ANALYSIS_TOOLS.items():
        assert tool_id.startswith("theory.") and callable(tool.func)
    assert ANALYSIS_TOOLS["theory.posttonal.isorhythm_from_track"].styles == MEDIEVAL_STYLES
    assert ANALYSIS_TOOLS["theory.harmony.analyze_harmony"].styles == COMMON_PRACTICE_STYLES


def test_machaut_binds_isorhythm_and_modes_bach_binds_chorale_rules(catalog) -> None:  # type: ignore[no-untyped-def]
    def bound(pids: tuple[str, ...]) -> tuple[set[str], set[str]]:
        rs: set[str] = set()
        al: set[str] = set()
        for pid in pids:
            for _, c in catalog.profiles[pid].profile.claims():
                rs |= {b.rule for b in c.rules}
                al |= {a.id for a in c.algorithms}
        return rs, al

    m_rules, m_algos = bound(MACHAUT)
    assert {"theory.posttonal.isorhythm_from_track", "theory.modes.diatonic_mode"} <= m_algos
    b_rules, b_algos = bound(BACH)
    chorale = {r.id for r in get_ruleset("common_practice.chorale").rules}
    assert chorale <= b_rules
    assert "theory.harmony.analyze_harmony" in b_algos


# ------------------------------------------------------------------ scope (Machaut)
def test_machaut_scope_is_medieval_and_never_common_practice(catalog) -> None:  # type: ignore[no-untyped-def]
    rules = rule_index()
    for pid in MACHAUT:
        prof = catalog.profiles[pid].profile
        styles = set(prof.scope.styles)
        assert styles and styles <= MEDIEVAL_STYLES
        assert not styles & COMMON_PRACTICE_STYLES
        for _, claim in prof.claims():
            for b in claim.rules:
                rs = rules[b.rule].ruleset
                assert not b.rule.startswith("common_practice.")
                assert rs.styles is None or styles <= rs.styles
            for a in claim.algorithms:
                tool = ANALYSIS_TOOLS[a.id]
                assert tool.styles is None or styles <= tool.styles


def _with_binding(tmp_path: Path, binding: str) -> Path:
    pack = tmp_path / "pack"
    (pack / "profiles").mkdir(parents=True)
    shutil.copy(builtin_pack_dir() / "sources.yaml", pack / "sources.yaml")
    text = (PROFILES / "composer.machaut.yaml").read_text(encoding="utf-8")
    text = text.replace("id: composer.machaut\n", "id: test.machaut-copy\n", 1)
    anchor = "      sources: [{id: SRC-FULLER-1992}]\n      status: established\n"
    assert anchor in text
    text = text.replace(anchor, anchor + binding, 1)
    (pack / "profiles" / "m.yaml").write_text(text, encoding="utf-8")
    return pack


@pytest.mark.parametrize(
    "binding",
    [
        "      rules: [{rule: common_practice.chorale.parallel_fifths, kind: hard}]\n",
        "      rules: [{rule: common_practice.basic.parallel_octaves, kind: hard}]\n",
        "      algorithms: [{id: theory.harmony.analyze_harmony, status: implemented}]\n",
    ],
)
def test_loader_rejects_common_practice_bindings_in_machaut_scope(
    tmp_path: Path, binding: str
) -> None:
    pack = _with_binding(tmp_path, binding)
    # the copied source registry duplicates the built-in one: load only the copy
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    msgs = [i.message for i in cat.errors]
    assert any("scoped to" in m for m in msgs), msgs


def _medieval_ir(style: str = "ars_nova") -> MusicIR:
    # tenor with talea (2, 1, 3) and a 4-note color, as in an isorhythmic tenor
    durs = [2, 1, 3] * 3
    pitches = [50, 53, 55, 57] * 3
    t, events = 0.0, []
    for d, p in zip(durs, pitches, strict=False):
        events.append(NoteEvent(start=t, dur=float(d), freq=440.0 * 2 ** ((p - 69) / 12)))
        t += d
    upper = [NoteEvent(start=float(i), dur=1.0, freq=440.0) for i in range(int(t))]
    return MusicIR(
        title="synthetic medieval",
        duration=t + 1,
        tempo=[TempoSegment(start_beat=0, start_time=0, bpm=60, bpm_end=60)],
        tuning=Tuning(kind="edo", reference_hz=440.0, divisions=12),
        instruments=[DeviceDef(id="v", kind="synth.sine")],
        tracks=[
            Track(id="motetus", instrument="v", events=upper),
            Track(id="tenor", instrument="v", events=events),
        ],
        meta={"style": style, "key": "D minor"},
        provenance=Provenance(compiler="test", source_sha256=""),
    )


def test_machaut_style_piece_refuses_common_practice_but_runs_isorhythm(catalog) -> None:  # type: ignore[no-untyped-def]
    for style in catalog.profiles["composer.machaut"].profile.scope.styles:
        ir = _medieval_ir(style)
        for rs in ("common_practice.chorale", "common_practice.basic"):
            with pytest.raises(RulesetScopeError):
                validate(ir, rs)
        with pytest.raises(RulesetScopeError):
            analyze_harmony(ir)
        rep = isorhythm_from_track(ir, "tenor")
        assert rep["isorhythmic"] and rep["talea"] == ["2", "1", "3"] and rep["color_period"] == 4


def test_bach_chorale_scope_accepts_chorale_ruleset(catalog) -> None:  # type: ignore[no-untyped-def]
    prof = catalog.profiles["composer.bach.chorales"].profile
    assert prof.scope.tunings == ["edo12"] and set(prof.scope.styles) <= COMMON_PRACTICE_STYLES
    with pytest.raises(RulesetScopeError):
        isorhythm_from_track(_medieval_ir("baroque"), "tenor")


# ------------------------------------------------------------------ derived statistics
def test_derived_file_is_aggregate_only_and_pinned(catalog) -> None:  # type: ignore[no-untyped-def]
    doc = stats()
    inp = doc["input"]
    assert inp["source"] == "SRC-MUSIC21-CORPUS"
    assert catalog.sources["SRC-MUSIC21-CORPUS"].stored_in_repo == "derived-data-only"
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f'"music21=={inp["music21_version"]}"' in pyproject
    assert re.fullmatch(r"[0-9a-f]{64}", inp["files_sha256"])
    assert inp["included"] == doc["stats"]["corpus"]["pieces"] == 364
    assert inp["files_considered"] == inp["included"] + sum(inp["excluded"].values())
    assert "--out" in doc["generator"]["command"]
    text = DERIVED.read_text(encoding="utf-8")
    assert '"onset"' not in text and '"voices"' not in text  # no note-level data
    assert len(text) < 30_000


def test_profile_numbers_match_derived_statistics(catalog) -> None:  # type: ignore[no-untyped-def]
    s = stats()["stats"]
    claims = {
        c.id: " ".join(c.statement.split())
        for _, c in catalog.profiles["composer.bach.chorales"].profile.claims()
    }
    v = s["chorale_ruleset"]["violations"]
    p = s["chorale_ruleset"]["pieces_with_violation"]
    rate = s["chorale_ruleset"]["violations_per_1000_slice_transitions"]
    cp = "common_practice.chorale."
    par = claims["parallels-rare"]
    assert f"{v[cp + 'parallel_fifths']} parallel fifths" in par
    assert f"{v[cp + 'parallel_octaves']} parallel octaves" in par
    assert f"{s['corpus']['slice_transitions']:,} slice transitions" in par
    assert (
        f"({rate[cp + 'parallel_fifths']} and {round(rate[cp + 'parallel_octaves'], 2)} per 1000)"
        in par
    )
    assert f"in {p[cp + 'parallel_fifths']} and {p[cp + 'parallel_octaves']} of 364" in par
    soft = claims["soft-conventions-measured"]
    for rule, shown in (
        ("overlap", 1),
        ("voice_crossing", 1),
        ("spacing", 1),
        ("leading_tone", 1),
        ("contrary_parallels", 1),
    ):
        assert f"{round(rate[cp + rule], shown)}" in soft, rule
    assert f"{p[cp + 'voice_range']} of 364 pieces" in soft
    mel = s["melodic_intervals"]
    m = claims["interval-profile"]

    def pct(n: int, total: int) -> str:  # from exact counts (no double rounding)
        return f"{n / total * 100:.1f}%"

    def shares(voice: str) -> tuple[str, str, str]:
        hist, total = mel[voice]["histogram_abs_semitones"], mel[voice]["total"]
        steps, rep = hist["1"] + hist["2"], hist["0"]
        return pct(steps, total), pct(total - steps - rep, total), pct(rep, total)

    st, lp, rp = shares("soprano")
    assert f"soprano {st} steps (1-2), {lp} leaps of 3 or more, {rp} repeated pitches" in m
    st, lp, rp = shares("bass")
    assert f"bass {st} steps, {lp} leaps, {rp} repeats" in m
    st, lp, _ = shares("all_voices")
    assert f"all voices {st} steps, {lp} leaps" in m
    r = s["voice_ranges"]
    rng = claims["voice-ranges"]
    for voice in VOICES:
        assert f"{voice} {r[voice]['lowest']}-{r[voice]['highest']}" in rng
    medians = ", ".join(midi_name(r[voice]["median_midi"]) for voice in VOICES)
    assert f"medians {medians}." in rng
    assert r["soprano"]["pieces_at_lowest"] == ["bwv254"]
    assert "soprano low A3 occurs in one piece only (bwv254)" in rng
    assert r["alto"]["pieces_at_lowest"] == ["bwv248.5", "bwv254"]
    assert "alto low F3 in two (bwv248.5, bwv254)" in rng
    h = s["harmony"]
    harm = claims["chord-vocabulary"]
    assert f"{h['labelled_slices']:,} labelled" in harm
    assert f"{h['unlabelled_slices']:,} further slices" in harm
    q, lab = h["quality_counts"], h["labelled_slices"]
    assert f"major triads {pct(q['major'], lab)}" in harm
    assert f"minor triads {pct(q['minor'], lab)}" in harm
    assert f"dominant sevenths {pct(q['dominant7'], lab)}" in harm
    assert f"minor sevenths {pct(q['minor7'], lab)}" in harm
    assert f"diminished triads {pct(q['diminished'], lab)}" in harm
    top = {e["roman"]: e["count"] for e in h["top_30_roman_numerals"]}
    assert f"V {pct(top['V'], lab)}, I {pct(top['I'], lab)}, i {pct(top['i'], lab)}" in harm
    c = s["cadences_at_soprano_fermatas"]
    cad = claims["cadences-at-fermatas"]
    assert f"{c['total']:,}" in cad
    for kind in ("authentic", "half", "plagal", "deceptive", "other"):
        assert f"{kind} {c['counts'][kind]}" in cad, kind
    for kind in ("authentic", "half", "other"):
        n = c["counts"][kind]
        assert f"{kind} {n} ({n / c['total'] * 100:.1f}%" in cad, kind


# ------------------------------------------------------------------ script on a fixture
def test_cadence_classification() -> None:
    assert roman_base("V65") == "V" and roman_base("vii°7") == "vii°"
    assert classify_cadence("V7", "I") == "authentic"
    assert classify_cadence("vii°6", "i") == "authentic"
    assert classify_cadence("viiø65", "I") == "authentic"
    assert classify_cadence("vii°7", "i") == "authentic"
    assert classify_cadence("IV", "I") == "plagal"
    assert classify_cadence("I6", "V") == "half"
    assert classify_cadence("V", "vi") == "deceptive"
    assert classify_cadence("V/V", "V") == "half"
    assert classify_cadence("I", "V7/IV") == "other"
    assert classify_cadence(None, None) == "other"


def test_corpus_piece_validation() -> None:
    n = (CorpusNote(0, 1, 60),)
    with pytest.raises(ValueError, match="voices"):
        CorpusPiece("x", "C major", (n, n, n))
    with pytest.raises(ValueError, match="empty"):
        CorpusPiece("x", "C major", (n, n, n, ()))
    ir = piece_to_ir(CorpusPiece("x", "C major", (n, n, n, n)))
    assert [t.id for t in ir.tracks] == list(VOICES) and ir.meta["style"] == "baroque"


def test_compute_stats_on_empty_input() -> None:
    s = compute_stats([])
    assert s["corpus"]["pieces"] == 0
    assert all(
        x is None for x in s["chorale_ruleset"]["violations_per_1000_slice_transitions"].values()
    )


def test_script_on_synthetic_fixture(tmp_path: Path) -> None:
    before = set(sys.modules)
    mod = load_script()
    out = tmp_path / "stats.json"
    assert mod.main(["--pieces-json", str(FIXTURE), "--out", str(out)]) == 0
    assert not any(m == "music21" or m.startswith("music21.") for m in set(sys.modules) - before)
    s = json.loads(out.read_text(encoding="utf-8"))["stats"]
    assert s["corpus"] == {"pieces": 2, "notes": 24, "onset_slices": 6, "slice_transitions": 4}
    cp = "common_practice.chorale."
    assert s["chorale_ruleset"]["violations"][cp + "parallel_fifths"] == 1
    assert s["chorale_ruleset"]["violations"][cp + "parallel_octaves"] == 1
    assert sum(s["chorale_ruleset"]["violations"].values()) == 2
    assert s["chorale_ruleset"]["pieces_with_violation"][cp + "parallel_fifths"] == 1
    assert s["cadences_at_soprano_fermatas"]["counts"] == {
        "authentic": 1,
        "plagal": 0,
        "half": 0,
        "deceptive": 0,
        "other": 1,
    }
    assert s["harmony"]["quality_counts"] == {"major": 5, "minor": 1}
    top = {r["roman"]: r["count"] for r in s["harmony"]["top_30_roman_numerals"]}
    assert top == {"I": 3, "IV": 1, "V": 1, "ii": 1}
    sop = s["melodic_intervals"]["soprano"]
    assert sop["histogram_abs_semitones"]["0"] == 1 and sop["histogram_abs_semitones"]["1"] == 2
    assert sop["histogram_abs_semitones"]["2"] == 1 and sop["share_steps_1_2"] == 0.75
    assert s["voice_ranges"]["bass"] == {
        "pieces_at_highest": ["synthetic-clean"],
        "pieces_at_lowest": ["synthetic-clean"],
        "lowest": "G2",
        "highest": "F3",
        "lowest_midi": 43,
        "highest_midi": 53,
        "median_midi": 48,
    }
    # reproducible: --check accepts the file it just wrote and rejects a modified one
    assert mod.main(["--pieces-json", str(FIXTURE), "--out", str(out), "--check"]) == 0
    out.write_text(out.read_text(encoding="utf-8").replace('"pieces": 2', '"pieces": 3'))
    assert mod.main(["--pieces-json", str(FIXTURE), "--out", str(out), "--check"]) == 1

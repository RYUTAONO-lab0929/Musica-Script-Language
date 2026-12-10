"""Stockhausen, Takemitsu and late-Sakamoto profiles, their tool bindings and examples (#18).

No network, no audio files: the profiles are loaded from the built-in pack, bindings are
checked against the theory engine, and the three examples are compiled (not rendered) and
checked with the bound tools.
"""

from __future__ import annotations

import itertools
import math
import shutil
from pathlib import Path

import pytest

from musicascript.knowledge import load_catalog
from musicascript.knowledge.bindings import ANALYSIS_TOOLS, known_algorithms, rule_index
from musicascript.knowledge.loader import RECORD_ONLY_ESTABLISHED_WARNING, builtin_pack_dir
from musicascript.lang.compiler import compile_source
from musicascript.theory import (
    COMMON_PRACTICE_STYLES,
    HINDUSTANI_STYLES,
    MEDIEVAL_STYLES,
    SERIAL_STYLES,
    OffGridError,
    RulesetScopeError,
    analyze_harmony,
    forte_number,
    interval_class_vector,
    modes,
    normal_form,
    pitch_classes,
    prime_form,
    serial,
    validate,
)

ROOT = Path(__file__).resolve().parents[1]
PROFILES = builtin_pack_dir() / "profiles"
EXAMPLES = ROOT / "examples"

STOCKHAUSEN = (
    "composer.stockhausen",
    "composer.stockhausen.serial",
    "composer.stockhausen.space-and-moment",
)
NEW = (*STOCKHAUSEN, "composer.takemitsu", "composer.sakamoto")
OCT = [frozenset((k + i) % 12 for i in (0, 1, 3, 4, 6, 7, 9, 10)) for k in range(3)]
WT = [frozenset(range(k, 12, 2)) for k in range(2)]

# #255 warnings on established record-only claims in the built-in pack: 9 Machaut, 2 Machaut
# motets, 3 Bach, 4 Bach fugue, 1 Bach chorales. Update when a claim's sources change.
BUILTIN_RECORD_ONLY_ESTABLISHED = 19


@pytest.fixture(scope="module")
def catalog():  # type: ignore[no-untyped-def]
    return load_catalog(plugins=False)


def _bound(catalog, pid: str) -> tuple[set[str], set[str]]:  # type: ignore[no-untyped-def]
    rules: set[str] = set()
    algos: set[str] = set()
    for _, c in catalog.profiles[pid].profile.claims():
        rules |= {b.rule for b in c.rules}
        algos |= {a.id for a in c.algorithms}
    return rules, algos


# ------------------------------------------------------------------ profiles + sources
def test_profiles_load_without_issues(catalog) -> None:  # type: ignore[no-untyped-def]
    # the only accepted issues are the #255 warnings on established record-only claims
    other = [i for i in catalog.issues if RECORD_ONLY_ESTABLISHED_WARNING not in i.message]
    assert other == [], [i.format() for i in other]
    warned = [i for i in catalog.issues if RECORD_ONLY_ESTABLISHED_WARNING in i.message]
    assert all(i.level == "warning" for i in warned), [i.format() for i in warned]
    assert len(warned) == BUILTIN_RECORD_ONLY_ESTABLISHED, [i.format() for i in warned]
    assert not [i for i in warned if any(pid in i.file for pid in NEW)]
    assert set(NEW) <= set(catalog.profiles)
    for pid in STOCKHAUSEN[1:]:
        p = catalog.profiles[pid].profile
        assert p.kind == "work-group" and p.parent == "composer.stockhausen"


def test_every_claim_cites_a_registered_real_source(catalog) -> None:  # type: ignore[no-untyped-def]
    for pid in NEW:
        prof = catalog.profiles[pid].profile
        assert prof.claims() and prof.limitations, pid
        assert any("Supported features" in t for t in prof.limitations), pid
        for dim, claim in prof.claims():
            assert claim.sources, (pid, dim, claim.id)
            for c in claim.sources:
                src = catalog.sources[c.id]
                assert src.type != "synthetic-test"
                assert src.license and str(src.retrieved) == "2026-12-09"
                assert src.publisher or src.url


def test_sources_note_what_was_actually_read(catalog) -> None:  # type: ignore[no-untyped-def]
    cited = {
        c.id for pid in NEW for _, cl in catalog.profiles[pid].profile.claims() for c in cl.sources
    }
    for sid in cited:
        notes = (catalog.sources[sid].notes or "").lower()
        assert "read" in notes or "record" in notes or "not consulted" in notes, sid


def test_record_only_sources_carry_no_page_locators(catalog) -> None:  # type: ignore[no-untyped-def]
    # pages may only be cited from texts that were read (Hasegawa's author PDF)
    record_only = {
        "SRC-STOCKHAUSEN-TEXTE1-1963",
        "SRC-MACONIE-2005",
        "SRC-KRAMER-1978",
        "SRC-TAKEMITSU-1995",
        "SRC-BURT-2001",
        "SRC-KOOZIN-1991",
        "SRC-MIVAL-2012",
    }
    for pid in NEW:
        for _, claim in catalog.profiles[pid].profile.claims():
            for c in claim.sources:
                if c.id in record_only and c.locator:
                    assert "p." not in c.locator and "pp." not in c.locator, (pid, c)


def test_contested_and_low_confidence_claims_exist_where_evidence_is_thin(catalog) -> None:  # type: ignore[no-untyped-def]
    tak = dict((c.id, c) for _, c in catalog.profiles["composer.takemitsu"].profile.claims())
    assert tak["japanese-or-intercultural"].status == "contested"
    assert tak["late-tonal-turn"].confidence == "low"
    sak = dict((c.id, c) for _, c in catalog.profiles["composer.sakamoto"].profile.claims())
    assert "critic" in (sak["twelve-piano-and-synth"].notes or "").lower()


# ------------------------------------------------------------------ bindings + scope
def test_new_tools_name_real_functions_with_scopes() -> None:
    assert ANALYSIS_TOOLS["theory.pcset.prime_form"].func is prime_form
    assert ANALYSIS_TOOLS["theory.pcset.normal_form"].func is normal_form
    assert ANALYSIS_TOOLS["theory.pcset.interval_class_vector"].func is interval_class_vector
    assert ANALYSIS_TOOLS["theory.pcset.forte_number"].func is forte_number
    assert ANALYSIS_TOOLS["theory.posttonal.pitch_classes"].func is pitch_classes
    assert ANALYSIS_TOOLS["theory.modes.scale_edo"].func == modes.Scale.edo
    assert ANALYSIS_TOOLS["theory.serial.row_forms"].func is serial.row_forms
    assert ANALYSIS_TOOLS["theory.posttonal.pitch_classes"].tunings == frozenset({"edo12"})
    for tid in ("row_forms", "row_matrix", "identify_row_form"):
        assert ANALYSIS_TOOLS[f"theory.serial.{tid}"].styles == SERIAL_STYLES
    for tid in ("prime_form", "normal_form", "interval_class_vector", "forte_number"):
        t = ANALYSIS_TOOLS[f"theory.pcset.{tid}"]
        assert t.styles is None and t.tunings is None


def test_scopes_exclude_common_practice_and_other_traditions(catalog) -> None:  # type: ignore[no-untyped-def]
    rules = rule_index()
    others = COMMON_PRACTICE_STYLES | MEDIEVAL_STYLES | HINDUSTANI_STYLES
    for pid in NEW:
        prof = catalog.profiles[pid].profile
        styles = set(prof.scope.styles)
        assert styles and not styles & others, pid
        r, a = _bound(catalog, pid)
        assert not any(x.startswith("common_practice.") for x in r)
        assert not any(x.startswith("theory.harmony.") for x in a)
        for x in r:
            rs = rules[x].ruleset
            assert rs.styles is None or styles <= rs.styles
        for x in a:
            assert x in known_algorithms()
            tool = ANALYSIS_TOOLS[x]
            assert tool.styles is None or styles <= tool.styles


def test_expected_bindings(catalog) -> None:  # type: ignore[no-untyped-def]
    _, ser = _bound(catalog, "composer.stockhausen.serial")
    assert {"theory.serial.row_forms", "theory.pcset.prime_form"} <= ser
    assert (
        set(catalog.profiles["composer.stockhausen.serial"].profile.scope.styles) <= SERIAL_STYLES
    )
    _, tak = _bound(catalog, "composer.takemitsu")
    assert {"theory.modes.scale_edo", "theory.pcset.forte_number"} <= tak
    assert not any(a.startswith("theory.serial.") for a in tak)
    for pid in ("composer.stockhausen.space-and-moment", "composer.sakamoto"):
        r, a = _bound(catalog, pid)
        assert not r and not a, pid
        assert catalog.profiles[pid].profile.scope.tunings == []


def _pack_with(tmp_path: Path, profile: str, anchor: str, binding: str) -> Path:
    pack = tmp_path / "pack"
    (pack / "profiles").mkdir(parents=True)
    shutil.copy(builtin_pack_dir() / "sources.yaml", pack / "sources.yaml")
    text = (PROFILES / f"{profile}.yaml").read_text(encoding="utf-8")
    pid = text.split("\nid: ", 1)[1].split("\n", 1)[0]
    text = text.replace(f"\nid: {pid}\n", f"\nid: test.{pid.replace('.', '-')}\n", 1)
    text = text.replace("\nparent: composer.stockhausen\n", "\n", 1)
    assert anchor in text, anchor
    text = text.replace(anchor, anchor + binding, 1)
    (pack / "profiles" / "p.yaml").write_text(text, encoding="utf-8")
    return pack


_TAK_ANCHOR = "      status: contested\n      confidence: medium\n"
_SAK_ANCHOR = "      sources: [{id: SRC-STOCKHAUSEN-WORKS-BROCHURE}, {id: SRC-ZHDK-KONTAKTE}]\n"


@pytest.mark.parametrize(
    ("profile", "anchor", "binding"),
    [
        # common-practice rules / tools refused for post-tonal profiles
        (
            "composer.takemitsu",
            _TAK_ANCHOR,
            "      rules: [{rule: common_practice.basic.parallel_fifths, kind: hard}]\n",
        ),
        (
            "composer.takemitsu",
            _TAK_ANCHOR,
            "      algorithms: [{id: theory.harmony.analyze_harmony, status: implemented}]\n",
        ),
        # serial tools refused outside serial styles
        (
            "composer.takemitsu",
            _TAK_ANCHOR,
            "      algorithms: [{id: theory.serial.row_forms, status: implemented}]\n",
        ),
        # 12-EDO tool refused where no tuning is declared
        (
            "composer.stockhausen.space-and-moment",
            _SAK_ANCHOR,
            "      algorithms: [{id: theory.posttonal.pitch_classes, status: implemented}]\n",
        ),
    ],
)
def test_loader_rejects_out_of_scope_bindings(
    tmp_path: Path, profile: str, anchor: str, binding: str
) -> None:
    pack = _pack_with(tmp_path, profile, anchor, binding)
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    msgs = [i.message for i in cat.errors]
    assert any("scoped to" in m for m in msgs), msgs


def test_loader_rejects_serial_tools_in_common_practice_profile(tmp_path: Path) -> None:
    # vice versa: a Bach chorale profile cannot bind the serial row tools
    pack = tmp_path / "pack"
    (pack / "profiles").mkdir(parents=True)
    shutil.copy(builtin_pack_dir() / "sources.yaml", pack / "sources.yaml")
    text = (PROFILES / "composer.bach.chorales.yaml").read_text(encoding="utf-8")
    text = text.replace("\nid: composer.bach.chorales\n", "\nid: test.chorales-copy\n", 1)
    text = text.replace("\nparent: composer.bach\n", "\n", 1)
    anchor = "      algorithms:\n"
    assert anchor in text
    text = text.replace(
        anchor, anchor + "        - {id: theory.serial.row_matrix, status: implemented}\n", 1
    )
    (pack / "profiles" / "c.yaml").write_text(text, encoding="utf-8")
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    msgs = [i.message for i in cat.errors]
    assert any("theory.serial.row_matrix" in m and "scoped to" in m for m in msgs), msgs


# ------------------------------------------------------------------ claims checkable by tools
def test_sea_motive_is_set_class_016() -> None:
    # E-flat, E, A
    assert prime_form([3, 4, 9]) == (0, 1, 6)
    assert forte_number([3, 4, 9]) == "3-5"


def test_026_is_the_only_trichord_class_in_both_octatonic_and_whole_tone() -> None:
    def classes(coll: frozenset[int]) -> set[tuple[int, ...]]:
        return {prime_form(c) for c in itertools.combinations(sorted(coll), 3)}

    common = set.intersection(*(classes(c) for c in OCT)) & set.intersection(
        *(classes(c) for c in WT)
    )
    assert common == {(0, 2, 6)}

    # as Tn-types (no inversional equivalence) the pair is (026) and (046)
    def tn_type(t: tuple[int, ...]) -> tuple[int, ...]:
        nf = normal_form(t)
        return tuple((x - nf[0]) % 12 for x in nf)

    tn = {
        tn_type(t)
        for coll in (*OCT, *WT)
        for t in itertools.combinations(sorted(coll), 3)
        if prime_form(t) == (0, 2, 6)
    }
    assert tn == {(0, 2, 6), (0, 4, 6)}


def test_octatonic_as_edo_scale() -> None:
    s = modes.Scale.edo(12, sorted(OCT[1]))
    assert len(s) == 8 and s.degrees == (0, 1, 3, 4, 6, 7, 9, 10)


# ------------------------------------------------------------------ examples
def _ir(name: str):  # type: ignore[no-untyped-def]
    ir, diags = compile_source((EXAMPLES / name).read_text(encoding="utf-8"))
    assert not [d for d in diags if d.severity == "error"]
    return ir


def test_stockhausen_example_states_complete_row_forms_in_space() -> None:
    ir = _ir("stockhausen_principles.msc")
    assert ir.meta["style"] == "serial"
    rep = validate(ir, "serial.twelve_tone")
    assert rep["passed"] and not rep["violations"], rep["violations"]
    with pytest.raises(RulesetScopeError):
        validate(ir, "common_practice.basic")
    with pytest.raises(RulesetScopeError):
        analyze_harmony(ir)
    row = [int(x) for x in ir.meta["row"]]  # type: ignore[union-attr]
    forms = serial.row_forms(row)
    for tid in ("group_front", "group_left", "group_right"):
        pcs = pitch_classes(ir, tid)
        assert serial.identify_row_form(pcs[:12], row), tid
        assert len(pcs) % 12 == 0 and all(
            tuple(pcs[i : i + 12]) in forms.values() for i in range(0, len(pcs), 12)
        )
    assert ir.speakers is not None and len(ir.speakers.speakers) == 8


def test_takemitsu_example_stays_in_octatonic_collections() -> None:
    ir = _ir("takemitsu_principles.msc")
    with pytest.raises(RulesetScopeError):
        validate(ir, "common_practice.basic")
    with pytest.raises(RulesetScopeError):
        validate(ir, "serial.twelve_tone")
    for tid in ("line", "harmony"):
        notes = [e for e in next(t for t in ir.tracks if t.id == tid).events if hasattr(e, "freq")]
        # each phrase (notes within 7 s of the phrase's first onset) uses one collection
        phrases: list[list[float]] = []
        for e in sorted(notes, key=lambda e: e.start):
            if not phrases or e.start - phrases[-1][0] > 7:
                phrases.append([e.start])
            phrases[-1].append(e.freq)
        for ph in phrases:
            pcs = {(round(12 * math.log2(f / 440.0)) + 9) % 12 for f in ph[1:]}  # C = 0
            assert any(pcs <= o for o in OCT), (tid, ph[0], sorted(pcs))
    line = pitch_classes(ir, "line")
    for i in range(0, len(line), 3):
        assert prime_form(line[i : i + 3]) == (0, 1, 6)


def test_takemitsu_example_has_written_silences() -> None:
    ir = _ir("takemitsu_principles.msc")
    spans = sorted((e.start, e.start + e.dur) for t in ir.tracks for e in t.events)
    gaps = []
    end = spans[0][1]
    for s, e in spans[1:]:
        if s > end:
            gaps.append(s - end)
        end = max(end, e)
    assert sum(g >= 4 for g in gaps) >= 2, gaps


def test_sakamoto_example_is_detuned_and_unsynchronised() -> None:
    ir = _ir("sakamoto_principles.msc")
    assert ir.tuning.kind == "edo"
    # every piano note is deliberately off the 12-EDO grid, so pitch-class tools refuse it
    for tid in ("piano_a", "piano_b", "piano_c"):
        with pytest.raises(OffGridError):
            pitch_classes(ir, tid)
    with pytest.raises(RulesetScopeError):
        validate(ir, "common_practice.basic")
    starts = {
        t.id: sorted({round(e.start, 6) for e in t.events})
        for t in ir.tracks
        if t.id.startswith("piano_")
    }
    # loop periods 4.1 / 5.3 / 6.7 s: no two loops restart together after the first bar
    a, b, c = (set(starts[k]) for k in ("piano_a", "piano_b", "piano_c"))
    assert not (a & b) and not (a & c) and not (b & c)
    last_note_end = max(
        e.start + e.dur for t in ir.tracks if t.id.startswith("piano_") for e in t.events
    )
    assert ir.duration - last_note_end >= 8  # the end is left to resonance

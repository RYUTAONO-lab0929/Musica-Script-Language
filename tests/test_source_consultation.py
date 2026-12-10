"""Issue #251: how much of each source was read (`consulted`) is machine-readable, and a claim
whose sources were all seen only as records cannot carry confidence `high`."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from musicascript.cli import main
from musicascript.knowledge import load_catalog
from musicascript.knowledge.loader import (
    RECORD_ONLY_ESTABLISHED_WARNING,
    builtin_pack_dir,
    read_yaml,
    record_only,
)
from musicascript.knowledge.models import locator_within

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "knowledge"

SOURCES = """format_version: "0.1.0"
sources:
  - id: TEST-0001
    type: synthetic-test
    title: Synthetic source read in full (not a real publication)
    license: synthetic test data
    retrieved: 2026-12-08
    consulted: full
  - id: TEST-0002
    type: synthetic-test
    title: Synthetic source seen as a record only (not a real publication)
    license: synthetic test data
    retrieved: 2026-12-08
    consulted: record-only
  - id: TEST-0003
    type: synthetic-test
    title: Synthetic source with no consultation statement (not a real publication)
    license: synthetic test data
    retrieved: 2026-12-08
  - id: TEST-0004
    type: synthetic-test
    title: Synthetic source of which section 2 was read (not a real publication)
    license: synthetic test data
    retrieved: 2026-12-08
    consulted: partial
    read_parts: ["§2"]
  - id: TEST-0005
    type: synthetic-test
    title: Synthetic source read in part, parts not recorded (not a real publication)
    license: synthetic test data
    retrieved: 2026-12-08
    consulted: partial
"""


def _profile(sources: str, confidence: str, status: str = "established") -> str:
    return f"""format_version: "0.1.0"
id: test.consulted
kind: culture
name: Synthetic consultation profile
dimensions:
  form:
    - id: c1
      statement: Fictional statement.
      sources: {sources}
      status: {status}
      confidence: {confidence}
limitations: [synthetic]
"""


def _pack(tmp_path: Path, sources: str, confidence: str, status: str = "established") -> Path:
    pack = tmp_path / "pack"
    (pack / "profiles").mkdir(parents=True, exist_ok=True)
    (pack / "sources.yaml").write_text(SOURCES, encoding="utf-8")
    (pack / "profiles" / "p.yaml").write_text(
        _profile(sources, confidence, status), encoding="utf-8"
    )
    return pack


def _errors(tmp_path: Path, sources: str, confidence: str) -> list[str]:
    cat = load_catalog(builtin=False, plugins=False, paths=[_pack(tmp_path, sources, confidence)])
    return [i.message for i in cat.errors]


def _warnings(tmp_path: Path, sources: str, status: str) -> list[str]:
    pack = _pack(tmp_path, sources, "medium", status)
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    assert cat.ok, [i.format() for i in cat.errors]
    return [i.message for i in cat.issues if i.level == "warning"]


@pytest.mark.parametrize(
    "sources",
    ["[{id: TEST-0002}]", "[{id: TEST-0003}]", "[{id: TEST-0002}, {id: TEST-0003}]"],
)
def test_high_confidence_needs_a_consulted_source(tmp_path: Path, sources: str) -> None:
    errs = _errors(tmp_path, sources, "high")
    assert any("confidence 'high' needs" in e for e in errs), errs


@pytest.mark.parametrize("confidence", ["medium", "low"])
def test_record_only_claims_may_be_medium_or_low(tmp_path: Path, confidence: str) -> None:
    assert _errors(tmp_path, "[{id: TEST-0002}, {id: TEST-0003}]", confidence) == []


def test_one_consulted_source_allows_high(tmp_path: Path) -> None:
    assert _errors(tmp_path, "[{id: TEST-0001}, {id: TEST-0002}]", "high") == []


# ------------------------------------------------------------- partial (#255)
@pytest.mark.parametrize(
    ("locator", "inside"),
    [
        ("§2", True),
        ("§2.5.9", True),
        ("§2.1, §2.4", True),
        ("§2; §2.3", True),
        ("§ 2.4", True),
        ("§20", False),  # §2 does not cover §20
        ("§1", False),
        ("§2.1, §3", False),  # every cited section must be inside what was read
        ("p. 12", False),  # cannot be checked against what was read
        # #259: ranges and mixed locators cannot be checked either, so they are record-only
        ("§2–3", False),
        ("§2-3", False),
        ("§2 – 3", False),
        ("§2.1–2.4", False),
        ("§§2-3", False),
        ("§§2.1, 2.2", False),
        ("ch. 3, §2.2", False),
        ("§2.2, p. 14", False),
        ("§2.4, Figs 2.4.1-2.4.2", False),
        ("§2.4, Table 1", False),
        ("§2,", False),
        ("", False),
        (None, False),
    ],
)
def test_locator_within_read_parts(locator: str | None, inside: bool) -> None:
    assert locator_within(locator, ["§2"]) is inside


@pytest.mark.parametrize(
    ("sources", "allowed"),
    [
        ('[{id: TEST-0004, locator: "§2.3"}]', True),
        ('[{id: TEST-0004, locator: "§3"}]', False),
        ('[{id: TEST-0004, locator: "§2.3, §3.1"}]', False),
        ("[{id: TEST-0004}]", False),  # no locator: cannot be checked
        ('[{id: TEST-0004, locator: "ch. 2"}]', False),  # no § section: cannot be checked
        ('[{id: TEST-0005, locator: "§1"}]', False),  # the parts read are not recorded
        ('[{id: TEST-0005, locator: "§1"}, {id: TEST-0001}]', True),
        # #259: a range or a mixed locator is record-only even when it starts inside §2
        ('[{id: TEST-0004, locator: "§2–3"}]', False),
        ('[{id: TEST-0004, locator: "§2-3"}]', False),
        ('[{id: TEST-0004, locator: "§§2-3"}]', False),
        ('[{id: TEST-0004, locator: "ch. 3, §2.2"}]', False),
        ('[{id: TEST-0004, locator: "§2.4, Figs 2.4.1-2.4.2"}]', False),
        ('[{id: TEST-0004, locator: "§2-3"}, {id: TEST-0001}]', True),
    ],
)
def test_partial_counts_only_inside_the_part_read(
    tmp_path: Path, sources: str, allowed: bool
) -> None:
    errs = _errors(tmp_path, sources, "high")
    assert (errs == []) is allowed, errs


@pytest.mark.parametrize("level", ["full", "record-only", "unknown"])
def test_read_parts_only_with_partial(tmp_path: Path, level: str) -> None:
    pack = _pack(tmp_path, "[]", "low")
    reg = pack / "sources.yaml"
    text = reg.read_text(encoding="utf-8")
    old = '    consulted: partial\n    read_parts: ["§2"]\n'
    assert old in text
    reg.write_text(
        text.replace(old, f'    consulted: {level}\n    read_parts: ["§2"]\n'), encoding="utf-8"
    )
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    assert any("read_parts is only for consulted: partial" in i.message for i in cat.errors)


# ------------------------------------------------- established + record-only (#255)
@pytest.mark.parametrize(
    "sources",
    [
        "[{id: TEST-0002}]",
        "[{id: TEST-0003}]",
        "[{id: TEST-0002}, {id: TEST-0003}]",
        '[{id: TEST-0004, locator: "§3"}]',
        '[{id: TEST-0005, locator: "§1"}]',
    ],
)
def test_established_record_only_claim_is_a_warning(tmp_path: Path, sources: str) -> None:
    warns = _warnings(tmp_path, sources, "established")
    assert len(warns) == 1 and RECORD_ONLY_ESTABLISHED_WARNING in warns[0], warns


@pytest.mark.parametrize("status", ["supported", "contested", "hypothesis"])
def test_other_statuses_on_record_only_sources_do_not_warn(tmp_path: Path, status: str) -> None:
    assert _warnings(tmp_path, "[{id: TEST-0002}]", status) == []


@pytest.mark.parametrize(
    "sources", ["[{id: TEST-0001}]", '[{id: TEST-0004, locator: "§2.1"}, {id: TEST-0002}]']
)
def test_established_with_a_consulted_source_does_not_warn(tmp_path: Path, sources: str) -> None:
    assert _warnings(tmp_path, sources, "established") == []


def test_validate_prints_the_established_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pack = _pack(tmp_path, "[{id: TEST-0002}]", "medium")
    assert main(["profiles", "validate", str(pack)]) == 0  # a warning, not an error
    out = capsys.readouterr()
    assert "c1.status): warning: " + RECORD_ONLY_ESTABLISHED_WARNING in out.err
    n = out.err.count(RECORD_ONLY_ESTABLISHED_WARNING)
    assert "profiles: ok (" in out.out and f"0 errors, {n} warnings)" in out.out
    assert main(["profiles", "validate", str(pack), "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    mine = [i for i in rep["issues"] if i["file"].startswith(str(pack))]
    assert [(i["level"], i["where"]) for i in mine] == [("warning", "dimensions.form.c1.status")]


def test_unknown_source_id_is_not_double_reported(tmp_path: Path) -> None:
    errs = _errors(tmp_path, "[{id: TEST-0002}, {id: TEST-9999}]", "high")
    assert any("unknown source id" in e for e in errs)
    assert not any("confidence 'high' needs" in e for e in errs)


def test_consulted_defaults_to_unknown_and_rejects_other_values(tmp_path: Path) -> None:
    cat = load_catalog(builtin=False, plugins=False, paths=[_pack(tmp_path, "[]", "low")])
    assert cat.sources["TEST-0003"].consulted == "unknown"
    assert not cat.sources["TEST-0003"].text_consulted
    bad = tmp_path / "bad"
    shutil.copytree(FIX, bad)
    reg = bad / "sources.yaml"
    reg.write_text(
        reg.read_text(encoding="utf-8").replace(
            "retrieved: 2026-12-08\n", "retrieved: 2026-12-08\n    consulted: skimmed\n", 1
        ),
        encoding="utf-8",
    )
    cat = load_catalog(builtin=False, plugins=False, paths=[bad])
    assert any("consulted" in i.where for i in cat.errors)


# ------------------------------------------------------------------ built-in data
def _builtin_sources() -> list[dict[str, object]]:
    data = read_yaml(builtin_pack_dir() / "sources.yaml")
    return list(data["sources"])


def test_every_builtin_source_states_consultation_explicitly() -> None:
    for s in _builtin_sources():
        assert s.get("consulted") in {"full", "partial", "record-only", "unknown"}, s["id"]


def _provenance_rows() -> dict[str, str]:
    doc = (ROOT / "docs" / "DATA_PROVENANCE.md").read_text(encoding="utf-8")
    rows = {}
    for line in doc.splitlines():
        m = re.match(r"^\| (SRC-[A-Za-z0-9-]+) \|", line)
        if m:
            rows[m.group(1)] = line
    return rows


NOT_READ = re.compile(r"not consulted|not read|abstract read|record only", re.I)


def test_builtin_consultation_matches_the_recorded_notes() -> None:
    """`consulted` is derived from the registry notes and DATA_PROVENANCE, never invented."""
    rows = _provenance_rows()
    prose = (ROOT / "docs" / "DATA_PROVENANCE.md").read_text(encoding="utf-8")
    # the corpus's status is stated in the provenance prose, not in its table row
    assert "music21 corpus was read in full" in prose
    rows["SRC-MUSIC21-CORPUS"] += " read in full"
    for s in _builtin_sources():
        sid, level = str(s["id"]), s["consulted"]
        text = f"{s.get('notes', '')} {rows[sid]}"
        not_read = NOT_READ.search(text)
        # a note saying the text was not read can never yield `full` (nor `partial`)
        if not_read:
            assert level in {"record-only", "unknown"}, (sid, level, not_read.group(0))
        if level == "record-only":
            assert not_read, sid
        elif level == "full":
            assert re.search(r"\bread\b|accessed in full", text, re.I), sid
        elif level == "partial":
            assert re.search(r"\bread\b", text, re.I), sid


@pytest.mark.parametrize(
    "note",
    [
        "Full text not read.",
        "Abstract read; the chapter was NOT CONSULTED.",
        "bibliographic record only",
        "Chapter abstract read, full chapter not consulted.",
    ],
)
def test_not_read_phrases_are_recognised(note: str) -> None:
    assert NOT_READ.search(note)


def test_builtin_partial_sources_follow_the_rule() -> None:
    """#255: Clarke (chapters 1, 2 and 4 read) records `read_parts`, so its §1/§2 citations
    count as consulted; Midya records no parts, so it counts as record-only for every claim."""
    cat = load_catalog(plugins=False)
    clarke, midya = cat.sources["SRC-CLARKE-2024"], cat.sources["SRC-MIDYA-2015"]
    assert clarke.consulted == "partial" and clarke.read_parts == ["§1", "§2", "§4"]
    assert clarke.consulted_for("§1.4") and not clarke.consulted_for("§3.1")
    assert not clarke.consulted_for("§1.4, Figs 1.4.1-1.4.2")  # mixed locator (#259)
    assert not clarke.consulted_for("§1–2") and not clarke.consulted_for("§§1-2")
    assert midya.consulted == "partial" and not midya.read_parts
    assert not midya.consulted_for("§1")
    for lp in cat.profiles.values():
        for _, c in lp.profile.claims():
            for ref in c.sources:
                if ref.id == "SRC-CLARKE-2024":
                    key = (lp.profile.id, c.id, ref.locator)
                    assert clarke.consulted_for(ref.locator) is (key not in CLARKE_MIXED), key


# The only built-in Clarke citation whose locator mixes a § section with other parts (#259).
# It counts as record-only; the claim stays consulted through SRC-SRINIVASAMURTHY-2017 (full).
CLARKE_MIXED = {("culture.hindustani", "common-tals", "§1.4, Figs 1.4.1-1.4.2")}


def test_mixed_locator_claim_keeps_a_consulted_source() -> None:
    cat = load_catalog(plugins=False)
    ((pid, cid, _),) = CLARKE_MIXED
    claim = next(c for _, c in cat.profiles[pid].profile.claims() if c.id == cid)
    assert claim.confidence == "high" and not record_only(claim, cat.sources)
    assert any(
        cat.sources[r.id].consulted == "full" and cat.sources[r.id].consulted_for(r.locator)
        for r in claim.sources
    )


def test_builtin_pack_still_valid_and_record_only_claims_are_not_high() -> None:
    cat = load_catalog(plugins=False)
    assert cat.ok, [i.format() for i in cat.errors]
    flagged = [
        (pid, c)
        for pid, lp in cat.profiles.items()
        for _, c in lp.profile.claims()
        if record_only(c, cat.sources)
    ]
    assert flagged
    assert all(c.confidence != "high" for _, c in flagged)
    # every established record-only claim is warned about, and nothing else is (#255)
    warned = {(i.file, i.where) for i in cat.issues if RECORD_ONLY_ESTABLISHED_WARNING in i.message}
    expected = {
        (str(cat.profiles[pid].file), f"dimensions.{dim}.{c.id}.status")
        for pid, lp in cat.profiles.items()
        for dim, c in lp.profile.claims()
        if c.status == "established" and record_only(c, cat.sources)
    }
    assert warned == expected and warned


def test_profiles_show_reports_consultation(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["profiles", "show", "composer.bach"]) == 0
    shown = json.loads(capsys.readouterr().out)
    by_id = {s["id"]: s for s in shown["sources"]}
    assert by_id["SRC-WOLFF-2000"]["consulted"] == "record-only"
    assert "composer.bach#career" in shown["record_only_claims"]

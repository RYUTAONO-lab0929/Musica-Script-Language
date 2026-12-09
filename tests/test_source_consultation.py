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
from musicascript.knowledge.loader import builtin_pack_dir, read_yaml, record_only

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
"""


def _profile(sources: str, confidence: str) -> str:
    return f"""format_version: "0.1.0"
id: test.consulted
kind: culture
name: Synthetic consultation profile
dimensions:
  form:
    - id: c1
      statement: Fictional statement.
      sources: {sources}
      status: established
      confidence: {confidence}
limitations: [synthetic]
"""


def _pack(tmp_path: Path, sources: str, confidence: str) -> Path:
    pack = tmp_path / "pack"
    (pack / "profiles").mkdir(parents=True)
    (pack / "sources.yaml").write_text(SOURCES, encoding="utf-8")
    (pack / "profiles" / "p.yaml").write_text(_profile(sources, confidence), encoding="utf-8")
    return pack


def _errors(tmp_path: Path, sources: str, confidence: str) -> list[str]:
    cat = load_catalog(builtin=False, plugins=False, paths=[_pack(tmp_path, sources, confidence)])
    return [i.message for i in cat.errors]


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


def test_builtin_consultation_matches_the_recorded_notes() -> None:
    """`consulted` is derived from the registry notes and DATA_PROVENANCE, never invented."""
    rows = _provenance_rows()
    prose = (ROOT / "docs" / "DATA_PROVENANCE.md").read_text(encoding="utf-8")
    # the corpus's status is stated in the provenance prose, not in its table row
    assert "music21 corpus was read in full" in prose
    rows["SRC-MUSIC21-CORPUS"] += " read in full"
    not_read = re.compile(r"not consulted|not read|record only|abstract read", re.I)
    for s in _builtin_sources():
        sid, level = str(s["id"]), s["consulted"]
        text = f"{s.get('notes', '')} {rows[sid]}"
        if level == "record-only":
            assert not_read.search(text), sid
        elif level == "full":
            assert re.search(r"\bread\b|accessed in full", text, re.I), sid
            assert not re.search(r"not consulted|record only", text, re.I), sid
        elif level == "partial":
            assert re.search(r"read", text, re.I) and not_read.search(text) is None, sid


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


def test_profiles_show_reports_consultation(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["profiles", "show", "composer.bach"]) == 0
    shown = json.loads(capsys.readouterr().out)
    by_id = {s["id"]: s for s in shown["sources"]}
    assert by_id["SRC-WOLFF-2000"]["consulted"] == "record-only"
    assert "composer.bach#career" in shown["record_only_claims"]

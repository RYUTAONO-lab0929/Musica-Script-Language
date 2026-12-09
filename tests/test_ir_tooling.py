"""IR tooling: committed JSON Schema (drift check), migrations, stored fixtures."""

import importlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from musicascript.cli import main
from musicascript.ir import (
    SCHEMA_VERSION,
    MigrationError,
    MusicIR,
    load_ir,
    migrate,
    schema_filename,
    schema_json,
)
from musicascript.runtime.standalone.renderer import render

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_FILE = ROOT / "schemas" / schema_filename()
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "ir"
FIXTURES = sorted(FIXTURE_DIR.glob("*.json"))
# `musicascript.ir.migrate` the function shadows the submodule attribute; fetch the module.
migrate_mod = importlib.import_module("musicascript.ir.migrate")
EXPECTED_FIXTURES = {
    "hello",
    "tone_only",
    "azimuth_8ch",
    "ratio_tuning",
    "param_control",
    "spatial_ring",
    "form_and_chance",
    "audio_material",
    "meta_lists",
}
# frozen documents of an older schema: they must keep loading through the migration chain
# schema 0.1.0: hello, tone_only, azimuth_8ch, ratio_tuning; 0.2.0: param_control;
# 0.3.0: spatial_ring; 0.4.0: audio_material; 0.5.0: form_and_chance
LEGACY_FIXTURES = {
    "hello",
    "tone_only",
    "azimuth_8ch",
    "ratio_tuning",
    "param_control",
    "spatial_ring",
    "audio_material",
    "form_and_chance",
}


def _fixture_asset(asset_id: str, sr: int) -> np.ndarray:
    """Deterministic stand-in material for the placeholder asset ids of the fixtures:
    four decaying tone bursts (clear onsets) and a steady two-partial tone."""
    t = np.arange(int(1.2 * sr)) / sr
    if asset_id.endswith("a"):
        x = np.zeros_like(t)
        for i, t0 in enumerate((0.05, 0.3, 0.55, 0.8)):
            m = t >= t0
            x[m] += (
                0.5 * np.sin(2 * np.pi * (220 + 110 * i) * (t[m] - t0)) * np.exp(-(t[m] - t0) * 15)
            )
        return x
    return 0.3 * np.sin(2 * np.pi * 196 * t) + 0.1 * np.sin(2 * np.pi * 392 * t)


def _strings(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for k, v in obj.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return []


def _looks_like_path(s: str) -> bool:
    return (
        s.startswith(("/", "~", "\\\\", "./", "../"))
        or re.match(r"^[A-Za-z]:[\\/]", s) is not None
        or "/Users/" in s
        or "/home/" in s
    )


# ------------------------------------------------------------------ schema file
def test_committed_schema_matches_generated() -> None:
    assert SCHEMA_FILE.exists(), f"run: uv run musica schema -o schemas/{schema_filename()}"
    committed = SCHEMA_FILE.read_text(encoding="utf-8")
    assert committed == schema_json(), (
        f"schema drift: regenerate with `uv run musica schema -o schemas/{schema_filename()}`"
    )


def test_schema_is_deterministic_and_annotated() -> None:
    assert schema_json() == schema_json()
    schema = json.loads(schema_json())
    assert schema["x-schema-version"] == SCHEMA_VERSION
    assert schema["$schema"].startswith("https://json-schema.org/")
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) >= {"title", "duration", "tempo", "tuning", "tracks"}


def test_cli_schema_stdout_and_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schema"]) == 0
    assert capsys.readouterr().out == schema_json()
    out = tmp_path / "s.json"
    assert main(["schema", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == schema_json()


# ------------------------------------------------------------------ migrations
def _hello() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURE_DIR / "hello.json").read_text(encoding="utf-8"))
    return data


def test_migrate_current_version_is_identity_and_copies() -> None:
    data = json.loads((FIXTURE_DIR / "meta_lists.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == SCHEMA_VERSION
    out = migrate(data)
    assert out == data
    assert out is not data
    out["tracks"].clear()
    assert data["tracks"], "migrate must not alias the input"


def test_migrate_010_to_current_is_additive() -> None:
    data = _hello()
    assert data["schema_version"] == "0.1.0"
    out = migrate(data)
    assert out["schema_version"] == SCHEMA_VERSION
    assert {k: v for k, v in out.items() if k != "schema_version"} == {
        k: v for k, v in data.items() if k != "schema_version"
    }
    ir = MusicIR.model_validate(out)
    assert all(b.controls == [] for b in ir.buses)
    assert all(c.device is None for t in ir.tracks for c in t.controls)
    assert ir.speakers is None


@pytest.mark.parametrize("version", ["9.0.0", "0.6.1", "0.7.0", "1.0.0"])
def test_migrate_rejects_newer_versions(version: str) -> None:
    d = _hello()
    d["schema_version"] = version
    with pytest.raises(MigrationError, match="newer than this build"):
        migrate(d)


@pytest.mark.parametrize(
    "version", ["0.0.1", "0.0.9", "0.1.1", "0.2.1", "0.3.1", "0.4.1", "banana", ""]
)
def test_migrate_rejects_unknown_versions(version: str) -> None:
    d = _hello()
    d["schema_version"] = version
    with pytest.raises(MigrationError, match="unknown Music IR schema_version"):
        migrate(d)


@pytest.mark.parametrize("bad", [[1, 2], "x", 3, None])
def test_migrate_rejects_non_objects(bad: Any) -> None:
    with pytest.raises(MigrationError, match="JSON object"):
        migrate(bad)


@pytest.mark.parametrize("version", [None, 1, ["0.1.0"]])
def test_migrate_rejects_missing_or_non_string_version(version: Any) -> None:
    d = _hello()
    if version is None:
        d.pop("schema_version")
    else:
        d["schema_version"] = version
    with pytest.raises(MigrationError, match="schema_version"):
        migrate(d)


def test_migrate_walks_registered_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hypothetical older version is upgraded step by step to the current one."""

    def from_old(d: dict[str, Any]) -> dict[str, Any]:
        d["title"] = d.pop("name")
        return d

    registry = {
        "0.0.9": migrate_mod.Migration(SCHEMA_VERSION, from_old),
        SCHEMA_VERSION: migrate_mod.MIGRATIONS[SCHEMA_VERSION],
    }
    monkeypatch.setattr(migrate_mod, "MIGRATIONS", registry)
    d = _hello()
    d["name"] = d.pop("title")
    d["schema_version"] = "0.0.9"
    ir = load_ir(json.dumps(d))
    assert ir.title == "Hello, MusicaScript"
    assert ir.schema_version == SCHEMA_VERSION


def test_migrate_detects_broken_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = {
        "0.0.8": migrate_mod.Migration("0.0.9", lambda d: d),
        "0.0.9": migrate_mod.Migration("0.0.8", lambda d: d),
    }
    monkeypatch.setattr(migrate_mod, "MIGRATIONS", registry)
    d = _hello()
    d["schema_version"] = "0.0.8"
    with pytest.raises(MigrationError, match="cycle"):
        migrate(d)


def test_load_ir_rejects_invalid_json_unknown_fields_and_dangling_refs() -> None:
    with pytest.raises(MigrationError, match="not valid JSON"):
        load_ir("{not json")
    d = _hello()
    d["bogus"] = 1
    with pytest.raises(ValidationError):
        load_ir(json.dumps(d))
    d = _hello()
    d["tracks"][0]["bus"] = "nowhere"
    with pytest.raises(ValidationError):
        load_ir(json.dumps(d))


# ------------------------------------------------------------------ fixtures
def test_expected_fixtures_present() -> None:
    assert {p.stem for p in FIXTURES} == EXPECTED_FIXTURES


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_fixture_loads_and_round_trips(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    ir = load_ir(text)
    assert ir.schema_version == SCHEMA_VERSION
    assert MusicIR.from_json(ir.to_json()) == ir
    raw = json.loads(text)
    if path.stem in LEGACY_FIXTURES:
        assert raw["schema_version"] != SCHEMA_VERSION
        # same content as the migrated document, plus the new optional fields' defaults
        assert ir == MusicIR.model_validate(migrate(raw))
        assert MusicIR.model_validate({**raw, "schema_version": SCHEMA_VERSION}) == ir
    else:
        assert json.loads(ir.to_json()) == raw
        assert ir.to_json() == text.rstrip("\n")


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_fixture_contains_no_paths(path: Path) -> None:
    bad = [s for s in _strings(json.loads(path.read_text(encoding="utf-8"))) if _looks_like_path(s)]
    assert not bad, f"{path.name} contains path-like strings: {bad}"


def test_path_detector() -> None:
    for s in ("/Users/x/a.wav", "~/a.wav", "C:\\a.wav", "../a.wav", "x/home/y"):
        assert _looks_like_path(s)
    for s in ("A4", "synth.fm", "pink", "Hello, MusicaScript", "0.5/1"):
        assert not _looks_like_path(s)


def test_fixtures_cover_requested_features() -> None:
    irs = {p.stem: load_ir(p.read_text(encoding="utf-8")) for p in FIXTURES}
    tone = irs["tone_only"]
    kinds = {e.kind for t in tone.tracks for e in t.events}
    assert kinds == {"synth"}
    az = irs["azimuth_8ch"]
    assert az.channels == 8
    assert any(c.target == "azimuth" for t in az.tracks for c in t.controls)
    pc = irs["param_control"]
    assert any(c.device for b in pc.buses for c in b.controls)
    assert any(c.target == "cutoff" for t in pc.tracks for c in t.controls)
    am = irs["audio_material"]
    aev = [e for t in am.tracks for e in t.events if e.kind == "audio"]
    assert {e.slice.by for e in aev if e.slice is not None} == {"onsets", "count", "times"}
    assert any(e.reverse for e in aev) and any(e.loop for e in aev)
    assert any(e.stretch != 1 for e in aev) and any(e.pitch != 0 for e in aev)
    assert am.speakers is not None
    rt = irs["ratio_tuning"]
    assert rt.tuning.kind == "ratios"
    assert rt.tuning.steps[0] == 1.0 and len(rt.tuning.steps) == 7
    fc = irs["form_and_chance"]  # 0.5.0: form and per-note parameters
    assert [s.name for s in fc.form] == ["A", "A", "B", "A", "coda"]
    assert any(e.kind == "note" and e.params for t in fc.tracks for e in t.events)
    ml = irs["meta_lists"]  # 0.6.0: string lists in meta
    assert ml.meta["style"] == ["baroque", "classical"]
    assert ml.meta["tags"] == ["study", "two voices"] and ml.meta["range"] == [80.0, 1200.0]


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_fixture_renders_non_silent(path: Path) -> None:
    ir = load_ir(path.read_text(encoding="utf-8"))
    res = render(ir, sr=22050, load_asset=_fixture_asset)
    assert res.sr == 22050
    assert res.mix.shape == (int(np.ceil(ir.duration * 22050)), ir.channels)
    assert np.all(np.isfinite(res.mix))
    peak = float(np.max(np.abs(res.mix)))
    rms = float(np.sqrt(np.mean(res.mix**2)))
    assert peak > 1e-3, f"{path.stem}: silent (peak {peak})"
    assert rms > 1e-4, f"{path.stem}: near-silent (rms {rms})"
    assert peak <= 10 ** (-1 / 20) + 1e-6, f"{path.stem}: peak above -1 dBFS ({peak})"
    if ir.channels == 8:
        active = int(np.sum(np.max(np.abs(res.mix), axis=0) > 1e-3))
        assert active >= 6, f"azimuth sweep should reach most speakers, got {active}/8"

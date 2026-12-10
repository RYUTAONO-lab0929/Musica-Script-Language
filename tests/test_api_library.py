"""Read-only API endpoints behind the Studio's library, evidence and diagnostics screens (#30):
GET /profiles, /profiles/{id}, /evidence, /evidence/{id}, /diagnostics/system."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from musicascript import assets
from musicascript.api import Settings, create_app
from musicascript.api.library import (
    _MISSING,
    _lookup,
    _read_derived,
    default_evidence_dir,
    evidence_refs,
)
from musicascript.knowledge import load_catalog
from musicascript.knowledge.loader import RECORD_ONLY_ESTABLISHED_WARNING, builtin_pack_dir

ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "sk-test-not-a-real-key-0123456789"


def _client(tmp_path: Path, **overrides: Any) -> TestClient:
    overrides.setdefault("min_free_bytes", 0)
    settings = Settings(
        jobs_dir=tmp_path / "home" / "api" / "jobs",
        allowed_hosts=("127.0.0.1", "localhost", "testserver"),
        **overrides,
    )
    client = TestClient(create_app(settings))
    forbidden = [
        str(tmp_path),
        str(tmp_path.resolve()),
        str(Path.home()),
        str(ROOT),
        str(builtin_pack_dir()),
        FAKE_KEY,
    ]

    def no_local_paths(resp: httpx.Response) -> None:
        if resp.headers.get("content-type", "").startswith("application/json"):
            text = resp.read().decode("utf-8")
            for s in forbidden:
                assert s not in text, f"response leaks {s!r}: {text[:300]}"

    client.event_hooks = {"request": [], "response": [no_local_paths]}
    return client


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(h))
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    return h


@pytest.fixture
def client(tmp_path: Path, home: Path) -> Iterator[TestClient]:
    with _client(tmp_path) as c:
        yield c


# ---------------------------------------------------------------- profiles
def test_profiles_list_matches_catalog(client: TestClient) -> None:
    cat = load_catalog()
    body = client.get("/profiles").json()
    assert body["total"] == len(cat.profiles) == len(body["profiles"])
    assert body["catalog"]["sources"] == len(cat.sources)
    assert body["catalog"]["errors"] == 0
    assert "builtin:musicascript" in body["catalog"]["packs"]
    ids = [p["id"] for p in body["profiles"]]
    assert ids == sorted(cat.profiles)
    bach = next(p for p in body["profiles"] if p["id"] == "composer.bach")
    assert bach["kind"] == "composer"
    assert bach["scope"]["period"] == {
        "start": 1685,
        "end": 1750,
        "label": "1685-1750 (late Baroque)",
    }
    assert bach["claims"] == len(cat.profiles["composer.bach"].profile.claims())
    assert bach["origin"] == {"kind": "builtin", "name": "musicascript"}
    chorales = next(p for p in body["profiles"] if p["id"] == "composer.bach.chorales")
    assert chorales["measured"] is True and bach["measured"] is False


def test_profiles_filters_and_validation(client: TestClient) -> None:
    cultures = client.get("/profiles", params={"kind": "culture"}).json()
    assert {p["kind"] for p in cultures["profiles"]} == {"culture"}
    assert cultures["total"] >= 1
    hits = client.get("/profiles", params={"q": "MACHAUT"}).json()
    assert hits["total"] >= 1 and all("machaut" in p["id"] for p in hits["profiles"])
    styled = client.get("/profiles", params={"q": "khayal"}).json()  # scope style tags
    assert {p["id"] for p in styled["profiles"]} >= {"culture.hindustani"}
    assert client.get("/profiles", params={"q": "no-such-thing-xyz"}).json()["total"] == 0
    assert client.get("/profiles", params={"kind": "era"}).status_code == 422
    assert client.get("/profiles", params={"q": "x" * 201}).status_code == 422


def test_profile_detail_sources_are_the_registry_entries(client: TestClient) -> None:
    cat = load_catalog()
    for pid, lp in cat.profiles.items():
        d = client.get(f"/profiles/{pid}").json()
        cited = {c.id for _, cl in lp.profile.claims() for c in cl.sources}
        assert {s["id"] for s in d["sources"]} == cited
        for s in d["sources"]:
            reg = cat.sources[s["id"]]
            assert s["title"] == reg.title
            assert s["license"] == reg.license
            assert s["retrieved"] == reg.retrieved.isoformat()
            assert s["cited_by"]
        assert d["file"] == f"builtin:musicascript/profiles/{lp.file.name}"
        # only the #255 warnings on established claims resting on record-only sources
        assert all(
            i["level"] == "warning" and RECORD_ONLY_ESTABLISHED_WARNING in i["message"]
            for i in d["issues"]
        ), d["issues"]
        assert d["profile"]["id"] == pid
    bach = client.get("/profiles/composer.bach").json()
    assert bach["children"] == ["composer.bach.chorales", "composer.bach.fugue"]


def test_profile_evidence_is_the_committed_derived_data(client: TestClient) -> None:
    derived = json.loads(
        (builtin_pack_dir() / "derived" / "bach-chorales-music21.json").read_text("utf-8")
    )
    d = client.get("/profiles/composer.bach.chorales").json()
    keys = {e["key"] for e in d["evidence"]}
    assert "stats.chorale_ruleset" in keys and "stats.cadences_at_soprano_fermatas" in keys
    for e in d["evidence"]:
        assert "error" not in e
        assert e["file"] == "derived/bach-chorales-music21.json"
        assert e["source"] == "SRC-MUSIC21-CORPUS"
        assert e["data"] == _lookup(derived, e["key"])
        assert e["input"] == derived["input"] and e["generator"] == derived["generator"]
        assert e["method"] == derived["stats"]["method"]
        assert e["claims"]
    # literature-only profiles carry no measured evidence
    assert client.get("/profiles/composer.machaut").json()["evidence"] == []


@pytest.mark.parametrize("bad", ["Composer.bach", "..", "composer..bach", "a" * 97, "x%2F..%2Fy"])
def test_profile_bad_or_unknown_ids(client: TestClient, bad: str) -> None:
    assert client.get(f"/profiles/{bad}").status_code == 404
    assert client.get("/profiles/composer.nobody").status_code == 404


def test_read_derived_refuses_symlinks_oversize_and_non_objects(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    (pack / "derived").mkdir(parents=True)
    (pack / "derived" / "ok.json").write_text('{"stats": {"a": {"b": 1}}}')
    (pack / "derived" / "list.json").write_text("[1, 2]")
    (pack / "derived" / "bad.json").write_text("{not json")
    secret = tmp_path / "secret.json"
    secret.write_text('{"x": 1}')
    os.symlink(secret, pack / "derived" / "link.json")
    doc = _read_derived(pack, "ok.json")
    assert isinstance(doc, dict) and _lookup(doc, "stats.a.b") == 1
    assert _lookup(doc, "stats.zz") is _MISSING
    for name in ("link.json", "missing.json", "list.json", "bad.json"):
        err = _read_derived(pack, name)
        assert isinstance(err, str) and str(tmp_path) not in err
    big = pack / "derived" / "big.json"
    with big.open("wb") as f:
        f.truncate(4 * 1024**2 + 1)
    assert "exceeds" in str(_read_derived(pack, "big.json"))


def test_read_derived_refuses_a_symlinked_derived_dir(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "ok.json").write_text('{"stats": {"secret": 1}}')
    pack = tmp_path / "pack"
    pack.mkdir()
    os.symlink(outside, pack / "derived")  # pack/derived -> a directory outside the pack
    err = _read_derived(pack, "ok.json")
    assert isinstance(err, str) and "not in the profile's pack" in err
    assert str(tmp_path) not in err


def test_committed_evidence_reports_hold_no_absolute_paths() -> None:
    bad = re.compile(r"/Users/|/home/|[A-Za-z]:\\|/private/var/|/tmp/")
    files = sorted((ROOT / "docs" / "evidence").glob("*.md"))
    assert files
    for f in files:
        m = bad.search(f.read_text("utf-8"))
        assert m is None, f"{f.name} contains an absolute path near {m.group(0) if m else ''!r}"


def test_evidence_text_redacts_repo_root_and_home(tmp_path: Path, home: Path) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "5-paths.md").write_text(
        f"# Evidence: paths\n\nran in {ROOT}/ui and wrote {Path.home()}/out/x.wav\n"
        "see https://example.org/a/b and docs/evidence/\n"
    )
    with _client(tmp_path, evidence_dir=ev) as c:  # the client hook also rejects any leak
        text = c.get("/evidence/5-paths").json()["text"]
    assert "ran in <repo>/ui" in text and "wrote ~/out/x.wav" in text
    assert "https://example.org/a/b" in text and "docs/evidence/" in text


# ---------------------------------------------------------------- evidence reports
def test_evidence_reports_from_the_checkout(client: TestClient) -> None:
    assert default_evidence_dir() == ROOT / "docs" / "evidence"
    body = client.get("/evidence").json()
    files = sorted((ROOT / "docs" / "evidence").glob("*.md"))
    assert body["available"] is True and body["total"] == len(files)
    hindustani = next(r for r in body["reports"] if r["id"] == "19-hindustani-raga")
    assert hindustani["issue"] == 19 and hindustani["dod_row"] is None
    # named by Definition of Done row, not by issue (#236)
    repair = next(r for r in body["reports"] if r["id"] == "10-real-llm-repair")
    assert repair["issue"] is None and repair["dod_row"] == 10
    assert "culture.hindustani" in hindustani["profiles"]
    one = client.get("/evidence/19-hindustani-raga").json()
    assert one["text"] == (ROOT / "docs" / "evidence" / "19-hindustani-raga.md").read_text("utf-8")
    assert one["title"].startswith("Evidence")
    d = client.get("/profiles/culture.hindustani").json()
    assert "19-hindustani-raga" in d["reports"]


def test_evidence_dir_rules(tmp_path: Path, home: Path) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "7-good-report.md").write_text("# Evidence: good\n\nmentions composer.bach only\n")
    (ev / "notes.md").write_text("# not an evidence id\n")
    (ev / "8-big.md").write_bytes(b"#" * (256 * 1024 + 1))
    outside = tmp_path / "outside.md"
    outside.write_text("# secret\n")
    os.symlink(outside, ev / "9-linked.md")
    with _client(tmp_path, evidence_dir=ev) as c:
        body = c.get("/evidence").json()
        assert [r["id"] for r in body["reports"]] == ["7-good-report"]
        assert body["reports"][0]["profiles"] == ["composer.bach"]
        assert c.get("/evidence/9-linked").status_code == 404
        assert c.get("/evidence/notes").status_code == 404
        assert c.get("/evidence/..%2Foutside").status_code == 404
        assert c.get("/evidence/7-good-report").json()["text"].startswith("# Evidence: good")
        assert c.get("/profiles/composer.bach").json()["reports"] == ["7-good-report"]
        assert c.get("/profiles/composer.bach.chorales").json()["reports"] == []
    with _client(tmp_path, evidence_dir=None) as c:
        assert c.get("/evidence").json() == {"available": False, "total": 0, "reports": []}


# The first lines of the committed reports, and of the DoD 24-28 reports of PR #237
# (branch docs/release-readiness-dod-24-28), copied verbatim.
EVIDENCE_TITLES = [
    ("# Evidence: real LLM fixes compile errors (DoD #10)", None, 10),
    ("# Evidence: DoD 24 security review", None, 24),
    ("# Evidence: DoD 25 no critical open bugs", None, 25),
    ("# Evidence: DoD 26 reproducible install", None, 26),
    ("# Evidence: DoD 27 docs review", None, 27),
    ("# Evidence: DoD 28 Issue consistency", None, 28),
    ("# Evidence — #15 canon and fugue construction", 15, None),
    ("# Evidence: Hindustani rāg/tāl profile and JI example (Issue #19)", 19, None),
    ("# Evidence — #23 plugin runtime (local_only run)", 23, None),
    ("# Evidence: multi-role composition agent, real provider (Issue #26)", 26, None),
    ("# Evidence: real LLM composition (Issue #9)", 9, None),
    ("# Evidence: DoD 12 (Issue #200)", 200, 12),
    ("# Evidence: a C#4 pedal and an F# drone", None, None),
    ("# Evidence: no reference at all", None, None),
]


@pytest.mark.parametrize(("title", "issue", "dod_row"), EVIDENCE_TITLES)
def test_evidence_refs_come_from_the_title(
    title: str, issue: int | None, dod_row: int | None
) -> None:
    assert evidence_refs(title) == (issue, dod_row)


def test_evidence_refs_ignore_the_file_name(tmp_path: Path, home: Path) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "24-security-review.md").write_text(
        "# Evidence: DoD 24 security review\n\n"
        "The number in the file name is the Definition of Done row, not an issue number.\n"
    )
    (ev / "19-hindustani-raga.md").write_text(
        "# Evidence: Hindustani rāg/tāl profile and JI example (Issue #19)\n"
    )
    (ev / "31-notes.md").write_text("# Evidence: listening notes\n\nsee #77 in the body\n")
    with _client(tmp_path, evidence_dir=ev) as c:
        body = c.get("/evidence").json()
        refs = {r["id"]: (r["issue"], r["dod_row"]) for r in body["reports"]}
        assert refs == {
            "24-security-review": (None, 24),
            "19-hindustani-raga": (19, None),
            "31-notes": (None, None),
        }
        assert [r["id"] for r in body["reports"]] == [
            "19-hindustani-raga",
            "24-security-review",
            "31-notes",
        ]
        one = c.get("/evidence/24-security-review").json()
        assert one["issue"] is None and one["dod_row"] == 24


# ---------------------------------------------------------------- system diagnostics
def test_system_diagnostics_reports_detected_state(client: TestClient, home: Path) -> None:
    d = client.get("/diagnostics/system").json()
    assert set(d) == {
        "platform",
        "dependencies",
        "plugin_hosts",
        "tools",
        "assets",
        "knowledge",
        "storage",
    }
    core = {x["name"]: x["version"] for x in d["dependencies"]["core"]}
    assert core["numpy"] == np.__version__
    assert {x["name"] for x in d["plugin_hosts"]} == {"pedalboard", "avfoundation"}
    assert d["assets"] == {
        "present": False,
        "total": 0,
        "by_kind": dict.fromkeys(assets.KINDS, 0),
    }
    assert not (home / "registry.sqlite").exists()  # reading diagnostics creates nothing
    cat = load_catalog()
    assert d["knowledge"]["profiles"] == len(cat.profiles)
    assert d["knowledge"]["sources"] == len(cat.sources)
    s = d["storage"]
    assert s["jobs_bytes"] == 0 and s["disk_free_bytes"] > 0 and s["low_disk"] is False
    assert client.get("/diagnostics").json()["limits"]["output_ceiling_dbfs"] == -1.0


def test_system_diagnostics_counts_registry_assets(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    t = np.arange(4410) / 44100
    for name in ("a.wav", "b.wav"):
        sf.write(str(lib / name), 0.5 * np.sin(2 * np.pi * 220 * t), 44100)
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "lib"\npath = "{lib}"\n')
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
    d = client.get("/diagnostics/system").json()
    assert d["assets"]["present"] is True
    assert d["assets"]["total"] == 2 and d["assets"]["by_kind"]["audio"] == 2

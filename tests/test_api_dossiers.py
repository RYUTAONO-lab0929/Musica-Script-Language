"""Read-only dossier endpoints for the Studio (#196): ids only, no paths, no excerpts."""

from __future__ import annotations

import datetime
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from musicascript.api.app import create_app
from musicascript.api.settings import Settings
from musicascript.references import Dossier, ReferenceItem, ReferenceStore, RequestDescriptor

T0 = datetime.datetime(2026, 12, 9, 12, 0, tzinfo=datetime.UTC)


@pytest.fixture
def refs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "refs"
    monkeypatch.setenv("MUSICASCRIPT_REFERENCES", str(root))
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    return root


@pytest.fixture
def client(tmp_path: Path, refs: Path) -> Iterator[TestClient]:
    settings = Settings(
        jobs_dir=tmp_path / "home" / "api" / "jobs",
        allowed_hosts=("testserver",),
        min_free_bytes=0,
    )
    with TestClient(create_app(settings)) as c:
        yield c


def _dossier(root: Path) -> Dossier:
    items = [
        ReferenceItem.create(
            kind="corpus_piece",
            source={"type": "dataset", "dataset": "fake/scores", "path": "chorale.krn"},
            license={"id": "CC-BY-NC-SA-4.0", "non_commercial": True, "share_alike": True},
            retrieved_at=T0,
            title="<img src=x onerror=alert(1)>",
            excerpt="An excerpt that must not be served",
            features={"n_notes": 12},
            confidence="high",
        ),
        ReferenceItem.create(
            kind="web_fact",
            source={"type": "url", "url": "https://user:secret@example.org/page?token=x#frag"},
            license={"id": "CC0-1.0", "non_commercial": False, "share_alike": False},
            retrieved_at=T0,
            excerpt="Chorales often end with a cadence.",
            confidence="medium",
        ),
    ]
    d = Dossier.build(RequestDescriptor(composer="Test", form="chorale"), items, created_at=T0)
    saved, _ = ReferenceStore(root).save_dossier(d)
    return saved


def test_empty_store_lists_nothing(client: TestClient) -> None:
    r = client.get("/dossiers")
    assert r.status_code == 200
    assert r.json() == {"total": 0, "truncated": False, "dossiers": []}


def test_list_and_get_dossier(client: TestClient, refs: Path, tmp_path: Path) -> None:
    d = _dossier(refs)
    r = client.get("/dossiers")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1 and body["truncated"] is False
    (s,) = body["dossiers"]
    assert s["id"] == d.id and s["items"] == 2 and s["non_commercial"] is True
    assert s["share_alike"] is True and s["no_derivatives"] is False
    assert s["request"] == {"composer": "Test", "form": "chorale"}

    r = client.get(f"/dossiers/{d.id}")
    assert r.status_code == 200
    out = r.json()
    assert out["id"] == d.id and out["content_hash"] == d.content_hash
    assert out["items_total"] == 2
    by_kind = {it["kind"]: it for it in out["items"]}
    piece = by_kind["corpus_piece"]
    # served as data: the client renders it as text
    assert piece["title"] == "<img src=x onerror=alert(1)>"
    assert piece["citation"] == {"dataset": "fake/scores", "path": "chorale.krn"}
    assert piece["licence"]["non_commercial"] is True
    web = by_kind["web_fact"]
    assert web["citation"]["url"] == "https://example.org/page"
    text = json.dumps(out)
    for leak in ("secret", "token=x", "excerpt", "features", str(tmp_path)):
        assert leak not in text


@pytest.mark.parametrize(
    "bad", ["dos-" + "0" * 16, "dos-XYZ", "dos-..%2F..%2Fetc", "dos-" + "0" * 15]
)
def test_unknown_or_malformed_id_is_404(client: TestClient, bad: str) -> None:
    r = client.get(f"/dossiers/{bad}")
    assert r.status_code == 404
    assert "dossier" not in r.text or r.json()["detail"] == "unknown dossier id"


def test_broken_dossier_file_is_listed_without_paths(
    client: TestClient, refs: Path, tmp_path: Path
) -> None:
    did = "dos-" + "1" * 16
    (refs / "dossiers").mkdir(parents=True)
    (refs / "dossiers" / f"{did}.json").write_text("{not json", encoding="utf-8")
    body = client.get("/dossiers").json()
    (s,) = body["dossiers"]
    assert s["id"] == did and s["error"]
    assert str(tmp_path) not in json.dumps(body)
    assert client.get(f"/dossiers/{did}").status_code == 404


def test_labels_that_look_like_local_paths_are_dropped() -> None:
    # the item model already refuses absolute paths; the view drops them again regardless
    from musicascript.api.dossiers import MAX_LABEL, _label

    assert _label("/Users/someone/private/sketch.mid") is None
    assert _label("") is None and _label(None) is None
    assert _label("Chorale") == "Chorale"
    assert len(_label("x" * 500) or "") == MAX_LABEL


# ------------------------------------------------------------------ #230 bounds
def _many(root: Path, n: int) -> list[str]:
    store = ReferenceStore(root)
    ids = [
        store.save_dossier(
            Dossier.build(RequestDescriptor(composer=f"C{i}", form="chorale"), [], created_at=T0)
        )[0].id
        for i in range(n)
    ]
    return sorted(ids)


def test_list_is_capped_and_says_so(refs: Path) -> None:
    from musicascript.api.dossiers import list_dossiers

    ids = _many(refs, 5)
    out = list_dossiers(ReferenceStore(refs), limit=3)
    assert out["total"] == 5 and out["truncated"] is True
    assert [s["id"] for s in out["dossiers"]] == ids[:3]
    full = list_dossiers(ReferenceStore(refs), limit=5)
    assert full["truncated"] is False and len(full["dossiers"]) == 5


def test_list_stops_at_the_byte_budget(refs: Path) -> None:
    ids = _many(refs, 4)
    summaries, total, truncated = ReferenceStore(refs).summarize_dossiers(10, max_bytes=1)
    # the file that crosses the budget is still listed, then reading stops
    assert [s.id for s in summaries] == ids[:1]
    assert total == 4 and truncated is True


def test_oversized_files_are_charged_to_the_byte_budget(
    refs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bytes read from a file that is then refused as too large still count (#232 review)."""
    from musicascript.references import store as store_mod

    monkeypatch.setattr(store_mod, "MAX_FILE_BYTES", 1000)
    (refs / "dossiers").mkdir(parents=True)
    ids = [f"dos-{i:016x}" for i in range(5)]
    for did in ids:
        (refs / "dossiers" / f"{did}.json").write_bytes(b" " * 5000)
    summaries, total, truncated = ReferenceStore(refs).summarize_dossiers(10, max_bytes=2000)
    # each read is capped at MAX_FILE_BYTES + 1 = 1001 bytes: two reads spend the budget
    assert [s.id for s in summaries] == ids[:2]
    assert all("larger than 1000 bytes" in (s.error or "") for s in summaries)
    assert total == 5 and truncated is True


def test_list_reads_summaries_without_validating_items(refs: Path) -> None:
    """Items are counted, not validated, and their licence flags are never under-reported."""
    from musicascript.references.store import DossierError

    d = _dossier(refs)
    p = refs / "dossiers" / f"{d.id}.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    # a hand edit: one item is no longer valid, and the stored summary drops a flag
    data["items"][0]["kind"] = "not-a-kind"
    data["items"][1]["license"]["no_derivatives"] = True
    data["licence_summary"]["non_commercial"] = False
    p.write_text(json.dumps(data), encoding="utf-8")
    (s,), _, _ = ReferenceStore(refs).summarize_dossiers(10)
    assert s.error is None and s.items == 2
    assert s.non_commercial is True and s.no_derivatives is True
    # the full read still validates everything
    with pytest.raises(DossierError):
        ReferenceStore(refs).load_dossier(d.id)


def test_list_summary_checks_the_top_level_fields(refs: Path) -> None:
    d = _dossier(refs)
    p = refs / "dossiers" / f"{d.id}.json"
    other = "dos-" + "2" * 16
    junk = "dos-" + "3" * 16
    (refs / "dossiers" / f"{other}.json").write_text(p.read_text(encoding="utf-8"), "utf-8")
    (refs / "dossiers" / f"{junk}.json").write_text('{"zzz_private": 1}', "utf-8")
    by_id = {s.id: s for s in ReferenceStore(refs).summarize_dossiers(10)[0]}
    assert by_id[d.id].error is None
    assert "does not match" in (by_id[other].error or "")
    assert by_id[junk].error and "zzz_private" not in by_id[junk].error


# ------------------------------------------------------------------ #230 symlinks
def _secret_target(tmp_path: Path) -> Path:
    target = tmp_path / "outside" / "private-target.json"
    target.parent.mkdir()
    target.write_text(json.dumps({"api_secret_key": "s3cr3t", "nested": {"x": 1}}), "utf-8")
    return target


def test_symlinked_dossier_file_is_refused_everywhere(
    client: TestClient, refs: Path, tmp_path: Path
) -> None:
    from musicascript.references.store import DossierError

    d = _dossier(refs)
    target = _secret_target(tmp_path)
    did = "dos-" + "4" * 16
    (refs / "dossiers" / f"{did}.json").symlink_to(target)
    # a symlink to a real dossier is refused too (never followed)
    real = refs / "dossiers" / f"{d.id}.json"
    moved = tmp_path / "outside" / "moved.json"
    real.rename(moved)
    real.symlink_to(moved)

    store = ReferenceStore(refs)
    assert store.dossier_ids() == []
    for bad in (did, d.id):
        with pytest.raises(DossierError) as e:
            store.load_dossier(bad)
        msg = str(e.value)
        assert "symlink" in msg
        for leak in ("api_secret_key", "nested", "private-target", "moved", "outside"):
            assert leak not in msg
        assert client.get(f"/dossiers/{bad}").status_code == 404

    body = client.get("/dossiers")
    assert body.json() == {"total": 0, "truncated": False, "dossiers": []}
    for leak in ("api_secret_key", "nested", "private-target", "s3cr3t"):
        assert leak not in body.text
    # a summary asked for by id is refused the same way, without reading
    summary, n = store.summarize_dossier(did)
    assert n == 0 and "symlink" in (summary.error or "")
    assert "api_secret_key" not in (summary.error or "")


def test_compose_refuses_a_symlinked_dossier_like_a_missing_one(
    client: TestClient, refs: Path, tmp_path: Path
) -> None:
    d = _dossier(refs)
    target = _secret_target(tmp_path)
    did = "dos-" + "6" * 16
    (refs / "dossiers" / f"{did}.json").symlink_to(target)
    r = client.post("/compose", json={"prompt": "x", "dossier": did})
    assert r.status_code == 404
    for leak in ("api_secret_key", "private-target", str(tmp_path)):
        assert leak not in r.text
    # a symlink to a real dossier gets the same 404
    real = refs / "dossiers" / f"{d.id}.json"
    moved = tmp_path / "outside" / "moved.json"
    real.rename(moved)
    real.symlink_to(moved)
    assert client.post("/compose", json={"prompt": "x", "dossier": d.id}).status_code == 404


def test_dangling_symlink_is_refused_not_reported_missing(refs: Path, tmp_path: Path) -> None:
    from musicascript.references.store import DossierError

    (refs / "dossiers").mkdir(parents=True)
    did = "dos-" + "5" * 16
    (refs / "dossiers" / f"{did}.json").symlink_to(tmp_path / "does-not-exist.json")
    with pytest.raises(DossierError, match="symlink"):
        ReferenceStore(refs).load_dossier(did)


def test_symlinked_dossiers_directory_is_refused_on_read(refs: Path, tmp_path: Path) -> None:
    from musicascript.references.store import DossierError

    elsewhere = tmp_path / "elsewhere"
    d = _dossier(tmp_path / "other-root")
    (tmp_path / "other-root" / "dossiers").rename(elsewhere)
    refs.mkdir(parents=True)
    (refs / "dossiers").symlink_to(elsewhere, target_is_directory=True)
    store = ReferenceStore(refs)
    assert store.dossier_ids() == []
    with pytest.raises(DossierError, match="must not be a symlink"):
        store.load_dossier(d.id)


def test_writers_do_not_follow_a_symlinked_dossier_file(refs: Path, tmp_path: Path) -> None:
    from musicascript.references.store import DossierError

    d = _dossier(refs)
    target = _secret_target(tmp_path)
    p = refs / "dossiers" / f"{d.id}.json"
    p.unlink()
    p.symlink_to(target)
    store = ReferenceStore(refs)
    with pytest.raises(DossierError, match="symlink"):
        store.open_dossier(d.request)
    with pytest.raises(DossierError, match="symlink"):
        store.append(d.id, [])
    with pytest.raises(DossierError, match="symlink"):
        store.find_dossier(d.request)
    assert json.loads(target.read_text("utf-8"))["api_secret_key"] == "s3cr3t"

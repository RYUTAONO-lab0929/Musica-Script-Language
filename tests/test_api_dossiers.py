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
    assert r.json() == {"total": 0, "dossiers": []}


def test_list_and_get_dossier(client: TestClient, refs: Path, tmp_path: Path) -> None:
    d = _dossier(refs)
    r = client.get("/dossiers")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    (s,) = body["dossiers"]
    assert s["id"] == d.id and s["items"] == 2 and s["non_commercial"] is True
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

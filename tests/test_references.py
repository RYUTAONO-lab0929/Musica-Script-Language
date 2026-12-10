"""Reference dossiers (#154, ADR-0008): models, schema, store, dedupe, licences, CLI.

All data here is synthetic: dataset ids, paths, URLs and quotes describe no real work.
"""

from __future__ import annotations

import datetime
import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from musicascript.cli import main
from musicascript.references import (
    Dossier,
    DossierError,
    ReferenceItem,
    ReferenceStore,
    RequestDescriptor,
    composition_licence,
    default_root,
    licence_summary,
    looks_like_local_path,
    parse_item_input,
)
from musicascript.references.models import iter_strings
from musicascript.references.schema import dossier_schema, schema_files
from musicascript.references.store import dump_json, load_dossier_file

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime.datetime(2026, 12, 9, 12, 0, tzinfo=datetime.UTC)
T1 = datetime.datetime(2026, 12, 10, 12, 0, tzinfo=datetime.UTC)

BY = {"id": "CC-BY-4.0", "non_commercial": False, "share_alike": False}
BY_NC_SA = {"id": "CC-BY-NC-SA-4.0", "non_commercial": True, "share_alike": True}
PD = {
    "id": "public-domain",
    "non_commercial": False,
    "share_alike": False,
    "attribution_required": False,
}


def piece(
    path: str = "scores/piece-001.krn", lic: dict[str, Any] = BY_NC_SA, **kw: Any
) -> dict[str, Any]:
    d: dict[str, Any] = {
        "kind": "corpus_piece",
        "source": {"type": "dataset", "dataset": "synthetic-corpus", "path": path},
        "license": lic,
        "retrieved_at": "2026-12-09T10:00:00Z",
        "sha256": "a" * 64,
        "features": {"meter": "3/4", "parts": 4, "interval_hist": {"m2": 0.31, "M2": 0.4}},
        "confidence": "high",
    }
    d.update(kw)
    return d


def web(quote: str = "a synthetic statement used only for testing", **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "kind": "web_fact",
        "source": {"type": "url", "url": "https://example.org/synthetic"},
        "license": BY,
        "retrieved_at": "2026-12-09T10:00:00Z",
        "excerpt": quote,
        "confidence": "medium",
    }
    d.update(kw)
    return d


def user_file(**kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "kind": "user_file",
        "source": {"type": "user", "filename": "sketch.mid"},
        "license": PD,
        "retrieved_at": "2026-12-09T10:00:00Z",
        "sha256": "b" * 64,
        "features": {"notes": 12},
        "confidence": "high",
    }
    d.update(kw)
    return d


def stat(**kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "kind": "corpus_stat",
        "source": {"type": "dataset", "dataset": "synthetic-corpus"},
        "license": BY_NC_SA,
        "retrieved_at": "2026-12-09T10:00:00Z",
        "features": {"pieces": 3, "share_cadence_pac": 0.5},
        "confidence": "medium",
    }
    d.update(kw)
    return d


REQ = RequestDescriptor(target="synthetic waltz", composer="Nobody", form="waltz")


def clock(*times: datetime.datetime) -> Any:
    it = iter(times)
    return lambda: next(it)


# ------------------------------------------------------------------ item identity
def test_item_id_is_stable_and_depends_on_source_and_content() -> None:
    a = ReferenceItem.create(**piece())
    assert a.id == ReferenceItem.create(**piece()).id
    assert re.fullmatch(r"ref-[0-9a-f]{24}", a.id)
    # metadata that is not part of the key does not change the id
    assert ReferenceItem.create(**piece(confidence="low", lic=BY)).id == a.id
    # source or content hash change it
    assert ReferenceItem.create(**piece(path="scores/piece-002.krn")).id != a.id
    assert ReferenceItem.create(**piece(sha256="c" * 64)).id != a.id
    # without a file hash the excerpt/features are the content
    w1, w2 = ReferenceItem.create(**web()), ReferenceItem.create(**web("another short quote"))
    assert w1.id != w2.id


def test_given_id_is_verified() -> None:
    a = ReferenceItem.create(**piece())
    assert ReferenceItem.model_validate(a.model_dump(mode="json")) == a
    bad = a.model_dump(mode="json") | {"id": "ref-" + "0" * 24}
    with pytest.raises(ValidationError, match="does not match its key"):
        ReferenceItem.model_validate(bad)
    with pytest.raises(ValueError, match="derived"):
        ReferenceItem.create(**piece(), id=a.id)


@pytest.mark.parametrize(
    ("fields", "msg"),
    [
        (piece(source={"type": "url", "url": "https://example.org/x"}), "need a 'dataset' source"),
        (piece(path=None), "corpus_piece needs a path"),
        (web(excerpt=None), "needs a short quote"),
        (web(" ".join(["word"] * 16)), "15 words"),
        (user_file(sha256=None), "need the file's sha256"),
        (stat(features={}), "excerpt or derived features"),
        (piece(license={"id": "CC-BY-4.0"}), "non_commercial"),
        (piece(retrieved_at="2026-12-09T10:00:00"), "timezone"),
        (piece(features={"x": "y" * 20000}), "exceed"),
    ],
)
def test_item_rules(fields: dict[str, Any], msg: str) -> None:
    with pytest.raises(ValueError, match=msg):
        ReferenceItem.create(**fields)


# --------------------------------------------------------- no absolute local paths
@pytest.mark.parametrize(
    "path",
    [
        "/Users/someone/corpus/a.krn",
        "/Volumes/SSD/a.krn",
        "~/corpus/a.krn",
        "C:/corpus/a.krn",
        "C:\\corpus\\a.krn",
        "scores/../../etc/passwd",
        "./a.krn",
        "scores//a.krn",
        "scores/",
    ],
)
def test_dataset_path_must_be_relative_and_normalised(path: str) -> None:
    with pytest.raises(ValueError):
        ReferenceItem.create(**piece(path=path))


def test_dataset_path_schema_pattern_agrees_with_validator() -> None:
    s = dossier_schema()["$defs"]["DatasetSource"]["properties"]["path"]["pattern"]
    pat = re.compile(s)
    for ok in ("a.krn", "scores/piece-001.krn", "x/y/z.mei", "a..b/c"):
        assert pat.match(ok), ok
        ReferenceItem.create(**piece(path=ok))
    for bad in ("/a", "~/a", "C:/a", "a/../b", "./a", "a//b", "a/", "a\\b"):
        assert not pat.match(bad), bad


@pytest.mark.parametrize(
    "fields",
    [
        piece(features={"origin": "/Users/someone/corpus/a.krn"}),
        piece(features={"/home/someone/x": 1}),
        piece(title="copied from ~/Music/a.mid"),
        web("see file:///tmp/x"),
        user_file(source={"type": "user", "filename": "/Users/x/sketch.mid"}),
        user_file(source={"type": "user", "filename": "C:sketch.mid"}),
    ],
)
def test_no_absolute_local_path_anywhere(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ReferenceItem.create(**fields)


def test_local_path_detector() -> None:
    assert looks_like_local_path("/Users/a/b")
    assert looks_like_local_path("at D:\\data")
    assert looks_like_local_path("\\\\server\\share\\x")
    assert not looks_like_local_path("https://example.org/Users/a")
    assert not looks_like_local_path("3/4 meter, ratio 5:4")
    with pytest.raises(ValueError):
        RequestDescriptor(target="/Users/someone/score.xml")


def test_saved_files_contain_no_absolute_path(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path / "lib", clock=clock(T0, T1))
    d, _ = store.open_dossier(REQ)
    store.append(d.id, [ReferenceItem.create(**f) for f in (piece(), web(), user_file(), stat())])
    files = list((tmp_path / "lib").rglob("*.json"))
    assert len(files) == 5  # 1 dossier + 4 pooled items
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert str(tmp_path) not in text
        assert not [s for s in iter_strings(json.loads(text)) if looks_like_local_path(s)]


# ------------------------------------------------------------------ licences
def test_licence_flags_propagate() -> None:
    a = ReferenceItem.create(**piece())  # NC + SA
    b = ReferenceItem.create(**web())  # BY
    c = ReferenceItem.create(**user_file())  # PD
    s = licence_summary([b, c])
    assert not s.non_commercial and not s.share_alike and s.attribution_required
    s = licence_summary([a, b, c])
    assert s.non_commercial and s.share_alike
    assert s.restricted_by["non_commercial"] == [a.id]
    assert s.licences == ["CC-BY-4.0", "CC-BY-NC-SA-4.0", "public-domain"]

    d = Dossier.build(REQ, [a, b, c], created_at=T0)
    assert d.licence_summary == s
    # a composition inherits only the flags of the items it uses
    assert not composition_licence(d, [b.id, c.id]).non_commercial
    used = composition_licence(d, [a.id])
    assert used.non_commercial and used.share_alike
    with pytest.raises(KeyError):
        composition_licence(d, ["ref-" + "0" * 24])


def test_dossier_rejects_tampered_licence_summary() -> None:
    d = Dossier.build(REQ, [ReferenceItem.create(**piece())], created_at=T0)
    data = d.model_dump(mode="json")
    data["licence_summary"]["non_commercial"] = False
    with pytest.raises(ValidationError, match="licence_summary"):
        Dossier.model_validate(data)


# ------------------------------------------------------------------ dossiers
def test_dossier_id_from_normalised_request() -> None:
    a = RequestDescriptor(target="Synthetic  Waltz", composer="nobody", form="WALTZ")
    assert (
        a.dossier_id()
        == RequestDescriptor(target="synthetic waltz", composer="Nobody", form="waltz").dossier_id()
    )
    assert a.dossier_id() != RequestDescriptor(target="synthetic waltz").dossier_id()
    with pytest.raises(ValueError, match="at least one"):
        RequestDescriptor()


def test_content_hash_is_reproducible_and_ignores_timestamps() -> None:
    items = [ReferenceItem.create(**f) for f in (piece(), web(), stat())]
    d1 = Dossier.build(REQ, items, created_at=T0)
    d2 = Dossier.build(REQ, list(reversed(items)), created_at=T1)
    assert d1.content_hash == d2.content_hash
    assert [i.id for i in d1.items] == sorted(i.id for i in items)
    d3 = Dossier.build(REQ, items[:2], created_at=T0)
    assert d3.content_hash != d1.content_hash
    data = d1.model_dump(mode="json")
    data["items"][0]["confidence"] = "low"
    with pytest.raises(ValidationError, match="content_hash"):
        Dossier.model_validate(data)


def test_schema_round_trip_and_committed_schema() -> None:
    d = Dossier.build(
        REQ,
        [ReferenceItem.create(**f) for f in (piece(), web(), user_file(), stat())],
        created_at=T0,
    )
    text = dump_json(d)
    back = Dossier.model_validate(json.loads(text))
    assert back == d and dump_json(back) == text
    for name, expected in schema_files().items():
        f = ROOT / "schemas" / name
        assert f.exists(), "run: uv run python -m musicascript.references.schema schemas/"
        assert f.read_text(encoding="utf-8") == expected, f"schema drift in {name}"
    s = dossier_schema()
    assert s["x-format-version"] == "0.1.0" and s["additionalProperties"] is False
    kinds = s["$defs"]["ReferenceItem"]["properties"]["kind"]["enum"]
    assert kinds == ["corpus_piece", "corpus_stat", "web_fact", "user_file"]


def test_unknown_fields_rejected() -> None:
    data = Dossier.build(REQ, [], created_at=T0).model_dump(mode="json")
    with pytest.raises(ValidationError):
        Dossier.model_validate(data | {"extra": 1})


# ------------------------------------------------------------------ store
def test_default_root_follows_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("MUSICASCRIPT_REFERENCES", raising=False)
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    assert default_root() == tmp_path / "home" / "references"
    monkeypatch.setenv("MUSICASCRIPT_REFERENCES", str(tmp_path / "ssd" / "refs"))
    assert default_root() == tmp_path / "ssd" / "refs"
    monkeypatch.delenv("MUSICASCRIPT_REFERENCES")
    monkeypatch.delenv("MUSICASCRIPT_HOME")
    assert default_root() == Path.home() / ".musicascript" / "references"


def _fake_checkout(base: Path, git: str | None) -> Path:
    """A minimal MusicaScript source tree (`src/musicascript/`).

    `git` is "dir" (a clone), "file" (a `git worktree`, whose `.git` is a file) or None
    (a `git archive` / sdist copy).
    """
    (base / "src" / "musicascript").mkdir(parents=True)
    if git == "dir":
        (base / ".git").mkdir()
    elif git == "file":
        (base / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
    return base


@pytest.mark.parametrize("git", ["dir", "file", None], ids=["clone", "worktree", "no-git"])
def test_root_inside_checkout_guard(tmp_path: Path, git: str | None) -> None:
    # Builds its own tree so it does not depend on ROOT being a git working tree (#248):
    # a `git archive` or unpacked sdist copy has no `.git`.
    repo = _fake_checkout(tmp_path / "repo", git)
    root = repo / "out" / "refs"
    store = ReferenceStore(root, clock=clock(T0))
    if git:
        with pytest.raises(DossierError, match="checkout"):
            store.open_dossier(REQ)
        assert not root.exists()
    else:
        _, created = store.open_dossier(REQ)
        assert created and root.is_dir()


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="needs a git checkout (#248)")
def test_root_inside_this_checkout_is_refused() -> None:
    store = ReferenceStore(ROOT / "out" / "refs-should-not-exist")
    with pytest.raises(DossierError, match="checkout"):
        store.open_dossier(REQ)
    assert not (ROOT / "out" / "refs-should-not-exist").exists()


def test_same_request_reuses_dossier(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path, clock=clock(T0, T1))
    d1, created1 = store.open_dossier(REQ)
    d2, created2 = store.open_dossier(
        RequestDescriptor(target="SYNTHETIC waltz", composer="nobody", form="Waltz")
    )
    assert created1 and not created2 and d1 == d2
    assert store.dossier_ids() == [d1.id]


def test_append_dedupes_and_accumulates(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path, clock=clock(T0, T1, T1, T1))
    d, _ = store.open_dossier(REQ)
    p, w = ReferenceItem.create(**piece()), ReferenceItem.create(**web())
    d1, rep = store.append(d.id, [p, w, p])
    assert (rep.count("added"), rep.count("duplicate")) == (2, 1)
    assert [i.id for i in d1.items] == sorted([p.id, w.id])
    assert d1.updated_at == T1 and d1.created_at == T0
    before = store.dossier_path(d.id).read_bytes()
    d2, rep = store.append(d.id, [w])
    assert rep.count("duplicate") == 1 and d2 == d1
    assert store.dossier_path(d.id).read_bytes() == before  # nothing rewritten
    # a second dossier reuses pooled items without re-fetching anything
    other, _ = store.open_dossier(RequestDescriptor(period="synthetic period"))
    d3, rep = store.append(other.id, [store.load_item(p.id)])
    assert rep.count("added") == 1 and d3.items == [p]
    assert store.item_ids() == sorted([p.id, w.id])


def test_restrictions_only_accumulate(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path)
    open_item = ReferenceItem.create(**piece(lic=BY))
    nc_item = ReferenceItem.create(**piece(lic=BY_NC_SA))
    assert open_item.id == nc_item.id
    store.add_items([open_item])
    d, _ = store.open_dossier(REQ)
    store.append(d.id, [open_item])
    d2, rep = store.append(d.id, [nc_item])
    assert rep.results[0].outcome == "merged"
    assert d2.licence_summary.non_commercial and d2.licence_summary.share_alike
    assert store.load_item(open_item.id).license.non_commercial
    # adding the permissive statement again does not lift the restriction
    d3, rep = store.append(d.id, [open_item])
    assert d3.licence_summary.non_commercial and rep.results[0].outcome == "duplicate"


def test_pool_add_and_invalid_files(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path)
    rep = store.add_items([ReferenceItem.create(**web()), ReferenceItem.create(**web())])
    assert (rep.count("added"), rep.count("duplicate")) == (1, 1)
    d, _ = store.open_dossier(REQ)
    # hand edits that break an invariant are reported, not trusted
    p = store.dossier_path(d.id)
    data = json.loads(p.read_text())
    data["content_hash"] = "0" * 64
    p.write_text(json.dumps(data))
    with pytest.raises(DossierError, match="content_hash"):
        store.load_dossier(d.id)
    p.write_text('{"a": NaN}')
    with pytest.raises(DossierError, match="non-finite"):
        load_dossier_file(p)
    assert store.list_dossiers()[0].error
    with pytest.raises(DossierError, match="not a dossier id"):
        store.dossier_path("../../etc/passwd")
    with pytest.raises(DossierError, match="no dossier"):
        store.append("dos-" + "0" * 16, [])


def test_parse_item_input_errors() -> None:
    with pytest.raises(DossierError, match="object"):
        parse_item_input([1])
    with pytest.raises(DossierError, match="item"):
        parse_item_input({"kind": "web_fact"})


# ------------------------------------------------------------------ CLI
def _run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_new_add_list_show(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = str(tmp_path / "lib")
    code, out, _ = _run(capsys, "ref", "--root", root, "new", "--target", "synthetic waltz")
    assert code == 0
    created = json.loads(out)
    assert created["created"] and created["items"] == 0
    did = created["id"]
    code, out, _ = _run(capsys, "ref", "--root", root, "new", "--target", "Synthetic Waltz")
    assert json.loads(out) == created | {"created": False}

    f = tmp_path / "items.json"
    f.write_text(json.dumps([piece(), web()]))
    code, out, _ = _run(capsys, "ref", "--root", root, "add-item", str(f), "--dossier", did)
    rep = json.loads(out)
    assert code == 0 and rep["added"] == 2 and rep["target"] == did
    code, out, _ = _run(capsys, "ref", "--root", root, "add-item", str(f), "--dossier", did)
    assert json.loads(out)["duplicate"] == 2

    f2 = tmp_path / "one.json"
    f2.write_text(json.dumps(user_file()))
    code, out, _ = _run(capsys, "ref", "--root", root, "add-item", str(f2))
    assert code == 0 and json.loads(out)["target"] == "pool"

    code, out, _ = _run(capsys, "ref", "--root", root, "list")
    assert code == 0 and did in out and "NC,SA" in out and root not in out
    code, out, _ = _run(capsys, "ref", "--root", root, "list", "--json")
    rows = json.loads(out)
    assert rows[0]["items"] == 2 and rows[0]["non_commercial"] is True
    code, out, _ = _run(capsys, "ref", "--root", root, "list", "--items")
    assert len(out.split()) == 3

    code, out, _ = _run(capsys, "ref", "--root", root, "show", did)
    shown = Dossier.model_validate(json.loads(out))
    assert shown.id == did and len(shown.items) == 2 and root not in out
    code, out, _ = _run(capsys, "ref", "--root", root, "show", shown.items[0].id)
    assert code == 0 and json.loads(out)["id"] == shown.items[0].id


def test_cli_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = str(tmp_path / "lib")
    code, _, err = _run(capsys, "ref", "--root", root, "show", "dos-" + "0" * 16)
    assert code == 1 and "no dossier" in err
    code, _, _ = _run(capsys, "ref", "--root", root, "show", "nonsense")
    assert code == 2
    code, _, _ = _run(capsys, "ref", "--root", root, "new")
    assert code == 2
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(piece(path="/Users/someone/a.krn")))
    code, _, err = _run(capsys, "ref", "--root", root, "add-item", str(bad))
    assert code == 1 and "relative" in err
    assert not (tmp_path / "lib" / "items").exists()


# ------------------------------------------------- note-friendly names (#158 later)
def test_slugs_titles_and_generated_marker() -> None:
    from musicascript.references import safe_slug

    p = ReferenceItem.create(**piece(composer="Nobody", generated=True))
    assert p.slug == p.id and re.fullmatch(r"[a-z0-9-]+", p.slug)
    assert p.display_title == "piece-001.krn" and p.composer == "Nobody" and p.generated
    # composer and generated are not part of the key
    assert (
        ReferenceItem.create(**piece()).id == p.id and not ReferenceItem.create(**piece()).generated
    )
    assert ReferenceItem.create(**stat()).display_title == "synthetic-corpus (statistics)"
    assert ReferenceItem.create(**web(title="A title")).display_title == "A title"
    d = Dossier.build(REQ, [p], created_at=T0)
    assert d.slug == d.id and d.display_title == "waltz · Nobody · synthetic waltz"
    assert safe_slug("Guillaume de Machaut") == "guillaume-de-machaut"
    assert safe_slug("a/b\\c:d?*") == "a-b-c-d"
    assert safe_slug("武満 徹") == "武満-徹"
    assert safe_slug("///") == "untitled"
    assert "/" not in safe_slug("../../x") and ".." not in safe_slug("../../x")


# ------------------------------------------------------- review fixes (PR #162)
def test_build_merges_conflicting_duplicates_restrictively() -> None:
    loose = ReferenceItem.create(**piece(lic=BY))
    strict = ReferenceItem.create(**piece(lic=BY_NC_SA))
    assert loose.id == strict.id
    for order in ([loose, strict], [strict, loose]):
        d = Dossier.build(REQ, order, created_at=T0)
        assert len(d.items) == 1
        assert d.licence_summary.non_commercial and d.licence_summary.share_alike


def test_save_dossier_never_loosens_against_pool(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path)
    strict = ReferenceItem.create(**piece(lic=BY_NC_SA))
    loose = ReferenceItem.create(**piece(lic=BY))
    store.add_items([strict])
    req2 = RequestDescriptor(period="synthetic period")
    saved, _ = store.save_dossier(Dossier.build(req2, [loose], created_at=T0))
    assert saved.licence_summary.non_commercial
    again = store.load_dossier(saved.id)
    assert again.licence_summary.non_commercial and again.licence_summary.share_alike
    assert store.load_item(strict.id).license.non_commercial


def test_hand_loosened_pool_file_does_not_loosen_dossier(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path)
    strict = ReferenceItem.create(**piece(lic=BY_NC_SA))
    d, _ = store.open_dossier(REQ)
    store.append(d.id, [strict])
    # hand edit: loosen the pooled copy (still a valid file)
    p = store.item_path(strict.id)
    data = json.loads(p.read_text())
    data["license"] |= {"non_commercial": False, "share_alike": False}
    p.write_text(json.dumps(data))
    d2, rep = store.append(d.id, [ReferenceItem.create(**piece(lic=BY))])
    assert d2.licence_summary.non_commercial
    assert "looser licence" in rep.results[0].note
    assert store.load_item(strict.id).license.non_commercial  # pool restored


@pytest.mark.parametrize(
    "quote",
    [
        "あ" * 300,
        "あ" * 31,  # 16 word units
        "\u200b".join(["word"] * 40),
        "-".join(["word"] * 40),
        "/".join(["word"] * 16),
        "x" * 121,
    ],
)
def test_web_quote_limit_cannot_be_bypassed(quote: str) -> None:
    with pytest.raises(ValueError, match="web_fact quotes are limited"):
        ReferenceItem.create(**web(quote))


def test_web_quote_limit_accepts_short_quotes() -> None:
    from musicascript.references.models import quote_words

    ReferenceItem.create(**web("あ" * 30))
    ReferenceItem.create(**web(" ".join(["word"] * 15)))
    ReferenceItem.create(**web("well-known, don't-miss phrasing"))
    assert quote_words("don't stop") == 2 and quote_words("a-b c") == 3


@pytest.mark.parametrize(
    "text",
    [
        "/data/corpus/x.mid",
        "/usr/share/x",
        "/nix/store/a",
        "/Applications/X.app",
        "/System/x",
        "/workspace/a",
        "//Users/me",
        "/./Users/me",
        "src:/Users/me/a",
        "<p>/Users/me</p>",
        "$HOME/x",
        "${HOME}/x",
        "%USERPROFILE%\\x",
        "~/a",
        "~user/a",
        "c:/x",
        "file:///tmp/x",
        "FILE:/x",
        "see (/opt/x)",
    ],
)
def test_path_detector_rejects(text: str) -> None:
    assert looks_like_local_path(text)
    with pytest.raises(ValueError):
        ReferenceItem.create(**piece(features={"note": text}))


@pytest.mark.parametrize(
    "text",
    [
        "https://example.org/Users/a",
        "http://x.org/a/b/c",
        "https://example.org/a?b=/c/d",
        "scores/piece-001.krn",
        "a/b/c",
        "3/4",
        "I/V/vi",
        "and/or",
        "2026/12/09",
        "x - y / z",
        "C:",
        "50%",
    ],
)
def test_path_detector_accepts(text: str) -> None:
    assert not looks_like_local_path(text)
    ReferenceItem.create(**piece(features={"note": text}))


def test_symlinked_store_entries_refused(tmp_path: Path) -> None:
    root, elsewhere = tmp_path / "lib", tmp_path / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    (root / "items").symlink_to(elsewhere)
    with pytest.raises(DossierError, match="symlink"):
        ReferenceStore(root).add_items([ReferenceItem.create(**web())])
    (root / "items").unlink()
    (root / ".lock").symlink_to(elsewhere / "lock")
    with pytest.raises(DossierError, match="symlink"):
        ReferenceStore(root).open_dossier(REQ)
    assert not list(elsewhere.iterdir())


def test_validation_messages_are_one_line_per_field_without_input() -> None:
    long_key = "k" * 200
    with pytest.raises(DossierError) as ei:
        parse_item_input(piece(confidence="sure", features={long_key: [1, {"a": object}]}))
    msg = str(ei.value)
    assert "input_value" not in msg and "errors.pydantic.dev" not in msg
    for line in msg.splitlines():
        assert line.startswith("item: ") and len(line) < 400


def test_cli_new_invalid_fields(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = str(tmp_path / "lib")
    code, _, err = _run(capsys, "ref", "--root", root, "new", "--composer", "x" * 300)
    assert code == 2
    assert err.startswith("error: request: composer: ")
    assert "input_value" not in err and "pydantic.dev" not in err and "x" * 300 not in err
    code, _, err = _run(capsys, "ref", "--root", root, "new", "--target", "/Users/a/b.xml")
    assert code == 2 and "/Users" not in err


def test_cli_oserror_has_no_traceback_or_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # root is a regular file: creating directories under it fails with an OSError
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    code, out, err = _run(capsys, "ref", "--root", str(blocker), "new", "--form", "waltz")
    assert code == 1 and err.startswith("error: ") and str(tmp_path) not in err
    assert "Traceback" not in err
    # dossiers/ is a file: listing it fails
    root = tmp_path / "lib"
    root.mkdir()
    (root / "dossiers").write_text("")
    (root / "dossiers.json").write_text("")
    code, _, err = _run(capsys, "ref", "--root", str(root), "new", "--form", "waltz")
    assert code == 1 and str(tmp_path) not in err
    # unreadable input file
    code, _, err = _run(capsys, "ref", "--root", str(root), "add-item", str(tmp_path / "nope.json"))
    assert code == 1 and str(tmp_path) not in err


def test_cli_permission_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import os

    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    root = tmp_path / "lib"
    (root / "dossiers").mkdir(parents=True)
    (root / "dossiers").chmod(0o000)
    try:
        code, _, err = _run(capsys, "ref", "--root", str(root), "list")
        assert code == 1 and err.startswith("error: ") and str(tmp_path) not in err
    finally:
        (root / "dossiers").chmod(0o700)


# ------------------------------------------------------- review follow-ups (#167)
@pytest.mark.parametrize(
    "text",
    [
        # real paths are still caught
        "/Users/x/y",
        "/Users/x",
        "~/x",
        "C:\\x",
        "\\\\srv\\s",
        "/Volumes/X/y",
        "/Users/./me",
        "/Users/.ssh",
        "/Users/)/me",
        "/bɑːx/y",
        # glued onto a URL, or behind a scheme that is not a web URL
        "https://e.org/x,/Users/me/a",
        "https://e.org/x;/Users/me/a",
        "https://e.org/x|/Users/me/a",
        "https://e.org/x(/Users/me)/a",
        "https://e.org/x\\\\srv\\s",
        "a://Users/me/a",
        "smb://srv/share/x",
        # relative backslash paths that climb out still name a user
        "..\\..\\Users\\me",
        "..\\Users\\me",
        # JSON-escaped slashes
        "\\/Users/x",
        "\\/Users\\/x",
        "\\\\/Users/x",
        "https:\\/\\/e.org\\/x,\\/Users\\/me",
        # a ratio followed by more path is a home path
        "~5/8/x",
        "~5/8.x",
    ],
)
def test_path_detector_still_rejects(text: str) -> None:
    assert looks_like_local_path(text)
    with pytest.raises(ValueError):
        ReferenceItem.create(**piece(features={"note": text}))


@pytest.mark.parametrize(
    "text",
    [
        "Bach (/bɑːx/)",
        "Schumann /ˈʃuːmɑːn/, a composer",
        "vowels [/i/ /u/]",
        "the vowel /i/.",
        "/bɑːx/) and /ˈʃuː/!",
        "~5/8",
        "about ~3.5/4 of the bar.",
        "https://en.wikipedia.org/wiki/Bach_(disambiguation)",
        "https://e.org/wiki/Fugue_(music)/history",
        "git+https://e.org/a/b",
        "https:\\/\\/e.org\\/a\\/b",
    ],
)
def test_path_detector_accepts_pronunciations_ratios_and_urls(text: str) -> None:
    assert not looks_like_local_path(text)
    ReferenceItem.create(**piece(features={"note": text}))


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("संगीत की दुनिया", 3),  # Devanagari vowel signs (Mn/Mc) no longer split words
        ("n\u0308ice tu\u0331ne", 2),  # decomposed Latin with no precomposed form
        ("cafe\u0301 au lait", 3),
        ("a-b c", 3),
        ("\u0301a b", 2),  # a leading mark is not a word
        ("ก\u0e31ก\u0e31ก", 3),  # Thai keeps the stricter split
        ("नमस्ते दुनिया", 2),
        # invisible (default-ignorable) marks still separate words
        ("word͏" * 16, 16),  # combining grapheme joiner
        ("word️" * 16, 16),  # VS16
        ("word\U000e01ef" * 16, 16),  # VS256
        ("word᠋" * 16, 16),  # Mongolian free variation selector
        ("word\u17b4" * 16, 16),  # Khmer vowel inherent AQ
        ("word\u17b5" * 16, 16),  # Khmer vowel inherent AA
    ],
)
def test_quote_words_with_combining_marks(text: str, words: int) -> None:
    from musicascript.references.models import quote_words

    assert quote_words(text) == words


@pytest.mark.parametrize("mark", ["\u034f", "\ufe0f", "\U000e01ef", "\u180b", "\u17b4", "\u17b5"])
def test_invisible_marks_cannot_bypass_the_word_limit(mark: str) -> None:
    with pytest.raises(ValueError, match="15 words"):
        ReferenceItem.create(**web(("word" + mark) * 16))


def test_hindi_quote_of_15_words_is_accepted() -> None:
    quote = " ".join(["संगीत"] * 15)
    ReferenceItem.create(**web(quote))
    with pytest.raises(ValueError, match="15 words"):
        ReferenceItem.create(**web(quote + " संगीत"))


def test_licence_id_only_difference_is_a_duplicate(tmp_path: Path) -> None:
    from musicascript.references.models import merge_item

    cc0 = {"id": "CC0", "non_commercial": False, "share_alike": False}
    other = {"id": "NC", "non_commercial": False, "share_alike": False}
    a = ReferenceItem.create(**piece(lic=cc0))
    b = ReferenceItem.create(**piece(lic=other))
    merged, res = merge_item(a, b)
    assert res.outcome == "duplicate" and merged == a
    assert "license" in res.note
    store = ReferenceStore(tmp_path)
    store.add_items([a])
    d, _ = store.open_dossier(REQ)
    store.append(d.id, [a])
    d2, rep = store.append(d.id, [b])
    assert rep.results[0].outcome == "duplicate"
    assert d2.licence_summary.licences == ["CC0"]
    assert store.load_item(a.id).license.id == "CC0"


def test_stricter_statement_keeps_its_id_and_disjoint_ones_combine() -> None:
    from musicascript.references.models import merge_item

    nc = {"id": "X-NC", "non_commercial": True, "share_alike": False}
    sa = {"id": "X-SA", "non_commercial": False, "share_alike": True}
    loose = ReferenceItem.create(**piece(lic=BY))
    strict = ReferenceItem.create(**piece(lic=BY_NC_SA))
    merged, res = merge_item(loose, strict)
    assert res.outcome == "merged" and merged.license.id == "CC-BY-NC-SA-4.0"
    # the stricter existing statement is kept as it is
    assert merge_item(strict, loose) == (strict, merge_item(strict, loose)[1])
    assert merge_item(strict, loose)[1].outcome == "duplicate"
    # each sets a flag the other lacks: both flags, combined id
    a, b = ReferenceItem.create(**piece(lic=nc)), ReferenceItem.create(**piece(lic=sa))
    merged, res = merge_item(a, b)
    assert res.outcome == "merged" and merged.license.id == "X-NC + X-SA"
    assert merged.license.non_commercial and merged.license.share_alike


def test_store_all_lists_the_public_api() -> None:
    import musicascript.references.store as store_mod

    for name in ("ReferenceStore", "DossierError", "AddReport", "DossierSummary", "merge_item"):
        assert name in store_mod.__all__
    assert all(hasattr(store_mod, n) for n in store_mod.__all__)
    defined_here = {
        n
        for n, v in vars(store_mod).items()
        if not n.startswith("_") and getattr(v, "__module__", None) == store_mod.__name__
    }
    assert defined_here <= set(store_mod.__all__)

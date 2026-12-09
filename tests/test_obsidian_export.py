"""`musica ref export-obsidian` (#158): layout, safety on re-runs, links, licences, paths.

Everything here is synthetic (tmp dirs, a synthetic store and MANIFEST); the real vault on
the external SSD is never used.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from musicascript.cli import main
from musicascript.references import ReferenceItem, ReferenceStore, RequestDescriptor
from musicascript.references.models import dataset_id_matches, looks_like_local_path
from musicascript.references.obsidian import (
    DatasetLink,
    ExportError,
    Links,
    export_obsidian,
    md,
    unescaped,
)
from musicascript.references.vault_data import (
    ComposerData,
    NameRegistry,
    composer_data,
    note_name,
    vault_data,
)
from musicascript.references.vault_writer import (
    VaultWriter,
    WriteReport,
    front_matter_fields,
    is_generated,
)

T0 = datetime.datetime(2026, 12, 9, 12, 0, tzinfo=datetime.UTC)
NC_SA = {"id": "CC-BY-NC-SA-4.0", "non_commercial": True, "share_alike": True}
BY = {"id": "CC-BY-4.0", "non_commercial": False, "share_alike": False}

MANIFEST: dict[str, Any] = {
    "description": "synthetic",
    "updated_at": "2026-12-09T03:22:15+00:00",
    "sources": [
        {
            "name": "dcml/synth_suites",
            "url": "https://example.org/synth_suites",
            "local_path": "dcml/synth_suites/",
            "licence_name": "CC BY-NC-SA 4.0",
            "licence_url": "https://example.org/licence",
            "non_commercial": True,
            "share_alike": True,
            "retrieved_at": "2026-12-09T03:15:20+00:00",
            "composers": ["Bach", "Schumann (Robert & Clara)", "et al."],
            "notes": "Synthetic corpus for tests",
            "commit": "0" * 40,
            "file_counts_by_ext": {"tsv": 3, "mscx": 5, "gitignore": 1},
            "size_bytes": 4096,
            "status": "done",
        },
        {
            "name": "openscore/synth_lieder",
            "url": "https://example.org/synth_lieder",
            "local_path": "/Users/someone/corpora/openscore/synth_lieder/",
            "licence_name": "CC0 1.0",
            "non_commercial": False,
            "share_alike": False,
            "retrieved_at": "2026-12-09T03:16:00+00:00",
            "composers": ["CON", "A/B", "A:B", "Nobody Known"],
            "notes": "copied from /Users/someone/Downloads/x",
            "size_bytes": 10,
            "status": "done",
        },
    ],
}


def write_manifest(root: Path, manifest: dict[str, Any] = MANIFEST) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def piece(path: str = "scores/s-001.mscx", **kw: Any) -> ReferenceItem:
    d: dict[str, Any] = {
        "kind": "corpus_piece",
        "source": {"type": "dataset", "dataset": "dcml-synth_suites", "path": path},
        "license": NC_SA,
        "retrieved_at": "2026-12-09T10:00:00Z",
        "sha256": "a" * 64,
        "title": "Synthetic Suite No. 1",
        "composer": "Bach",
        "features": {"meter": "3/4", "parts": 2},
        "confidence": "high",
        "generated": True,
    }
    d.update(kw)
    return ReferenceItem.create(**d)


def web(quote: str = "a synthetic statement used only for testing") -> ReferenceItem:
    return ReferenceItem.create(
        kind="web_fact",
        source={"type": "url", "url": "https://example.org/synthetic"},
        license=BY,
        retrieved_at="2026-12-09T10:00:00Z",
        excerpt=quote,
        composer="Unknown Person",
        confidence="medium",
    )


def user_file() -> ReferenceItem:
    return ReferenceItem.create(
        kind="user_file",
        source={"type": "user", "filename": "sketch.mid"},
        license={"id": "own", "non_commercial": False, "share_alike": False},
        retrieved_at="2026-12-09T10:00:00Z",
        sha256="b" * 64,
        features={"notes": 12},
        confidence="high",
    )


def make_store(root: Path) -> ReferenceStore:
    store = ReferenceStore(root, clock=lambda: T0)
    d, _ = store.open_dossier(RequestDescriptor(composer="Bach", form="suite"))
    store.append(d.id, [piece(), web(), user_file()])
    store.add_items([piece(path="scores/s-002.mscx", sha256="c" * 64, title="CON")])
    return store


def snapshot(vault: Path) -> dict[str, bytes]:
    return {
        unicodedata.normalize("NFC", p.relative_to(vault).as_posix()): p.read_bytes()
        for p in sorted(vault.rglob("*"))
        if p.is_file()
    }


@pytest.fixture()
def env(tmp_path: Path) -> tuple[Path, ReferenceStore, Path]:
    vault = tmp_path / "vault"
    store = make_store(tmp_path / "refs")
    corpora = write_manifest(tmp_path / "corpora")
    return vault, store, corpora


# ------------------------------------------------------------------- data files
def test_data_files_load_and_normalise() -> None:
    cd = composer_data()
    assert cd.normalise("Bach") == ["J.S. Bach"]
    assert cd.normalise("Schumann (Robert & Clara)") == ["Robert Schumann", "Clara Schumann"]
    assert cd.normalise("Hindustani classical (raga bandish compositions)") == [
        "Hindustani classical"
    ]
    assert cd.normalise("et al.") == [] and cd.normalise("  ") == []
    assert cd.era_of("J.S. Bach") == "バロック" and cd.era_of("Nobody") == cd.other_era
    assert cd.era_names[-1] == "その他"
    assert vault_data().category_label("dcml") == "DCML（和声分析つき楽譜）"
    assert vault_data().category_label("unknown") == "unknown"


def test_composer_data_rejects_composer_in_two_eras() -> None:
    with pytest.raises(ValueError, match="two eras"):
        ComposerData.model_validate(
            {
                "version": 1,
                "other_era": "x",
                "eras": [{"name": "a", "composers": ["C"]}, {"name": "b", "composers": ["C"]}],
            }
        )


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("J.S. Bach", "J.S. Bach"),
        ("Gregorian / medieval plainchant", "Gregorian - medieval plainchant"),
        ("CON", "CON_"),
        ("nul.txt", "nul_.txt"),
        ("com1", "com1_"),
        ("CONCERTO", "CONCERTO"),
        ("...hidden", "hidden"),
        ("trailing. ", "trailing"),
        ("a#b^c[d]|e", "a-b-c-d--e"),
        ("50%% $x", "50-- -x"),
        ("", "untitled"),
        ("x" * 300, "x" * 200),
        ("あ" * 100, "あ" * 66),
    ],
)
def test_note_name(raw: str, want: str) -> None:
    assert note_name(raw) == want


def test_name_registry_keeps_names_unique_ignoring_case() -> None:
    r = NameRegistry()
    assert r.claim("composer", "A/B", "A/B") == "A-B"
    assert r.claim("composer", "A:B", "A:B") == "A-B (2)"
    assert r.claim("dataset", "a-b", "a-b") == "a-b (3)"
    assert r.claim("composer", "A/B", "A/B") == "A-B"


# --------------------------------------------------------------------- layout
def test_layout_and_japanese_folders(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    res = export_obsidian(vault, store, corpora)
    assert res.report.errors == []
    files = set(snapshot(vault))
    for rel in [
        "ホーム.md",
        "データ集/DCML（和声分析つき楽譜）/dcml - synth_suites.md",
        "データ集/DCML（和声分析つき楽譜）/DCML（和声分析つき楽譜）.md",
        "データ集/OpenScore（楽譜）/openscore - synth_lieder.md",
        "作曲家/バロック/J.S. Bach.md",
        "作曲家/ロマン派/Robert Schumann.md",
        "作曲家/ロマン派/Clara Schumann.md",
        "作曲家/その他/CON_.md",
        "作曲家/その他/A-B.md",
        "作曲家/その他/A-B (2).md",
        "作曲家/その他/Unknown Person.md",  # composer known only from the library
        "時代/バロック.md",
        "時代/その他.md",
        "ライセンス/CC BY-NC-SA 4.0.md",
        "ライセンス/CC0 1.0.md",
        "参考資料/参考資料一覧.md",
        "参考資料/はじめに.md",
        "メモ/はじめに.md",
    ]:
        assert rel in files, rel
    assert not any("et al" in f for f in files)
    ids = store.dossier_ids()
    assert f"参考資料/{ids[0]}.md" in files
    for iid in store.item_ids():
        assert f"参考資料/items/{iid}.md" in files
    assert len([f for f in files if f.startswith("参考資料/items/")]) == 4
    for rel, data in snapshot(vault).items():
        if rel.endswith("はじめに.md"):
            continue
        assert is_generated(data.decode()), rel


def test_reference_notes_without_corpora(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    export_obsidian(vault, make_store(tmp_path / "refs"))
    files = set(snapshot(vault))
    assert not any(f.startswith(("作曲家/", "データ集/", "時代/", "ライセンス/")) for f in files)
    assert "ホーム.md" not in files
    assert "参考資料/参考資料一覧.md" in files


# ---------------------------------------------------------------- idempotence
def test_rerun_is_byte_identical(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    first = export_obsidian(vault, store, corpora)
    before = snapshot(vault)
    mtimes = {p: p.stat().st_mtime_ns for p in vault.rglob("*.md")}
    second = export_obsidian(vault, store, corpora)
    assert snapshot(vault) == before
    assert {p: p.stat().st_mtime_ns for p in vault.rglob("*.md")} == mtimes
    r = second.report
    assert r.created == r.updated == r.pruned == r.stale == r.errors == []
    assert len(r.unchanged) == len(first.report.created) - 2  # starters are written once


def test_reference_notes_identical_with_and_without_corpora(
    env: tuple[Path, ReferenceStore, Path],
) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    before = snapshot(vault)
    res = export_obsidian(vault, store)  # links now come from the notes in the vault
    assert res.report.updated == [] and snapshot(vault) == before


def test_new_dossier_only_adds_notes(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    before = snapshot(vault)
    d, _ = store.open_dossier(RequestDescriptor(target="synthetic minuet"))
    d, _ = store.append(d.id, [web("another synthetic statement")])
    res = export_obsidian(vault, store, corpora)
    after = snapshot(vault)
    assert set(before) < set(after)
    assert set(after) - set(before) == {
        f"参考資料/{d.id}.md",
        f"参考資料/items/{d.items[0].id}.md",
    }
    # only the index and the home page (counts) change; nothing is deleted
    assert sorted(res.report.updated) == ["ホーム.md", "参考資料/参考資料一覧.md"]
    assert res.report.pruned == []


def test_new_dataset_only_adds_notes(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    before = snapshot(vault)
    m = json.loads(json.dumps(MANIFEST))
    m["sources"].append(
        {
            "name": "humdrum/synth_new",
            "local_path": "humdrum/synth_new/",
            "licence_name": "CC0 1.0",
            "non_commercial": False,
            "share_alike": False,
            "composers": ["Brahms"],
        }
    )
    write_manifest(corpora, m)
    export_obsidian(vault, store, corpora)
    after = snapshot(vault)
    assert set(before) < set(after)
    assert "作曲家/ロマン派/Brahms.md" in after
    assert "データ集/Humdrum（kern 楽譜）/humdrum - synth_new.md" in after


# --------------------------------------------------------------- user notes
def test_user_notes_are_never_touched(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    own = {
        "メモ/my idea.md": "---\ngenerated: true\n---\nmine, even with the flag\n",
        "メモ/はじめに.md": "edited by me\n",
        "作曲家/バロック/J.S. Bach.md": "---\ntype: 作曲家\n---\nI took this note over\n",
        "時代/バロック.md": "---\ngenerated: false\n---\nmine\n",
        "参考資料/my reading list.md": "no front matter\n",
        "ライセンス/CC0 1.0.md": "# CC0\ngenerated: true (not in front matter)\n",
    }
    for rel, text in own.items():
        (vault / rel).write_text(text, encoding="utf-8")
    res = export_obsidian(vault, store, corpora, prune=True)
    for rel, text in own.items():
        assert (vault / rel).read_text(encoding="utf-8") == text, rel
    assert "作曲家/バロック/J.S. Bach.md" in res.report.kept
    assert res.report.pruned == []


def test_starter_notes_are_not_recreated(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    (vault / "メモ" / "はじめに.md").unlink()
    export_obsidian(vault, store, corpora)
    assert not (vault / "メモ" / "はじめに.md").exists()


# -------------------------------------------------------------------- prune
def _stale(vault: Path, rel: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\ngenerated: true\ntype: 作曲家\n---\nold\n", encoding="utf-8")
    return p


def test_prune_scope(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    old_ref = _stale(vault, "参考資料/items/ref-" + "0" * 24 + ".md")
    old_composer = _stale(vault, "作曲家/古典派/Gone.md")
    memo = _stale(vault, "メモ/generated looking.md")
    top = _stale(vault, "elsewhere/notes.md")
    hidden = _stale(vault, ".trash/old.md")

    res = export_obsidian(vault, store, corpora)  # no --prune: only reported
    assert all(p.exists() for p in (old_ref, old_composer, memo, top, hidden))
    assert sorted(res.report.stale) == [
        "作曲家/古典派/Gone.md",
        "参考資料/items/ref-" + "0" * 24 + ".md",
    ]

    res = export_obsidian(vault, store, prune=True)  # no --corpora: 参考資料/ only
    assert not old_ref.exists() and old_composer.exists()
    assert res.report.pruned == ["参考資料/items/ref-" + "0" * 24 + ".md"]

    res = export_obsidian(vault, store, corpora, prune=True)
    assert not old_composer.exists() and not old_composer.parent.exists()
    assert memo.exists() and top.exists() and hidden.exists()
    assert (vault / "作曲家").is_dir()
    assert res.report.pruned == ["作曲家/古典派/Gone.md"]


def test_prune_skips_references_when_library_is_broken(
    env: tuple[Path, ReferenceStore, Path],
) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    did = store.dossier_ids()[0]
    (store.dossiers_dir / f"{did}.json").write_text("{broken", encoding="utf-8")
    res = export_obsidian(vault, store, corpora, prune=True)
    assert (vault / "参考資料" / f"{did}.md").exists()
    assert any("not pruned" in e for e in res.report.errors)


# -------------------------------------------------------------------- links
_LINK_RE = re.compile(r"(?<!\\)\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")


def test_every_wikilink_resolves(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    notes = snapshot(vault)
    stems = {rel.rsplit("/", 1)[-1].removesuffix(".md") for rel in notes}
    targets = set()
    for data in notes.values():
        targets |= set(_LINK_RE.findall(data.decode()))
    assert targets and targets <= stems, targets - stems
    for expected in ("J.S. Bach", "dcml - synth_suites", "CON_", "A-B (2)", "参考資料一覧"):
        assert expected in targets
    dossier = notes[f"参考資料/{store.dossier_ids()[0]}.md"].decode()
    assert "[[J.S. Bach|J.S. Bach]]" in dossier or "[[J.S. Bach]]" in dossier
    assert "[[dcml - synth_suites|dcml/synth_suites]]" in dossier


def test_library_text_cannot_inject_links(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path / "refs", clock=lambda: T0)
    d, _ = store.open_dossier(RequestDescriptor(target="[[Nowhere]] #tag"))
    store.append(d.id, [web("see [[Nowhere]] <b>x</b>")])
    vault = tmp_path / "vault"
    export_obsidian(vault, store)
    text = "".join(b.decode() for b in snapshot(vault).values())
    assert "Nowhere" in text and "[[Nowhere]]" not in text


# ---------------------------------------------------------------- licences
def test_licence_flags_in_front_matter_and_body(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    did = store.dossier_ids()[0]
    text = (vault / "参考資料" / f"{did}.md").read_text(encoding="utf-8")
    fm = front_matter_fields(text)
    assert fm["non_commercial"] is True and fm["share_alike"] is True
    assert fm["no_derivatives"] is False
    assert "- 非営利のみ: はい（[[" in text
    assert "- 改変禁止: いいえ" in text
    nc_item = piece()
    item = (vault / "参考資料" / "items" / f"{nc_item.id}.md").read_text(encoding="utf-8")
    ifm = front_matter_fields(item)
    assert ifm["licence"] == "CC-BY-NC-SA-4.0" and ifm["non_commercial"] is True
    assert ifm["corpora_path"] == "dcml/synth_suites/scores/s-001.mscx"
    assert ifm["written_by"] == "machine"
    assert "- 非営利のみ: はい" in item
    w = (vault / "参考資料" / "items" / f"{web().id}.md").read_text(encoding="utf-8")
    wfm = front_matter_fields(w)
    assert wfm["non_commercial"] is False and wfm["url"] == "https://example.org/synthetic"
    assert wfm["retrieved_at"].startswith("2026-12-09")
    assert "> a synthetic statement used only for testing" in w
    assert "- 取得日: 2026-12-09" in w
    ds = (vault / "データ集/DCML（和声分析つき楽譜）/dcml - synth_suites.md").read_text("utf-8")
    assert front_matter_fields(ds)["non_commercial"] is True
    assert "| 非営利のみ | はい |" in ds


# ------------------------------------------------------------------- paths
def test_no_absolute_paths_in_output(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    export_obsidian(vault, store, corpora)
    for rel, data in snapshot(vault).items():
        text = data.decode()
        assert not looks_like_local_path(text), rel
        assert str(vault.parent) not in text and str(corpora) not in text, rel
    lieder = (vault / "データ集/OpenScore（楽譜）/openscore - synth_lieder.md").read_text("utf-8")
    assert front_matter_fields(lieder)["local_path"] is None
    assert "ローカルパスらしき文字列を含むため省略" in lieder
    suites = (vault / "データ集/DCML（和声分析つき楽譜）/dcml - synth_suites.md").read_text("utf-8")
    assert "| dcml/synth\\_suites/ |" in suites


def test_symlink_in_the_way_is_not_followed(
    env: tuple[Path, ReferenceStore, Path], tmp_path: Path
) -> None:
    vault, store, corpora = env
    outside = tmp_path / "outside"
    outside.mkdir()
    vault.mkdir()
    (vault / "参考資料").symlink_to(outside, target_is_directory=True)
    res = export_obsidian(vault, store, corpora)
    assert list(outside.iterdir()) == []
    assert any("symlink" in e for e in res.report.errors)


def test_bad_vault_and_manifest(tmp_path: Path) -> None:
    store = make_store(tmp_path / "refs")
    f = tmp_path / "file"
    f.write_text("x")
    with pytest.raises(ExportError, match="not a directory"):
        export_obsidian(f, store)
    with pytest.raises(ExportError, match="MANIFEST.json"):
        export_obsidian(tmp_path / "v", store, tmp_path / "missing")
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "MANIFEST.json").write_text("[]")
    with pytest.raises(ExportError, match="sources"):
        export_obsidian(tmp_path / "v", store, tmp_path / "c")


# ---------------------------------------------------------------------- CLI
def test_cli_export(env: tuple[Path, ReferenceStore, Path], capsys: Any) -> None:
    vault, store, corpora = env
    args = ["ref", "export-obsidian", "--vault", str(vault), "--root", str(store.root)]
    assert main([*args, "--corpora", str(corpora)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dossiers"] == 1 and out["items"] == 4 and out["errors"] == []
    assert out["created"] > 0
    # --root also works before the subcommand
    root_first = ["ref", "--root", str(store.root), "export-obsidian", "--vault", str(vault)]
    assert main([*root_first, "--prune"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["created"] == out2["updated"] == out2["pruned"] == 0
    assert str(vault) not in json.dumps(out) + json.dumps(out2)
    missing = str(vault.parent / "missing")
    assert main([*args, "--corpora", missing]) == 1


# ------------------------------------------------- escaping (review of PR #169)
def _bodies(vault: Path) -> dict[str, str]:
    """Note text after the front matter."""
    out = {}
    for rel, data in snapshot(vault).items():
        text = data.decode()
        if text.startswith("---\n"):
            text = text.split("\n---\n", 1)[1]
        out[rel] = text
    return out


def test_comments_math_and_autolinks_cannot_break_notes(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path / "refs", clock=lambda: T0)
    d, _ = store.open_dossier(RequestDescriptor(target="waltz $x$ %%"))
    fact = ReferenceItem.create(
        kind="web_fact",
        source={"type": "url", "url": "https://e.org/a>%%[[x]]|`"},
        license=NC_SA,
        retrieved_at="2026-12-09T10:00:00Z",
        excerpt="%% hidden $5 and $6",
        confidence="low",
    )
    store.append(d.id, [fact])
    vault = tmp_path / "vault"
    export_obsidian(vault, store)
    bodies = _bodies(vault)
    for rel, body in bodies.items():
        assert "%%" not in body and "$" not in body, rel
    item = bodies[f"参考資料/items/{fact.id}.md"]
    assert "&#37;&#37; hidden &#36;5" in item
    assert "<https://e.org/a%3E%25%25%5B%5Bx%5D%5D%7C%60>" in item
    assert item.index("## ライセンス") > item.index("## 引用・抜粋")
    assert "- 非営利のみ: はい" in item
    dossier = bodies[f"参考資料/{d.id}.md"]
    assert dossier.startswith("# waltz &#36;x&#36; &#37;&#37;\n")
    assert "## ライセンス" in dossier


@pytest.mark.parametrize(
    "quote", ["~~strike~~", "approx ~[1720]", "a ~_b", "~*x*", "~#tag", "x\\~y"]
)
def test_tilde_is_escaped_and_never_trips_the_path_check(tmp_path: Path, quote: str) -> None:
    store = ReferenceStore(tmp_path / "refs", clock=lambda: T0)
    d, _ = store.open_dossier(RequestDescriptor(target=f"target {quote}"))
    fact = web(quote)
    store.append(d.id, [fact])
    vault = tmp_path / "vault"
    res = export_obsidian(vault, store)
    assert res.report.errors == []
    item = _bodies(vault)[f"参考資料/items/{fact.id}.md"]
    assert "&#126;" in item and "~" not in item
    assert (vault / "参考資料" / f"{d.id}.md").exists()


def test_unescaped_undoes_md() -> None:
    raw = "a\\b [[c]] <d> |e| `f` *g* _h_ #i ==j== ~~k~~ 50% $5 &#37;"
    assert unescaped(md(raw)) == raw
    assert looks_like_local_path(unescaped(md("~/x")))


def test_md_escapes_ampersand_so_named_references_stay_literal() -> None:
    import html

    for raw in ("&sol;Users&sol;me&sol;a", "C&colon;&bsol;x", "a &amp; b", "&#37;", "R&B"):
        out = md(raw)
        assert unescaped(out) == raw
        # what reading view shows (character references decoded) is the text as written
        assert html.unescape(out.replace("\\#", "#")) == raw
    assert md("&sol;Users&sol;me") == "&amp;sol;Users&amp;sol;me"
    assert not looks_like_local_path(html.unescape(md("&sol;Users&sol;me&sol;a")))


def test_link_alias_maps_ampersand_to_full_width() -> None:
    from musicascript.references.obsidian import link

    out = link("note", "&sol;Users&sol;me 50% $5 ~x")
    assert out == "[[note|＆sol;Users＆sol;me 50％ ＄5 ～x]]"
    assert "&" not in out


def test_named_references_never_render_as_paths(tmp_path: Path) -> None:
    import html

    store = ReferenceStore(tmp_path / "refs", clock=lambda: T0)
    d, _ = store.open_dossier(RequestDescriptor(target="synthetic &sol;target"))
    fact = web("see &sol;Users&sol;me&sol;a and C&colon;&bsol;x")
    store.append(d.id, [fact])
    vault = tmp_path / "vault"
    res = export_obsidian(vault, store)
    assert res.report.errors == []
    for rel, body in _bodies(vault).items():
        shown = html.unescape(body)
        assert "/Users/me" not in shown and "C:\\x" not in shown, rel
    assert "&amp;sol;Users&amp;sol;me" in _bodies(vault)[f"参考資料/items/{fact.id}.md"]


def test_paths_with_backticks_cannot_create_links(env: tuple[Path, ReferenceStore, Path]) -> None:
    vault, store, corpora = env
    evil = piece(path="scores/a`[[evil]]`b.mscx", sha256="d" * 64)
    store.add_items([evil])
    export_obsidian(vault, store, corpora)
    item = (vault / "参考資料" / "items" / f"{evil.id}.md").read_text("utf-8")
    assert "evil" in item
    assert all("evil" not in t for t in _LINK_RE.findall(item))
    test_every_wikilink_resolves((vault, store, corpora))


def test_manifest_text_is_escaped(tmp_path: Path) -> None:
    m = json.loads(json.dumps(MANIFEST))
    src = m["sources"][0]
    src["notes"] = "line one %% [[x]]\nline two | `code`"
    src["licence_name"] = "CC | [[y]] %%"
    src["url"] = "https://e.org/x>y"
    corpora = write_manifest(tmp_path / "corpora", m)
    vault = tmp_path / "vault"
    res = export_obsidian(vault, make_store(tmp_path / "refs"), corpora)
    assert res.report.errors == []
    rel = "データ集/DCML（和声分析つき楽譜）/dcml - synth_suites.md"
    text = (vault / rel).read_text("utf-8")
    body = _bodies(vault)[rel]
    assert "> line one &#37;&#37; \\[\\[x\\]\\]\n> line two \\| \\`code\\`" in body
    assert "%%" not in body
    assert all(t != "x" and t != "y" for t in _LINK_RE.findall(body))
    row = next(ln for ln in body.splitlines() if ln.startswith("| ライセンス |"))
    assert row.count(" | ") == 1 and row.endswith(" |")
    assert "| 入手元 | <https://e.org/x%3Ey> |" in body
    assert front_matter_fields(text)["licence"] == "CC | [ [y] ] %%"


# ------------------------------------------------------ writer (review of PR #169)
def test_front_matter_closer_must_be_exact() -> None:
    assert is_generated("---\ngenerated: true\n---\nbody\n")
    assert is_generated("---\ngenerated: true\n---  \nbody\n")
    assert not is_generated("---\ngenerated: true\n----\nbody\n")
    assert not is_generated("---\ngenerated: true\n--- x\nbody\n")
    assert not is_generated("---\ntype: x\n---\ngenerated: true\n")
    assert front_matter_fields("---\na: 1\n----\nb: 2\n---\n") == {"a": 1, "b": 2}


def test_writer_refuses_memo_and_hidden_folders(tmp_path: Path) -> None:
    w = VaultWriter(tmp_path)
    r = WriteReport()
    for rel in ("メモ/x.md", ".obsidian/x.md", ".trash/x.md", "a/../b.md"):
        w.write(rel, "---\ngenerated: true\n---\n", r)
    assert len(r.errors) == 4 and r.created == []
    assert not (tmp_path / "メモ").exists() and not (tmp_path / ".obsidian").exists()
    w.write_once("メモ/はじめに.md", "# メモ\n", r)
    assert r.created == ["メモ/はじめに.md"]


def test_prune_keeps_a_note_rewritten_in_another_case(tmp_path: Path) -> None:
    # default temp dir: case-insensitive APFS on macOS, case-sensitive on Linux CI
    w = VaultWriter(tmp_path)
    r = WriteReport()
    w.write("参考資料/foo.md", "---\ngenerated: true\n---\nold\n", r)
    new = "---\ngenerated: true\n---\nnew\n"
    w.write("参考資料/Foo.md", new, r)
    w.prune(["参考資料"], {"参考資料/Foo.md"}, r, delete=True)
    assert os.listdir(tmp_path / "参考資料") == ["Foo.md"]
    assert (tmp_path / "参考資料" / "Foo.md").read_text("utf-8") == new
    assert r.errors == []


def test_prune_case_only_match_depends_on_the_file_system(tmp_path: Path) -> None:
    w = VaultWriter(tmp_path)
    r = WriteReport()
    w.write("参考資料/foo.md", "---\ngenerated: true\n---\nold\n", r)
    case_insensitive = (tmp_path / "参考資料" / "FOO.md").exists()
    w.prune(["参考資料"], {"参考資料/Foo.md"}, r, delete=True)
    # same file under another case (APFS): kept; a different file (ext4): stale, pruned
    assert (tmp_path / "参考資料" / "foo.md").exists() == case_insensitive
    assert r.pruned == ([] if case_insensitive else ["参考資料/foo.md"])


def test_dataset_id_rule_and_ambiguity() -> None:
    assert dataset_id_matches("dcml/bach_solo", "dcml/bach_solo")
    assert dataset_id_matches("dcml-bach_solo", "dcml/bach_solo")
    assert dataset_id_matches("dcml.bach_solo", "dcml/bach_solo")
    assert not dataset_id_matches("bach_solo", "dcml/bach_solo")
    assert not dataset_id_matches("dcml-x", "dcml-y")
    links = Links(datasets={"a/b_c": DatasetLink("n1", None), "a_b/c": DatasetLink("n2", None)})
    assert links.dataset("a-b_c") == ("a/b_c", links.datasets["a/b_c"])
    assert links.dataset("a_b_c") is None
    assert len(links.warnings) == 1 and "several" in next(iter(links.warnings))


def test_ambiguous_dataset_is_left_unlinked_with_a_warning(tmp_path: Path) -> None:
    m = json.loads(json.dumps(MANIFEST))
    m["sources"] += [
        {"name": "a/b_c", "licence_name": "CC0 1.0", "composers": []},
        {"name": "a_b/c", "licence_name": "CC0 1.0", "composers": []},
    ]
    corpora = write_manifest(tmp_path / "corpora", m)
    store = make_store(tmp_path / "refs")
    src = {"type": "dataset", "dataset": "a_b_c", "path": "x.mscx"}
    it = piece(path="x.mscx", sha256="e" * 64, source=src)
    store.add_items([it])
    res = export_obsidian(tmp_path / "vault", store, corpora)
    assert res.report.errors == [] and any("a_b_c" in w for w in res.report.warnings)
    text = (tmp_path / "vault" / "参考資料" / "items" / f"{it.id}.md").read_text("utf-8")
    assert "- データ集: a\\_b\\_c" in text

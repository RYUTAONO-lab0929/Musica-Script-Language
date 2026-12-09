"""`musica ref export-obsidian`: a read-only Obsidian vault view of the library (#158).

The vault layout follows the first, hand-run generator (docs/OBSIDIAN.md)::

    ホーム.md                          entry page                       (--corpora)
    データ集/<category>/<dataset>.md     one note per MANIFEST source     (--corpora)
    データ集/<category>/<category>.md    category index                   (--corpora)
    作曲家/<era>/<composer>.md          one note per composer            (--corpora)
    時代/<era>.md, ライセンス/<lic>.md   era and licence indexes          (--corpora)
    参考資料/<dossier id>.md            one note per dossier             (always)
    参考資料/items/<item id>.md         one note per item                (always)
    参考資料/参考資料一覧.md              index of dossiers and items      (always)
    メモ/                               the user's own notes, never touched

Every generated note has `generated: true` in its front matter. Notes hold metadata,
citations and short excerpts only; paths are relative (to the corpora root or to a
dataset root), and a note that would contain an absolute local path is not written.
"""

from __future__ import annotations

import datetime
import json
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from musicascript.references.models import (
    DatasetSource,
    Dossier,
    LicenceSummary,
    ReferenceItem,
    UrlSource,
    UserSource,
    dataset_id_matches,
    licence_summary,
    looks_like_local_path,
    merge_item,
    safe_slug,
)
from musicascript.references.store import DossierError, ReferenceStore, _inside_checkout
from musicascript.references.vault_data import (
    ComposerData,
    NameRegistry,
    VaultData,
    composer_data,
    vault_data,
)
from musicascript.references.vault_writer import (
    MEMO_DIR,
    VaultError,
    VaultWriter,
    WriteReport,
    front_matter_fields,
)

HOME = "ホーム"
DATASETS_DIR = "データ集"
COMPOSERS_DIR = "作曲家"
ERAS_DIR = "時代"
LICENCES_DIR = "ライセンス"
REFERENCES_DIR = "参考資料"
ITEMS_SUBDIR = "items"
INDEX_NOTE = "参考資料一覧"
CORPORA_SCOPES = (f"{HOME}.md", DATASETS_DIR, COMPOSERS_DIR, ERAS_DIR, LICENCES_DIR)
REFERENCE_SCOPES = (REFERENCES_DIR,)
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
REDACTED = "（ローカルパスらしき文字列を含むため省略）"

KIND_JA = {
    "corpus_piece": "楽曲",
    "corpus_stat": "統計",
    "web_fact": "ウェブの事実",
    "user_file": "手持ちのファイル",
}
CONFIDENCE_JA = {"high": "高", "medium": "中", "low": "低"}
FLAG_JA = (
    ("non_commercial", "非営利のみ"),
    ("share_alike", "継承（同じライセンスで公開）"),
    ("no_derivatives", "改変禁止"),
    ("attribution_required", "表示が必要"),
)


class ExportError(ValueError):
    """The export cannot start (bad vault or MANIFEST)."""


@dataclass(frozen=True)
class Note:
    path: str  # relative POSIX path inside the vault
    text: str


@dataclass
class DatasetLink:
    note: str
    local_path: str | None


@dataclass
class Links:
    """Note names that wikilinks may point to (only notes that exist or are produced)."""

    composers: dict[str, str] = field(default_factory=dict)  # canonical name -> note
    datasets: dict[str, DatasetLink] = field(default_factory=dict)  # MANIFEST name -> note

    warnings: set[str] = field(default_factory=set)

    def dataset(self, dataset_id: str) -> tuple[str, DatasetLink] | None:
        """The MANIFEST source a dossier dataset id names (`dataset_id_matches`), or None.

        An id that matches more than one MANIFEST name is ambiguous: it is left unlinked and
        recorded in `warnings`.
        """
        hits = sorted(n for n in self.datasets if dataset_id_matches(dataset_id, n))
        if len(hits) == 1:
            return hits[0], self.datasets[hits[0]]
        if len(hits) > 1:
            self.warnings.add(
                f"dataset id {dataset_id!r} matches several MANIFEST sources "
                f"({', '.join(hits)}); left unlinked"
            )
        return None


# --------------------------------------------------------------------- helpers
def yq(v: object) -> str:
    """A YAML value as JSON (valid YAML flow syntax), as the first generator wrote it."""
    return json.dumps(v, ensure_ascii=False)


def fq(v: object) -> str:
    """`yq` for library text: `[[`/`]]` are split so a property never becomes a link."""
    return yq(_unlink(v))


def _unlink(v: object) -> object:
    if isinstance(v, str):
        return v.replace("[[", "[ [").replace("]]", "] ]")
    if isinstance(v, list):
        return [_unlink(x) for x in v]
    return v


def link(target: str, label: str | None = None) -> str:
    if label is None or label == target:
        return f"[[{target}]]"
    return f"[[{target}|{_link_label(label)}]]"


def _link_label(text: str) -> str:
    # `%`, `$`, `~` and `&` become full-width: an alias cannot hold escapes, and `%%` would
    # open a comment, `$` a formula, `~~` a strikethrough, `&sol;` a character reference
    label = re.sub(r"[\[\]|\n\r]+", " ", text)
    label = label.replace("%", "％").replace("$", "＄").replace("~", "～").replace("&", "＆")
    return label.strip() or "-"


_MD_ESCAPE = re.compile(r"([\\\[\]<>|`*_#=])")
# characters written as references, not backslash escapes: Obsidian finds `%%` comments
# and `$` formulas before escapes apply, and `\~` next to another escape reads as `~\`,
# which the path detector takes for a home path. `&` is written as `&amp;` so a named
# reference in the text (`&sol;Users&sol;me`) shows as written and never as `/Users/me`.
_MD_REFS = {"&": "&amp;", "%": "&#37;", "$": "&#36;", "~": "&#126;"}
_MD_REFS_RE = re.compile("[&%$~]")


def md(text: object) -> str:
    """Inline text from the library or MANIFEST, on one line, escaped.

    Backslash escapes stop links, tags, code, tables, emphasis and HTML; `&`, `%`, `$` and
    `~` become the character references `&amp;`, `&#37;`, `&#36;` and `&#126;`, so a
    character reference in the text is shown literally, `%%` cannot open an Obsidian
    comment, `$` a formula or `~~` a strikethrough.
    """
    s = _MD_ESCAPE.sub(r"\\\1", " ".join(str(text).split()))
    return _MD_REFS_RE.sub(lambda m: _MD_REFS[m.group()], s)


_UNESCAPE_RE = re.compile(r"\\([\\\[\]<>|`*_#=])|&(amp|#37|#36|#126);")
_UNREFS = {"amp": "&", "#37": "%", "#36": "$", "#126": "~"}


def unescaped(text: str) -> str:
    """`text` with the escapes `md()` adds undone, for the absolute-path check, so an
    escape can never look like a path (or hide one). One pass, left to right, so
    `md("&#37;")` (`&amp;#37;`) comes back as `&#37;`, not `%`."""
    return _UNESCAPE_RE.sub(lambda m: m.group(1) or _UNREFS[m.group(2)], text)


_URL_UNSAFE = re.compile(r"%(?![0-9A-Fa-f]{2})|[^A-Za-z0-9\-._~:/?#@!&'()*+,;=%]")


def url_md(url: object) -> str:
    """An http(s) URL as an autolink `<...>` or, for anything else, escaped text.

    Every character outside the URL syntax (`<`, `>`, spaces, `[`, `]`, `|`, `$`, `` ` ``,
    non-ASCII, ...) and every `%` that does not start an escape is percent-encoded, so the
    autolink cannot end early and `%%` cannot appear.
    """
    if not isinstance(url, str) or not re.match(r"^https?://\S+$", url):
        return md(url) if url else "-"
    enc = _URL_UNSAFE.sub(lambda m: "".join(f"%{b:02X}" for b in m.group().encode()), url)
    return f"<{enc}>"


def quote_block(text: str) -> list[str]:
    return [f"> {md(line)}" if line.strip() else ">" for line in text.splitlines()] or [">"]


def yes_no(v: object) -> str:
    if v is True:
        return "はい"
    if v is False:
        return "いいえ"
    return "不明" if v is None else str(v)


def human(n: int | None) -> str:
    if not n:
        return "-"
    x = float(n)
    for u in ["B", "KB", "MB", "GB"]:
        if x < 1024:
            return f"{x:.0f} {u}"
        x /= 1024
    return f"{x:.1f} TB"


def clean(v: Any) -> Any:
    """Drop MANIFEST strings that look like absolute local paths (they are never shown)."""
    if isinstance(v, str):
        return REDACTED if looks_like_local_path(v) else v
    if isinstance(v, list):
        return [clean(x) for x in v]
    return v


def _relative_dir(v: Any) -> str | None:
    """A MANIFEST `local_path`, if it is a clean path relative to the corpora root."""
    if not isinstance(v, str) or not v.strip("/"):
        return None
    p = v.rstrip("/")
    if p.startswith(("/", "~")) or "\\" in p or re.match(r"^[A-Za-z]:", p):
        return None
    if any(s in ("", ".", "..") for s in p.split("/")) or looks_like_local_path(p):
        return None
    return p + "/"


def _iso(t: datetime.datetime) -> str:
    return t.isoformat()


# --------------------------------------------------------------------- manifest
@dataclass
class Manifest:
    sources: list[dict[str, Any]]
    updated_at: str | None


def load_manifest(corpora_root: Path, errors: list[str]) -> Manifest:
    p = corpora_root / "MANIFEST.json"
    try:
        with p.open("rb") as fh:
            raw = fh.read(MAX_MANIFEST_BYTES + 1)
    except OSError as e:
        raise ExportError(f"MANIFEST.json: cannot read: {e.strerror}") from e
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ExportError(f"MANIFEST.json: larger than {MAX_MANIFEST_BYTES} bytes")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise ExportError(f"MANIFEST.json: invalid JSON: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list):
        raise ExportError("MANIFEST.json: needs an object with a 'sources' list")
    sources: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, src in enumerate(data["sources"]):
        name = src.get("name") if isinstance(src, dict) else None
        if not isinstance(name, str) or not _good_source_name(name):
            errors.append(f"MANIFEST.json: sources[{i}]: missing or unusable 'name'; skipped")
            continue
        if name in seen:
            errors.append(f"MANIFEST.json: sources[{i}]: duplicate name {name!r}; skipped")
            continue
        seen.add(name)
        sources.append(src)
    updated = data.get("updated_at")
    return Manifest(sources, updated if isinstance(updated, str) else None)


def _good_source_name(name: str) -> bool:
    parts = name.split("/")
    return (
        0 < len(name) <= 200
        and all(p not in ("", ".", "..") for p in parts)
        and not looks_like_local_path(name)
        and not re.search(r"[\\\x00-\x1f]", name)
    )


def _licence_short(e: dict[str, Any]) -> str:
    lic = e.get("licence_name")
    if not isinstance(lic, str) or not lic.strip():
        return "不明"
    return str(clean(lic)).split(" (")[0].split(";")[0].strip() or "不明"


# ------------------------------------------------------------------ corpora notes
@dataclass
class _Source:
    entry: dict[str, Any]
    name: str
    category: str
    note: str
    composers: list[str]
    licence_note: str


def build_corpora_notes(
    manifest: Manifest,
    extra_composers: Iterable[str],
    registry: NameRegistry,
    links: Links,
    reference_counts: tuple[int, int],
    cd: ComposerData | None = None,
    vd: VaultData | None = None,
) -> list[Note]:
    """Dataset, composer, era, licence, category and home notes from MANIFEST.json.

    `extra_composers` (canonical names from the reference library) also get composer notes,
    so every composer link in a dossier note resolves.
    """
    cd = cd or composer_data()
    vd = vd or vault_data()
    sources = _sources(manifest, cd, vd, registry)
    by_composer: dict[str, list[str]] = defaultdict(list)
    for s in sources:
        for c in s.composers:
            by_composer[c].append(s.note)
    for c in extra_composers:
        by_composer.setdefault(c, [])
    for c in sorted(by_composer):
        links.composers[c] = registry.claim("composer", c, c)
    eras = {e: registry.claim("era", e, e) for e in cd.era_names}

    notes = [_dataset_note(s, vd, registry, links) for s in sources]
    for s in sources:
        local = _relative_dir(s.entry.get("local_path"))
        links.datasets[s.name] = DatasetLink(s.note, local)
    for c, ds in sorted(by_composer.items()):
        era = cd.era_of(c)
        notes.append(_composer_note(c, era, eras[era], sorted(set(ds)), links))
    used_eras = [e for e in cd.era_names if any(cd.era_of(c) == e for c in by_composer)]
    for era in used_eras:
        cs = sorted(c for c in by_composer if cd.era_of(c) == era)
        lines = ["---", "generated: true", "type: 時代", "tags: [時代]", "---", ""]
        lines += [f"# {md(era)}", ""]
        lines += [f"- {link(links.composers[c])}（{len(by_composer[c])} 個）" for c in cs]
        notes.append(Note(f"{ERAS_DIR}/{eras[era]}.md", "\n".join([*lines, ""])))
    notes += _index_notes(sources, vd, registry)
    notes.append(
        _home_note(manifest, sources, by_composer, used_eras, eras, vd, registry, reference_counts)
    )
    return notes


def _sources(
    manifest: Manifest, cd: ComposerData, vd: VaultData, registry: NameRegistry
) -> list[_Source]:
    out = []
    for e in manifest.sources:
        name = e["name"]
        cat = name.split("/")[0]
        registry.claim("category", cat, vd.category_label(cat))
        lic = _licence_short(e)
        raw = e.get("composers") if isinstance(e.get("composers"), list) else []
        composers: list[str] = []
        for r in raw or []:
            if isinstance(r, str) and not looks_like_local_path(r):
                composers += [c for c in cd.normalise(r) if c not in composers]
        out.append(
            _Source(
                entry=e,
                name=name,
                category=cat,
                note="",
                composers=composers,
                licence_note=registry.claim("licence", lic, lic),
            )
        )
    for s in out:
        s.note = registry.claim("dataset", s.name, s.name.replace("/", " - "))
    return out


def _dataset_note(s: _Source, vd: VaultData, registry: NameRegistry, links: Links) -> Note:
    e = {k: clean(v) for k, v in s.entry.items()}
    cat_note = registry.claim("category", s.category, vd.category_label(s.category))
    counts = e.get("file_counts_by_ext") if isinstance(e.get("file_counts_by_ext"), dict) else {}
    main_exts = {
        k: v
        for k, v in sorted((counts or {}).items(), key=lambda x: -_num(x[1]))
        if k in vd.main_extensions
    }
    nc = e.get("non_commercial")
    local = _relative_dir(s.entry.get("local_path"))
    fm = [
        "---",
        "generated: true",
        "type: データ集",
        f"name: {fq(s.name)}",
        f"category: {fq(s.category)}",
        f"licence: {fq(e.get('licence_name'))}",
        f"licence_url: {fq(e.get('licence_url'))}",
        f"non_commercial: {fq(nc)}",
        f"share_alike: {fq(e.get('share_alike'))}",
        f"source_url: {fq(e.get('url'))}",
        f"retrieved_at: {fq(e.get('retrieved_at'))}",
        f"commit: {fq(e.get('commit'))}",
        f"status: {fq(e.get('status'))}",
        f"local_path: {fq(local)}",
        f"composers: {fq(s.composers)}",
        "tags: [データ集, " + fq(s.category) + "]",
        "---",
        "",
    ]
    retrieved_at = e.get("retrieved_at")
    retrieved = retrieved_at if isinstance(retrieved_at, str) else ""
    notes = e.get("notes")
    composer_lines = [f"- {link(links.composers[c])}" for c in s.composers]
    body = [
        f"# {md(s.name)}",
        "",
        *quote_block(notes if isinstance(notes, str) else ""),
        "",
        "| 項目 | 内容 |",
        "|---|---|",
        f"| 種類 | {link(cat_note)} |",
        f"| ライセンス | {link(s.licence_note)} ({md(e.get('licence_name'))}) |",
        f"| 非営利のみ | {yes_no(nc)} |",
        f"| 入手元 | {url_md(e.get('url'))} |",
        f"| 取得日 | {md(retrieved[:10])} |",
        f"| 大きさ | {human(_int(e.get('size_bytes')))} |",
        f"| 場所（corpora からの相対パス） | {md(local or '-')} |",
        "",
        "## 作曲家・伝統",
        "",
        *(composer_lines or ["- （まとめて記録）"]),
        "",
        "## 主なファイル",
        "",
        *([f"- {k}: {md(v)}" for k, v in main_exts.items()] or ["- -"]),
        "",
        "## 使うときの注意",
        "",
        (
            "- 非営利のみ。数字や分析結果、出典はリポジトリに入れてよいが、楽譜そのものは入れない。"
            if nc
            else "- ライセンス表示を守って使う。"
        ),
        "",
        "## メモ",
        "",
        "（ここから下は自由に書き足してよい。再生成すると上書きされるので、"
        "残したいメモは別のノートに書いてリンクする）",
        "",
    ]
    cat_dir = registry.claim("category", s.category, vd.category_label(s.category))
    return Note(f"{DATASETS_DIR}/{cat_dir}/{s.note}.md", "\n".join(fm) + "\n".join(body))


def _num(v: Any) -> float:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else 0.0


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _composer_note(c: str, era: str, era_note: str, datasets: list[str], links: Links) -> Note:
    text = "\n".join(
        [
            "---",
            "generated: true",
            "type: 作曲家",
            f"name: {fq(c)}",
            f"era: {fq(era)}",
            "tags: [作曲家]",
            "---",
            "",
            f"# {md(c)}",
            "",
            f"時代・伝統: {link(era_note)}",
            "",
            "## 入っとるデータ集",
            "",
            *([f"- {link(d)}" for d in datasets] or ["- （まだなし）"]),
            "",
            "## 参考資料",
            "",
            "（この作曲家についての参考資料ファイルは「参考資料」フォルダにたまっていく）",
            "",
        ]
    )
    return Note(f"{COMPOSERS_DIR}/{era_note}/{links.composers[c]}.md", text)


def _index_notes(sources: list[_Source], vd: VaultData, registry: NameRegistry) -> list[Note]:
    notes = []
    by_licence: dict[str, list[str]] = defaultdict(list)
    by_cat: dict[str, list[str]] = defaultdict(list)
    for s in sources:
        by_licence[s.licence_note].append(s.note)
        by_cat[s.category].append(s.note)
    for lic, ds in sorted(by_licence.items()):
        lines = ["---", "generated: true", "type: ライセンス", "tags: [ライセンス]", "---", ""]
        lines += [f"# {md(lic)}", "", *[f"- {link(d)}" for d in sorted(ds)], ""]
        notes.append(Note(f"{LICENCES_DIR}/{lic}.md", "\n".join(lines)))
    for cat, ds in sorted(by_cat.items()):
        ja = registry.claim("category", cat, vd.category_label(cat))
        lines = ["---", "generated: true", "type: 種類", "tags: [種類]", "---", ""]
        lines += [f"# {md(ja)}", "", *[f"- {link(d)}" for d in sorted(ds)], ""]
        notes.append(Note(f"{DATASETS_DIR}/{ja}/{ja}.md", "\n".join(lines)))
    return notes


def _home_note(
    manifest: Manifest,
    sources: list[_Source],
    by_composer: dict[str, list[str]],
    used_eras: list[str],
    eras: dict[str, str],
    vd: VaultData,
    registry: NameRegistry,
    reference_counts: tuple[int, int],
) -> Note:
    total = sum(_int(s.entry.get("size_bytes")) or 0 for s in sources)
    nc_n = sum(1 for s in sources if s.entry.get("non_commercial") is True)
    updated = manifest.updated_at or ""
    cats = sorted({s.category for s in sources})
    lics = sorted({s.licence_note for s in sources})
    index = registry.claim("index", INDEX_NOTE, INDEX_NOTE)
    text = "\n".join(
        [
            "---",
            "generated: true",
            "type: ホーム",
            "---",
            "",
            "# MusicaScript 参考資料ライブラリ",
            "",
            f"最終更新: {md(updated[:16].replace('T', ' ')) or '-'} (UTC, MANIFEST.json)",
            "",
            f"- データ集: {len(sources)} 個（{human(total)}）",
            f"- 作曲家・伝統: {len(by_composer)}",
            f"- 非営利のみのデータ集: {nc_n} 個",
            f"- 参考資料: ドシエ {reference_counts[0]} 個、項目 {reference_counts[1]} 個",
            "",
            "## 入口",
            "",
            "- 時代から: " + " / ".join(link(eras[e]) for e in used_eras),
            "- 種類から: "
            + " / ".join(link(registry.claim("category", c, vd.category_label(c))) for c in cats),
            "- ライセンスから: " + " / ".join(link(lic) for lic in lics),
            f"- 参考資料から: {link(index)}",
            "",
            "## フォルダ",
            "",
            "- `データ集/` 手元（SSD）にある楽譜・分析データの 1 つずつ",
            "- `作曲家/` 作曲家・伝統ごと。時代別のフォルダに分けとる",
            "- `参考資料/` 曲を作るときに集めた参考資料ファイル（使うたびにたまっていく）",
            "- `メモ/` 自由に書くところ。再生成で上書きされん",
            "",
            "## 決まり",
            "",
            "- 楽譜や録音の本体はここには入れん。SSD の `corpora/` を指すだけ。",
            "- 非営利のみのデータは、数字・分析結果・出典だけをリポジトリに使う。",
            "- ウェブから集めた事実には、URL・取得日・短い引用を付ける。",
            "- 時代の分け方は、教科書的なおおまかな区分（または伝統）にすぎない。",
            "",
        ]
    )
    return Note(f"{HOME}.md", text)


# ---------------------------------------------------------------- reference notes
@dataclass
class Library:
    dossiers: list[Dossier]
    items: dict[str, ReferenceItem]  # id -> merged (strictest licence) item
    in_dossiers: dict[str, list[str]]  # item id -> dossier ids


def load_library(store: ReferenceStore, errors: list[str]) -> Library:
    """Every readable dossier and item; unreadable files are reported in `errors`."""
    dossiers: list[Dossier] = []
    items: dict[str, ReferenceItem] = {}
    in_dossiers: dict[str, list[str]] = defaultdict(list)
    for iid in store.item_ids():
        try:
            items[iid] = store.load_item(iid)
        except DossierError as e:
            errors.append(f"item {iid}: {e}")
    for did in store.dossier_ids():
        try:
            d = store.load_dossier(did)
        except DossierError as e:
            errors.append(f"dossier {did}: {e}")
            continue
        dossiers.append(d)
        for it in d.items:
            in_dossiers[it.id].append(d.id)
            items[it.id] = it if it.id not in items else merge_item(items[it.id], it)[0]
    return Library(dossiers, items, dict(in_dossiers))


def library_composers(lib: Library, cd: ComposerData | None = None) -> list[str]:
    cd = cd or composer_data()
    raw = [d.request.composer for d in lib.dossiers] + [i.composer for i in lib.items.values()]
    return sorted({c for r in raw if r for c in cd.normalise(r)})


def build_reference_notes(
    lib: Library, registry: NameRegistry, links: Links, cd: ComposerData | None = None
) -> list[Note]:
    cd = cd or composer_data()
    names = {d.id: registry.claim("dossier", d.id, safe_slug(d.slug)) for d in lib.dossiers}
    names |= {i: registry.claim("item", i, safe_slug(it.slug)) for i, it in lib.items.items()}
    titles = {d.id: d.display_title for d in lib.dossiers}
    notes = [_dossier_note(d, names, links, cd) for d in lib.dossiers]
    for iid, it in sorted(lib.items.items()):
        used_by = sorted(lib.in_dossiers.get(iid, []))
        notes.append(_item_note(it, names, used_by, titles, links, cd))
    notes.append(_reference_index(lib, names, registry))
    return notes


def _composer_ref(raw: str | None, links: Links, cd: ComposerData) -> tuple[list[str], str]:
    """(canonical names, inline text with links where a note exists)."""
    if not raw:
        return [], ""
    names = cd.normalise(raw)
    parts = [link(links.composers[c], c) if c in links.composers else md(c) for c in names]
    return names, (" / ".join(parts) or md(raw))


def _dataset_ref(src: DatasetSource, links: Links) -> tuple[str, str | None]:
    """(inline dataset text, path relative to the corpora root if known)."""
    hit = links.dataset(src.dataset)
    if hit is None:
        return md(src.dataset), None
    name, dl = hit
    corpora_path = None
    if dl.local_path is not None:
        corpora_path = dl.local_path + (src.path or "")
    return link(dl.note, name), corpora_path


def _licence_lines(s: LicenceSummary | Any, names: dict[str, str] | None = None) -> list[str]:
    lines = []
    for f, ja in FLAG_JA:
        on = bool(getattr(s, f))
        extra = ""
        if names is not None and on:
            by = getattr(s, "restricted_by", {}).get(f, [])
            extra = "（" + "、".join(link(names[i], i) for i in by if i in names) + "）"
        lines.append(f"- {ja}: {yes_no(on)}{extra}")
    return lines


def _flags_fm(s: Any) -> list[str]:
    return [f"{f}: {fq(bool(getattr(s, f)))}" for f, _ in FLAG_JA]


def _dossier_note(d: Dossier, names: dict[str, str], links: Links, cd: ComposerData) -> Note:
    req = d.request
    composers, composer_text = _composer_ref(req.composer, links, cd)
    datasets = sorted({it.source.dataset for it in d.items if isinstance(it.source, DatasetSource)})
    s = d.licence_summary
    fm = [
        "---",
        "generated: true",
        "type: 参考資料",
        f"id: {fq(d.id)}",
        f"title: {fq(d.display_title)}",
        f"aliases: {fq([d.display_title])}",
        *[f"{k}: {fq(v)}" for k, v in req.model_dump(exclude_none=True).items()],
        f"composers: {fq(composers)}",
        f"datasets: {fq(datasets)}",
        f"items: {len(d.items)}",
        f"content_hash: {fq(d.content_hash)}",
        f"created_at: {fq(_iso(d.created_at))}",
        f"updated_at: {fq(_iso(d.updated_at))}",
        *_flags_fm(s),
        f"licences: {fq(s.licences)}",
        "tags: [参考資料, ドシエ]",
        "---",
        "",
    ]
    request_lines = [
        f"- 形式: {md(req.form)}" if req.form else "",
        f"- 作曲家: {composer_text}" if req.composer else "",
        f"- 時代: {md(req.period)}" if req.period else "",
        f"- 対象: {md(req.target)}" if req.target else "",
    ]
    by_kind: dict[str, list[ReferenceItem]] = defaultdict(list)
    for it in d.items:
        by_kind[it.kind].append(it)
    item_lines: list[str] = []
    for kind, ja in KIND_JA.items():
        if by_kind.get(kind):
            item_lines += [f"### {ja}", ""]
            item_lines += [_item_line(it, names, links, cd) for it in by_kind[kind]]
            item_lines.append("")
    body = [
        f"# {md(d.display_title)}",
        "",
        "## 依頼",
        "",
        *[x for x in request_lines if x],
        "",
        "## 概要",
        "",
        f"- ID: `{d.id}`",
        f"- 項目: {len(d.items)} 件",
        f"- 作成: {d.created_at.date().isoformat()} / 更新: {d.updated_at.date().isoformat()}",
        f"- content_hash: `{d.content_hash}`",
        "",
        "## ライセンス",
        "",
        "このドシエの資料を使った曲は、使った資料のライセンス条件を引き継ぐ。",
        "",
        *_licence_lines(s, names),
        f"- ライセンス: {md(', '.join(s.licences)) or '-'}",
        "",
        "## 資料",
        "",
        *(item_lines or ["- （まだなし）", ""]),
        _REGENERATED,
        "",
    ]
    return Note(f"{REFERENCES_DIR}/{names[d.id]}.md", "\n".join(fm) + "\n".join(body))


_REGENERATED = (
    "（このノートは `musica ref export-obsidian` が作り直す。メモは `メモ/` に書いてリンクする）"
)


def _item_line(it: ReferenceItem, names: dict[str, str], links: Links, cd: ComposerData) -> str:
    parts = [link(names[it.id], it.display_title)]
    _, composer_text = _composer_ref(it.composer, links, cd)
    if composer_text:
        parts.append(composer_text)
    if isinstance(it.source, DatasetSource):
        parts.append(_dataset_ref(it.source, links)[0])
    flags = [ja for f, ja in FLAG_JA[:3] if getattr(it.license, f)]
    parts.append(md(it.license.id) + (f"（{'・'.join(flags)}）" if flags else ""))
    return "- " + " — ".join(parts)


def _item_note(
    it: ReferenceItem,
    names: dict[str, str],
    used_by: Sequence[str],
    titles: dict[str, str],
    links: Links,
    cd: ComposerData,
) -> Note:
    composers, composer_text = _composer_ref(it.composer, links, cd)
    src = it.source
    src_fm: list[str] = [f"source_type: {fq(src.type)}"]
    src_lines: list[str] = []
    if isinstance(src, DatasetSource):
        ds_text, corpora_path = _dataset_ref(src, links)
        src_fm += [f"dataset: {fq(src.dataset)}", f"path: {fq(src.path)}"]
        src_fm.append(f"corpora_path: {fq(corpora_path)}")
        src_lines += [f"- データ集: {ds_text}"]
        if src.path:
            src_lines.append(f"- データ集の中の場所: {md(src.path)}")
        if corpora_path:
            src_lines.append(f"- corpora からの相対パス: {md(corpora_path)}")
    elif isinstance(src, UrlSource):
        src_fm.append(f"url: {fq(src.url)}")
        src_lines.append(f"- URL: {url_md(src.url)}")
    elif isinstance(src, UserSource):
        src_fm.append(f"filename: {fq(src.filename)}")
        src_lines.append(f"- ファイル名: {md(src.filename)}")
    src_lines.append(f"- 取得日: {it.retrieved_at.date().isoformat()}")
    if it.sha256:
        src_lines.append(f"- sha256: `{it.sha256}`")
    lic = it.license
    fm = [
        "---",
        "generated: true",
        "type: 参考資料の項目",
        f"id: {fq(it.id)}",
        f"kind: {fq(it.kind)}",
        f"title: {fq(it.display_title)}",
        f"aliases: {fq([it.display_title])}",
        f"composers: {fq(composers)}",
        *src_fm,
        f"licence: {fq(lic.id)}",
        *_flags_fm(lic),
        f"retrieved_at: {fq(_iso(it.retrieved_at))}",
        f"sha256: {fq(it.sha256)}",
        f"confidence: {fq(it.confidence)}",
        f"written_by: {fq('machine' if it.generated else 'person')}",
        f"dossiers: {fq(list(used_by))}",
        f"tags: [参考資料, {fq(it.kind)}]",
        "---",
        "",
    ]
    excerpt = ["## 引用・抜粋", "", *quote_block(it.excerpt), ""] if it.excerpt else []
    features = []
    if it.features:
        dumped = json.dumps(it.features, indent=2, sort_keys=True, ensure_ascii=False)
        features = [
            "## 特徴量（派生データ）",
            "",
            "```json",
            dumped.replace("```", "'''"),
            "```",
            "",
        ]
    body = [
        f"# {md(it.display_title)}",
        "",
        f"- 種類: {KIND_JA[it.kind]}（`{it.kind}`）",
        *([f"- 作曲家: {composer_text}"] if composer_text else []),
        f"- 信頼度: {CONFIDENCE_JA[it.confidence]}",
        f"- 書いたのは: {'プログラム' if it.generated else '人'}",
        "",
        "## 出典",
        "",
        *src_lines,
        "",
        *excerpt,
        *features,
        "## ライセンス",
        "",
        f"- ライセンス: {md(lic.id)}",
        *_licence_lines(lic),
        *([f"- 注記: {md(lic.notes)}"] if lic.notes else []),
        "",
        "## 載っているドシエ",
        "",
        *([f"- {link(names[d], titles.get(d, d))}" for d in used_by] or ["- （共有プールだけ）"]),
        "",
        _REGENERATED,
        "",
    ]
    rel = f"{REFERENCES_DIR}/{ITEMS_SUBDIR}/{names[it.id]}.md"
    return Note(rel, "\n".join(fm) + "\n".join(body))


def _reference_index(lib: Library, names: dict[str, str], registry: NameRegistry) -> Note:
    index = registry.claim("index", INDEX_NOTE, INDEX_NOTE)
    ds = sorted(lib.dossiers, key=lambda d: (d.display_title.casefold(), d.id))
    dossier_lines = []
    for d in ds:
        flags = [ja for f, ja in FLAG_JA[:3] if getattr(d.licence_summary, f)]
        extra = f"、{'・'.join(flags)}" if flags else ""
        dossier_lines.append(f"- {link(names[d.id], d.display_title)}（{len(d.items)} 件{extra}）")
    pool_only = sorted(i for i in lib.items if i not in lib.in_dossiers)
    pool_lines = [f"- {link(names[i], lib.items[i].display_title)}" for i in pool_only]
    all_flags = licence_summary(lib.items.values())
    text = "\n".join(
        [
            "---",
            "generated: true",
            "type: 参考資料一覧",
            f"dossiers: {len(lib.dossiers)}",
            f"items: {len(lib.items)}",
            *_flags_fm(all_flags),
            "tags: [参考資料]",
            "---",
            "",
            f"# {md(index)}",
            "",
            "## ドシエ（依頼ごと）",
            "",
            *(dossier_lines or ["- （まだなし）"]),
            "",
            "## 共有プールだけの項目",
            "",
            *(pool_lines or ["- （なし）"]),
            "",
        ]
    )
    return Note(f"{REFERENCES_DIR}/{index}.md", text)


# ---------------------------------------------------------------------- export
@dataclass
class ExportResult:
    report: WriteReport
    dossiers: int
    items: int
    corpora: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "dossiers": self.dossiers,
            "items": self.items,
            "corpora": self.corpora,
            **self.report.to_dict(),
        }


STARTERS = (
    (f"{REFERENCES_DIR}/はじめに.md", "曲を作るときに集めた参考資料ファイルがここにたまっていく。"),
    (f"{MEMO_DIR}/はじめに.md", "自由に書くところ。ここのノートは再生成で上書きされん。"),
)


def links_from_vault(writer: VaultWriter) -> Links:
    """Composer and dataset notes a previous `--corpora` run left in the vault."""
    links = Links()
    for rel, text in writer.generated_notes((DATASETS_DIR, COMPOSERS_DIR)):
        f = front_matter_fields(text)
        stem = rel.rsplit("/", 1)[-1].removesuffix(".md")
        name = f.get("name")
        if not isinstance(name, str):
            continue
        if f.get("type") == "作曲家":
            links.composers[name] = stem
        elif f.get("type") == "データ集":
            lp = f.get("local_path")
            links.datasets[name] = DatasetLink(stem, _relative_dir(lp))
    return links


def export_obsidian(
    vault: Path,
    store: ReferenceStore,
    corpora_root: Path | None = None,
    *,
    prune: bool = False,
) -> ExportResult:
    """Write (or refresh) the vault. See the module docstring and docs/OBSIDIAN.md."""
    vault = vault.expanduser()
    if vault.exists() and not vault.is_dir():
        raise ExportError("the vault path is not a directory")
    if _inside_checkout(vault.resolve()):
        raise ExportError("the vault must not be inside a MusicaScript checkout")
    report = WriteReport()
    lib = load_library(store, report.errors)
    library_ok = not report.errors
    writer = VaultWriter(vault)
    registry = NameRegistry()
    notes: list[Note] = []
    if corpora_root is not None:
        manifest = load_manifest(corpora_root.expanduser(), report.errors)
        links = Links()
        counts = (len(lib.dossiers), len(lib.items))
        notes += build_corpora_notes(manifest, library_composers(lib), registry, links, counts)
    else:
        links = links_from_vault(writer) if vault.is_dir() else Links()
    notes += build_reference_notes(lib, registry, links)
    report.warnings += sorted(links.warnings)

    vault.mkdir(parents=True, exist_ok=True)
    # starter notes first: they are only created while their folder does not exist yet
    for rel, readme in STARTERS:
        writer.write_once(rel, f"# {rel.split('/')[0]}\n\n{readme}\n", report)
    produced: set[str] = set()
    for n in notes:
        produced.add(n.path)
        # library fields were path-checked on load and MANIFEST strings by `clean()`; this
        # last check runs on the note with md()'s escapes undone, so an escape cannot trip it
        if looks_like_local_path(unescaped(n.text)):
            report.errors.append(f"{n.path}: contains an absolute local path; not written")
            continue
        writer.write(n.path, n.text, report)

    scopes = list(REFERENCE_SCOPES) if library_ok else []
    if corpora_root is not None:
        scopes += CORPORA_SCOPES
    if prune and not library_ok:
        report.errors.append("library has unreadable files: 参考資料/ was not pruned")
    writer.prune(scopes, produced, report, delete=prune)
    return ExportResult(report, len(lib.dossiers), len(lib.items), corpora_root is not None)


__all__ = [
    "ExportError",
    "ExportResult",
    "Links",
    "Note",
    "VaultError",
    "build_corpora_notes",
    "build_reference_notes",
    "export_obsidian",
    "load_library",
    "load_manifest",
]

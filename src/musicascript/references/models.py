"""Reference dossier format 0.1.0 (Pydantic models, `extra="forbid"`; ADR-0008).

A *reference dossier* collects what MusicaScript knows about one composition request: pieces
and statistics from local corpora, cited web facts and files the user supplied. Every item
keeps its own provenance (source, licence flags, retrieval time, hash) so a composition that
uses an item inherits the item's licence restrictions.

Identity rules (the library only ever grows; nothing is fetched twice):

- An item's id is derived from its kind, its canonical source and its content hash
  (`sha256` of the underlying file or page when given, otherwise a hash of the item's own
  excerpt and features). The same reference therefore always gets the same id, in any
  dossier, on any machine.
- A dossier's id is derived from its canonical request descriptor, so the same request
  reuses the same dossier.
- A dossier's `content_hash` covers the request and the items (not timestamps), so two
  dossiers with the same hash hold exactly the same references.

No absolute local path is ever stored: corpus items name a dataset id plus a POSIX path
relative to that dataset's root, user files are named by file name only, and every string in
a dossier is checked for absolute-path patterns.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

DOSSIER_FORMAT_VERSION = "0.1.0"

MAX_ITEMS = 5000
MAX_EXCERPT_CHARS = 400
MAX_WEB_EXCERPT_WORDS = 15  # issue #156: web quotes of 15 words or fewer
MAX_WEB_EXCERPT_CHARS = 120  # hard cap whatever the script or separators
MAX_FEATURES_BYTES = 16_384
MAX_FEATURE_DEPTH = 8

ItemKind = Literal["corpus_piece", "corpus_stat", "web_fact", "user_file"]
Confidence = Literal["high", "medium", "low"]

# A dataset id may be grouped like the corpus manifest names (`humdrum/bach-370-chorales`):
# up to four `/`-separated segments, each starting with a letter or digit.
DatasetId = Annotated[
    str,
    Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}){0,3}$"),
]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ItemId = Annotated[str, Field(pattern=r"^ref-[0-9a-f]{24}$")]
DossierId = Annotated[str, Field(pattern=r"^dos-[0-9a-f]{16}$")]
ShortText = Annotated[str, Field(min_length=1, max_length=400)]
Label = Annotated[str, Field(min_length=1, max_length=200)]

ITEM_ID_RE = re.compile(r"^ref-[0-9a-f]{24}$")
DOSSIER_ID_RE = re.compile(r"^dos-[0-9a-f]{16}$")

# Absolute local paths are found by shape, not by a list of known directories:
# - any `/`-rooted token with at least two segments (`/data/x`, `//Users/me`, `/./a/b`) that
#   does not continue a word, a relative path or a URL (URLs are removed first). A token
#   whose second "segment" is only closing punctuation before a boundary (`/bɑːx/)`,
#   `[/i/ /u/]`, `/i/.`) names no second segment, like `/i/ `, so it is not a path: this is
#   how IPA pronunciations appear in quoted text;
# - home-relative (`~/x`, `~user/x`) and environment-rooted (`$HOME/x`, `${HOME}/x`,
#   `%USERPROFILE%\x`) paths; `~5/8` ("about 5/8") is a ratio, not user `5`'s home;
# - Windows drive paths (`C:\x`, `C:/x`), UNC paths (`\\server\share`) and backslash
#   relative paths that climb out of a folder (`..\..\Users\me` still names a user);
# - `file:` URLs.
# Relative POSIX paths (`scores/a.krn`), ratios (`3/4`) and web URLs are not matched.
#
# Only http(s), ftp(s) and ws(s) URLs are removed first, so `a://Users/me` is still checked.
# A URL ends at whitespace, quotes, `,;|()[]{}` and `\`, so a path glued onto one
# (`https://e.org/x,/Users/me`) is still seen. A balanced `(...)` without `/` or `\` stays
# part of the URL (`https://e.org/a_(b)/c`).
_URL_CHAR = r"""[^\s<>"'`,;|()\[\]{}\\]"""
_URL_RE = re.compile(
    rf"""(?i)\b(?:https?|ftps?|wss?)://(?:{_URL_CHAR}|\([^\s<>"'`,;|()\[\]{{}}\\/]*\))*"""
)
_SEG = r"""[^\s/\\<>"'`|]"""
# a second segment made only of closing punctuation, then a boundary (`/bɑːx/)`, `/i/.`)
_NO_SECOND_SEG = r"""(?![)\]},;:!?.]+(?:$|[\s<>"'`|]))"""
# `~5/8`, `~3.5/4`: a ratio, unless more path follows (`~5/8/x`, `~5/8.x`)
_NOT_RATIO = r"""(?!\d+(?:[.,]\d+)?/\d+(?:[.,]\d+)?(?![\w/\\]|\.\w))"""
_LOCAL_PATH_RE = re.compile(
    rf"""(?<![\w.~/\\-])/+(?:\.{{1,2}}/+)*{_SEG}+/+{_NO_SECOND_SEG}{_SEG}"""
    rf"""|(?<!\w)~{_NOT_RATIO}[\w.-]*[/\\]"""
    r"""|(?:\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|%[A-Za-z_][A-Za-z0-9_]*%)[/\\]"""
    r"""|(?<![A-Za-z0-9])[A-Za-z]:[\\/]"""
    r"""|\\\\[^\\\s]+\\"""
    r"""|(?<![\w.])(?:\.\.\\+)+[^\s\\/<>"'`|]+\\"""
    r"""|(?i:\bfile:)"""
)
# `\/` (any number of backslashes before `/`) is a JSON-style escaped slash
_ESCAPED_SLASH_RE = re.compile(r"\\+/")


def looks_like_local_path(text: str) -> bool:
    """True if `text` contains something shaped like an absolute or home-relative local path.

    Pattern-based and deliberately strict. A protocol-relative URL (`//host/a/b`) is also
    rejected; write it with its scheme. Text is checked as written and once more with
    JSON-style escaped slashes (`\\/Users/x`) read as `/`.
    """
    forms = {text, _ESCAPED_SLASH_RE.sub("/", text)}
    return any(_LOCAL_PATH_RE.search(_URL_RE.sub(" ", f)) is not None for f in forms)


def iter_strings(value: Any) -> Iterator[str]:
    """Every string (keys included) in a JSON-like value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str):
                yield k
            yield from iter_strings(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from iter_strings(v)


def canonical_json(value: Any) -> str:
    """Deterministic JSON used for every hash in this module."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Han, kana, hangul (incl. half-width kana and the CJK extension planes).
_CJK_RE = re.compile(
    "[\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u4dbf\u4e00-\u9fff"
    "\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff]"
)
_WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
# Thai, Lao, Myanmar and Khmer are written without spaces between words: there a combining
# mark still separates, so a quote in those scripts is over-counted rather than one "word".
_NO_SPACE_SCRIPT_RE = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff]")
_MARKS = frozenset({"Mn", "Mc", "Me"})
# Default-ignorable marks (invisible: CGJ, Khmer inherent vowels, Mongolian free variation
# selectors, variation selectors) never join: they still separate words, so they cannot
# hide word boundaries.
_IGNORABLE_MARK_RE = re.compile(
    "[\u034f\u17b4\u17b5\u180b-\u180d\u180f\ufe00-\ufe0f\U000e0100-\U000e01ef]"
)


def _join_marks(text: str) -> str:
    """`text` without the visible combining marks that follow a letter or digit, so a vowel
    sign (Devanagari) or an accent with no precomposed form does not split its word.
    Default-ignorable marks are kept and separate words, as other invisible characters do."""
    out: list[str] = []
    after_word = False
    for c in text:
        if after_word and unicodedata.category(c) in _MARKS and not _IGNORABLE_MARK_RE.match(c):
            continue
        out.append(c)
        after_word = c.isalnum() and not _NO_SPACE_SCRIPT_RE.match(c)
    return "".join(out)


def quote_words(text: str) -> int:
    """Word count used for the web-quote limit (docs/REFERENCES.md). Approximate.

    Words are runs of letters and digits (an inner apostrophe joins them, and visible
    combining marks belong to the letter before them), so hyphens, slashes, zero-width and
    other invisible characters (variation selectors and CGJ included) separate words instead
    of joining them. Han, kana and hangul
    characters count one word per two characters (rounded up). In Thai, Lao, Myanmar and
    Khmer a combining mark still separates (errs strict).
    """
    norm = _join_marks(unicodedata.normalize("NFKC", text))
    cjk = len(_CJK_RE.findall(norm))
    rest = _CJK_RE.sub(" ", norm)
    return len(_WORD_RE.findall(rest)) + (cjk + 1) // 2


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ------------------------------------------------------------------------- sources
def _check_relative_posix(path: str) -> str:
    if not path or len(path) > 1024:
        raise ValueError("path must be 1..1024 characters")
    if "\\" in path or "\x00" in path:
        raise ValueError("path must use '/' separators and no NUL")
    if path.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", path):
        raise ValueError("path must be relative to the dataset root (no absolute paths)")
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("path must be normalised: no empty, '.' or '..' segments")
    return path


DATASET_ID_SEPARATORS = ("-", "_", ".")


def dataset_id_matches(dataset_id: str, source_name: str) -> bool:
    """True if a `DatasetSource.dataset` id names the corpora MANIFEST source `source_name`.

    MANIFEST names (and the corpus index, #155) may contain `/` (`dcml/bach_solo`). An id
    matches when it is the name itself, so an id that contains `/` (where `DatasetId`
    allows it) matches only exactly. A `/`-free id also matches the name with every `/`
    written as one of `-`, `_` or `.` (`dcml-bach_solo`). Several sources can match one
    id (`a/b_c` and `a_b/c` both give `a_b_c`); callers must treat that as ambiguous.
    """
    if dataset_id == source_name:
        return True
    return "/" in source_name and any(
        source_name.replace("/", sep) == dataset_id for sep in DATASET_ID_SEPARATORS
    )


class DatasetSource(_Strict):
    """A file or directory inside a registered dataset (corpus), never an absolute path."""

    type: Literal["dataset"] = "dataset"
    dataset: DatasetId = Field(description="dataset id, e.g. an entry of the corpora MANIFEST")
    path: str | None = Field(
        default=None,
        description="POSIX path relative to the dataset root; omitted for whole-dataset stats",
        # documents the rule for JSON Schema users; the validator below is the real check
        json_schema_extra={
            "pattern": r"^(?![/~])(?![A-Za-z]:)(?!.*(^|/)\.{0,2}(/|$))[^\\\u0000]{1,1024}$"
        },
    )

    @field_validator("path")
    @classmethod
    def _relative(cls, v: str | None) -> str | None:
        return None if v is None else _check_relative_posix(v)


class UrlSource(_Strict):
    type: Literal["url"] = "url"
    url: Annotated[str, Field(pattern=r"^https?://[^\s/]+\S*$", max_length=2000)]


class UserSource(_Strict):
    """A file the user supplied, named by file name only (where it lives is not recorded)."""

    type: Literal["user"] = "user"
    filename: Annotated[str, Field(min_length=1, max_length=255)]

    @field_validator("filename")
    @classmethod
    def _basename(cls, v: str) -> str:
        if "/" in v or "\\" in v or v in (".", "..") or "\x00" in v or re.match(r"^[A-Za-z]:", v):
            raise ValueError("filename must be a bare file name, not a path")
        return v


Source = Annotated[DatasetSource | UrlSource | UserSource, Field(discriminator="type")]

_SOURCE_TYPE_FOR_KIND: dict[str, str] = {
    "corpus_piece": "dataset",
    "corpus_stat": "dataset",
    "web_fact": "url",
    "user_file": "user",
}


# ------------------------------------------------------------------------ licences
class Licence(_Strict):
    """Licence of one item, as stated by its provider. The flags are always explicit."""

    id: Label = Field(description="SPDX-like id or the provider's wording, e.g. CC-BY-NC-SA-4.0")
    non_commercial: bool
    share_alike: bool
    no_derivatives: bool = False
    attribution_required: bool = True
    notes: ShortText | None = None


class LicenceSummary(_Strict):
    """Union of the licence restrictions of a set of items (the most restrictive wins)."""

    non_commercial: bool = False
    share_alike: bool = False
    no_derivatives: bool = False
    attribution_required: bool = False
    licences: list[Label] = Field(default_factory=list, description="sorted, distinct ids")
    restricted_by: dict[str, list[ItemId]] = Field(
        default_factory=dict,
        description="flag name -> sorted ids of the items that set it",
    )


_FLAGS = ("non_commercial", "share_alike", "no_derivatives", "attribution_required")


def licence_summary(items: Iterable[ReferenceItem]) -> LicenceSummary:
    """Propagate licence flags: a flag is set if any item sets it."""
    by: dict[str, set[str]] = {f: set() for f in _FLAGS}
    ids: set[str] = set()
    for it in items:
        ids.add(it.license.id)
        for f in _FLAGS:
            if getattr(it.license, f):
                by[f].add(it.id)
    return LicenceSummary(
        **{f: bool(by[f]) for f in _FLAGS},
        licences=sorted(ids),
        restricted_by={f: sorted(v) for f, v in by.items() if v},
    )


def is_looser(a: Licence, b: Licence) -> bool:
    """True if `a` lacks a restriction that `b` has."""
    return any(getattr(b, f) and not getattr(a, f) for f in _FLAGS)


def merge_licence(a: Licence, b: Licence) -> Licence:
    """The more restrictive combination of two statements about the same item.

    If `b` sets no flag that `a` lacks, nothing tightens and `a` is returned unchanged (a
    different id or notes alone do not change it). If `b` is at least as strict as `a` in
    every flag, `b`'s id is kept. Only when each sets a flag the other lacks are the two ids
    combined (`A + B`).
    """
    if not is_looser(a, b):
        return a
    lic_id = b.id if not is_looser(b, a) else " + ".join(sorted({a.id, b.id}))
    notes = " | ".join(n for n in (a.notes, b.notes) if n) or None
    return Licence(
        id=lic_id[:200],
        non_commercial=a.non_commercial or b.non_commercial,
        share_alike=a.share_alike or b.share_alike,
        no_derivatives=a.no_derivatives or b.no_derivatives,
        attribution_required=a.attribution_required or b.attribution_required,
        notes=notes[:400] if notes else None,
    )


# --------------------------------------------------------------------------- items
def _json_depth(v: Any, d: int = 0) -> int:
    if isinstance(v, dict):
        return max((_json_depth(x, d + 1) for x in v.values()), default=d + 1)
    if isinstance(v, list):
        return max((_json_depth(x, d + 1) for x in v), default=d + 1)
    return d


def content_hash_of(sha256: str | None, excerpt: str | None, features: dict[str, JsonValue]) -> str:
    """The content part of an item's stable key."""
    if sha256 is not None:
        return sha256
    return sha256_text(canonical_json({"excerpt": excerpt, "features": features}))


def item_id_for(kind: str, source: BaseModel, content_hash: str) -> str:
    key = canonical_json([kind, source.model_dump(mode="json"), content_hash])
    return "ref-" + sha256_text(key)[:24]


class ReferenceItem(_Strict):
    """One reference with its own provenance. Build new ones with `ReferenceItem.create`."""

    id: ItemId = Field(description="derived from kind, source and content hash")
    kind: ItemKind
    source: Source
    license: Licence
    retrieved_at: AwareDatetime = Field(description="when the source was actually accessed")
    sha256: Sha256 | None = Field(
        default=None, description="hash of the underlying file or page, where applicable"
    )
    title: Label | None = Field(default=None, description="human-readable title (display only)")
    composer: Label | None = Field(
        default=None, description="plain composer name (a future note link target, #158)"
    )
    generated: bool = Field(
        default=False,
        description="true if a machine wrote this item (builder/indexer), false if a person did",
    )
    excerpt: Annotated[str, Field(min_length=1, max_length=MAX_EXCERPT_CHARS)] | None = Field(
        default=None, description="a short excerpt or quote; never a full text or score"
    )
    features: dict[str, JsonValue] = Field(
        default_factory=dict, description="derived numbers or labels (not note-level content)"
    )
    confidence: Confidence

    @model_validator(mode="after")
    def _consistent(self) -> ReferenceItem:
        want = _SOURCE_TYPE_FOR_KIND[self.kind]
        if self.source.type != want:
            raise ValueError(f"{self.kind} items need a {want!r} source, got {self.source.type!r}")
        if self.kind == "corpus_piece" and isinstance(self.source, DatasetSource):
            if self.source.path is None:
                raise ValueError("corpus_piece needs a path relative to the dataset root")
        if self.kind == "web_fact":
            if self.excerpt is None:
                raise ValueError("web_fact needs a short quote in 'excerpt'")
            if len(self.excerpt) > MAX_WEB_EXCERPT_CHARS:
                raise ValueError(
                    f"web_fact quotes are limited to {MAX_WEB_EXCERPT_CHARS} characters"
                )
            if quote_words(self.excerpt) > MAX_WEB_EXCERPT_WORDS:
                raise ValueError(f"web_fact quotes are limited to {MAX_WEB_EXCERPT_WORDS} words")
        if self.kind == "user_file" and self.sha256 is None:
            raise ValueError("user_file items need the file's sha256")
        if self.excerpt is None and not self.features:
            raise ValueError("give a short excerpt or derived features")
        if len(canonical_json(self.features).encode("utf-8")) > MAX_FEATURES_BYTES:
            raise ValueError(f"features exceed {MAX_FEATURES_BYTES} bytes of JSON")
        if _json_depth(self.features) > MAX_FEATURE_DEPTH:
            raise ValueError(f"features nest deeper than {MAX_FEATURE_DEPTH} levels")
        bad = [s for s in iter_strings(self.model_dump(mode="json")) if looks_like_local_path(s)]
        if bad:
            raise ValueError("absolute local paths are not stored (docs/REFERENCES.md)")
        if self.id != self.expected_id():
            raise ValueError(f"id {self.id} does not match its key (expected {self.expected_id()})")
        return self

    @property
    def content_hash(self) -> str:
        return content_hash_of(self.sha256, self.excerpt, self.features)

    @property
    def slug(self) -> str:
        """Stable, filesystem-safe name (the id itself), e.g. for a note file name."""
        return self.id

    @property
    def display_title(self) -> str:
        """Readable title: `title`, else the source's last path part / URL / file name."""
        if self.title:
            return self.title
        src = self.source
        if isinstance(src, DatasetSource):
            return src.path.rsplit("/", 1)[-1] if src.path else f"{src.dataset} (statistics)"
        if isinstance(src, UrlSource):
            return src.url
        return src.filename

    def expected_id(self) -> str:
        return item_id_for(self.kind, self.source, self.content_hash)

    @classmethod
    def create(cls, **fields: Any) -> ReferenceItem:
        """Validate `fields` (without `id`) and derive the stable id."""
        if "id" in fields:
            raise ValueError("'id' is derived; do not pass it")
        return cls.model_validate({**fields, "id": _derive_id_from_raw(fields)})

    @classmethod
    def from_input(cls, data: dict[str, Any]) -> ReferenceItem:
        """Accept a user-written item with or without `id` (a given id is verified)."""
        if "id" in data:
            return cls.model_validate(data)
        return cls.create(**data)


class _ItemDraft(_Strict):
    """The fields that make up the stable key, validated before the id exists."""

    model_config = ConfigDict(extra="ignore", frozen=True)
    kind: ItemKind
    source: Source
    sha256: Sha256 | None = None
    excerpt: str | None = None
    features: dict[str, JsonValue] = Field(default_factory=dict)


def _derive_id_from_raw(fields: dict[str, Any]) -> str:
    d = _ItemDraft.model_validate(fields)
    return item_id_for(d.kind, d.source, content_hash_of(d.sha256, d.excerpt, d.features))


# ------------------------------------------------------------------------ requests
def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


class RequestDescriptor(_Strict):
    """What a dossier is about. Two descriptors that normalise equally share one dossier."""

    target: Label | None = Field(default=None, description="a target piece or style")
    composer: Label | None = None
    period: Label | None = None
    form: Label | None = None

    @model_validator(mode="after")
    def _non_empty(self) -> RequestDescriptor:
        if not any((self.target, self.composer, self.period, self.form)):
            raise ValueError("give at least one of target, composer, period, form")
        for s in iter_strings(self.model_dump()):
            if looks_like_local_path(s):
                raise ValueError("absolute local paths are not stored")
        return self

    def key(self) -> dict[str, str | None]:
        """Normalised form (NFC, collapsed whitespace, case-folded) used for the dossier id."""
        return {k: (None if v is None else _norm(v)) for k, v in self.model_dump().items()}

    def dossier_id(self) -> str:
        return "dos-" + sha256_text(canonical_json(self.key()))[:16]

    def display_title(self) -> str:
        """Readable title, e.g. `waltz · Nobody · synthetic waltz` (fields as written)."""
        parts = (self.form, self.composer, self.period, self.target)
        return " · ".join(p for p in parts if p)


_SLUG_DROP = re.compile(r"[^\w-]+", re.UNICODE)


def safe_slug(text: str, max_len: int = 80) -> str:
    """Filesystem- and link-safe form of a plain name (composer, dataset, title).

    NFKC, lower case, runs of anything but letters, digits, `_` and `-` become `-`. Letters
    outside ASCII are kept. Returns `untitled` for text with nothing usable.
    """
    s = _SLUG_DROP.sub("-", unicodedata.normalize("NFKC", text).casefold()).strip("-_")
    s = re.sub(r"-{2,}", "-", s)[:max_len].strip("-_")
    return s or "untitled"


# ------------------------------------------------------------------------ dossiers
def dossier_content_hash(request: RequestDescriptor, items: Iterable[ReferenceItem]) -> str:
    """Hash over the request and the items (sorted by id); timestamps are not included."""
    payload = {
        "format_version": DOSSIER_FORMAT_VERSION,
        "request": request.key(),
        "items": [it.model_dump(mode="json") for it in sorted(items, key=lambda i: i.id)],
    }
    return sha256_text(canonical_json(payload))


class Dossier(_Strict):
    """A saved, reusable set of references for one request. Build with `Dossier.build`."""

    format_version: Literal["0.1.0"] = "0.1.0"
    id: DossierId = Field(description="derived from the normalised request")
    request: RequestDescriptor
    created_at: AwareDatetime
    updated_at: AwareDatetime
    items: list[ReferenceItem] = Field(default_factory=list, max_length=MAX_ITEMS)
    content_hash: Sha256 = Field(description="sha256 over request and items, see ADR-0008")
    licence_summary: LicenceSummary = Field(description="propagated flags of all items")

    @model_validator(mode="after")
    def _consistent(self) -> Dossier:
        if self.id != self.request.dossier_id():
            raise ValueError(
                f"id {self.id} does not match the request ({self.request.dossier_id()})"
            )
        ids = [it.id for it in self.items]
        if ids != sorted(set(ids)):
            raise ValueError("items must be unique and sorted by id")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at is before created_at")
        want = dossier_content_hash(self.request, self.items)
        if self.content_hash != want:
            raise ValueError(f"content_hash mismatch (expected {want})")
        if self.licence_summary != licence_summary(self.items):
            raise ValueError("licence_summary does not match the items")
        return self

    @classmethod
    def build(
        cls,
        request: RequestDescriptor,
        items: Iterable[ReferenceItem],
        *,
        created_at: Any,
        updated_at: Any | None = None,
    ) -> Dossier:
        """Sort and dedupe `items` by id and compute the derived fields.

        Duplicates are combined with `merge_item`: the first statement's metadata wins, and
        the licence restrictions of every statement accumulate.
        """
        uniq: dict[str, ReferenceItem] = {}
        for it in items:
            old = uniq.get(it.id)
            uniq[it.id] = it if old is None else merge_item(old, it)[0]
        ordered = [uniq[k] for k in sorted(uniq)]
        return cls(
            id=request.dossier_id(),
            request=request,
            created_at=created_at,
            updated_at=updated_at if updated_at is not None else created_at,
            items=ordered,
            content_hash=dossier_content_hash(request, ordered),
            licence_summary=licence_summary(ordered),
        )

    @property
    def slug(self) -> str:
        """Stable, filesystem-safe name (the id itself), e.g. for a note file name."""
        return self.id

    @property
    def display_title(self) -> str:
        return self.request.display_title()

    def item(self, item_id: str) -> ReferenceItem | None:
        for it in self.items:
            if it.id == item_id:
                return it
        return None


def composition_licence(dossier: Dossier, used_item_ids: Iterable[str]) -> LicenceSummary:
    """Licence flags a composition inherits from the dossier items it uses.

    Raises `KeyError` for an id that is not in the dossier: a composition must never cite an
    item whose licence is unknown.
    """
    by_id = {it.id: it for it in dossier.items}
    used = []
    for i in used_item_ids:
        if i not in by_id:
            raise KeyError(f"item {i!r} is not in dossier {dossier.id}")
        used.append(by_id[i])
    return licence_summary(used)


# --------------------------------------------------------------------- merging
Outcome = Literal["added", "duplicate", "merged"]
_KEPT_FIELDS = (
    "excerpt",
    "features",
    "confidence",
    "title",
    "composer",
    "generated",
    "retrieved_at",
)


@dataclass(frozen=True)
class ItemResult:
    """What happened to one item on `add_items` / `append`."""

    id: str
    outcome: Outcome
    note: str = ""


def merge_item(existing: ReferenceItem, new: ReferenceItem) -> tuple[ReferenceItem, ItemResult]:
    """Combine two statements about the same reference (same id).

    The existing item wins, except that licence restrictions only ever accumulate: if the new
    statement sets a flag the old one did not, the flag is added (`merged`). Other differences
    (excerpt, features, confidence, a licence id or notes that tighten no flag, ...) are kept
    as they were and reported in the note.
    """
    if existing.id != new.id:
        raise ValueError("merge_item needs two items with the same id")
    if existing == new:
        return existing, ItemResult(existing.id, "duplicate")
    lic = merge_licence(existing.license, new.license)
    others = [f for f in _KEPT_FIELDS if getattr(existing, f) != getattr(new, f)]
    if lic == existing.license and new.license != existing.license:
        others.append("license")
    note = f"kept existing {', '.join(others)}" if others else ""
    if lic != existing.license:
        merged = ReferenceItem.model_validate({**existing.model_dump(), "license": lic})
        return merged, ItemResult(existing.id, "merged", ("licence restricted; " + note).strip())
    return existing, ItemResult(existing.id, "duplicate", note)

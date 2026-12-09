"""Data for the Obsidian export (#158): composer names, eras, category labels, note names.

The mappings live in `data/composers.yaml` and `data/vault.yaml`, not in code. Eras are
coarse conventional groupings (see the YAML header and docs/OBSIDIAN.md).
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from importlib.resources import files
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(min_length=1, max_length=200)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Era(_Strict):
    name: Name
    composers: list[Name]


class ComposerData(_Strict):
    """`data/composers.yaml`."""

    version: int
    drop: list[str] = Field(default_factory=list)
    prefixes: dict[Name, Name] = Field(default_factory=dict)
    aliases: dict[Name, list[Name]] = Field(default_factory=dict)
    other_era: Name
    eras: list[Era]

    @model_validator(mode="after")
    def _unique(self) -> ComposerData:
        names = [e.name for e in self.eras] + [self.other_era]
        if len(set(names)) != len(names):
            raise ValueError("era names must be unique (other_era included)")
        seen: dict[str, str] = {}
        for e in self.eras:
            for c in e.composers:
                if c in seen:
                    raise ValueError(f"{c!r} is in two eras: {seen[c]}, {e.name}")
                seen[c] = e.name
        return self

    @property
    def era_names(self) -> list[str]:
        """All eras in display order, `other_era` last."""
        return [e.name for e in self.eras] + [self.other_era]

    def era_of(self, composer: str) -> str:
        for e in self.eras:
            if composer in e.composers:
                return e.name
        return self.other_era

    def normalise(self, raw: str) -> list[str]:
        """Canonical composer names for one raw name (empty if it is not a composer)."""
        c = " ".join(raw.split())
        if not c or c in self.drop:
            return []
        for prefix, target in self.prefixes.items():
            if c.startswith(prefix):
                return [target]
        return list(self.aliases.get(c, [c]))


class VaultData(_Strict):
    """`data/vault.yaml`."""

    version: int
    categories: dict[Name, Name] = Field(default_factory=dict)
    main_extensions: list[Name] = Field(default_factory=list)

    def category_label(self, category: str) -> str:
        return self.categories.get(category, category)


def _load(name: str) -> Any:
    text = files("musicascript.references").joinpath("data", name).read_text(encoding="utf-8")
    return yaml.safe_load(text)


@lru_cache(maxsize=1)
def composer_data() -> ComposerData:
    return ComposerData.model_validate(_load("composers.yaml"))


@lru_cache(maxsize=1)
def vault_data() -> VaultData:
    return VaultData.model_validate(_load("vault.yaml"))


# ------------------------------------------------------------------ note names
# Characters that break a file name on some OS or an Obsidian [[link]] (as the first
# vault generator replaced them), plus control characters.
_NOTE_BAD = re.compile(r'[\\/:*?"<>|#^\[\]%$\x00-\x1f\x7f]')
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{p}{n}" for p in ("COM", "LPT") for n in [*"123456789", "¹", "²", "³"]}
)
MAX_NOTE_NAME_BYTES = 200


def note_name(text: str) -> str:
    """File-name-safe and link-safe note name that keeps the text readable.

    Unlike `safe_slug` (used for ids), this keeps case, spaces and punctuation so names
    match the existing vault (e.g. `J.S. Bach`, `CC BY-NC-SA 4.0`). It also:

    - replaces `\\ / : * ? " < > | # ^ [ ] % $` and control characters with `-` (`%%`
      would open an Obsidian comment inside a link, `$` a formula);
    - strips leading dots and trailing dots and spaces (hidden or invalid on Windows);
    - renames Windows device names (`CON`, `nul.txt`, `COM1`, ...) to `CON_`, `nul_.txt`;
    - caps the UTF-8 length at 200 bytes.
    """
    s = _NOTE_BAD.sub("-", unicodedata.normalize("NFC", text)).strip()
    s = s.lstrip(".").rstrip(". ")
    raw = s.encode("utf-8")
    if len(raw) > MAX_NOTE_NAME_BYTES:
        s = raw[:MAX_NOTE_NAME_BYTES].decode("utf-8", "ignore").rstrip(". ")
    if not s:
        return "untitled"
    base, dot, rest = s.partition(".")
    if base.rstrip(" ").upper() in _WINDOWS_RESERVED:
        s = f"{base}_{dot}{rest}"
    return s


class NameRegistry:
    """Hands out vault-wide unique note names.

    Obsidian resolves `[[name]]` by file name across the whole vault, and macOS and Windows
    file systems ignore case, so two notes must not share a name up to case and Unicode
    normalisation. The first claim of a name gets it; a later, different key gets
    `name (2)`, `name (3)`, ... The same key always gets the same name.
    """

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], str] = {}
        self._taken: set[str] = set()

    @staticmethod
    def _fold(name: str) -> str:
        return unicodedata.normalize("NFC", name).casefold()

    def claim(self, kind: str, key: str, wanted: str) -> str:
        k = (kind, key)
        if k in self._by_key:
            return self._by_key[k]
        base = note_name(wanted)
        name, n = base, 1
        while self._fold(name) in self._taken:
            n += 1
            name = f"{base} ({n})"
        self._taken.add(self._fold(name))
        self._by_key[k] = name
        return name

    def get(self, kind: str, key: str) -> str | None:
        return self._by_key.get((kind, key))

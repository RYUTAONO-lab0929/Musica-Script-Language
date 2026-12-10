"""Knowledge profile format (Pydantic models, `extra="forbid"`).

Two documents make up a *knowledge pack* (see docs/KNOWLEDGE_PROFILES.md):

- a **source registry** (`sources.yaml`): every source a claim may cite, with its type,
  bibliographic data, license / usage terms and retrieval date;
- **profiles** (`profiles/*.yaml`): one composer, period, work-group or culture each. A profile
  holds *claims* grouped by the PRODUCT_SPEC §A dimensions. Every claim cites at least one
  source id, carries a status and a confidence, and may bind theory rule ids (classified per
  §D) and generator algorithm ids.

These models check *structure* only. Cross-references (unknown source ids, unknown rule ids,
12-EDO rules under a non-12 tuning, ...) are checked by `musicascript.knowledge.loader`.
"""

from __future__ import annotations

import datetime
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PROFILE_FORMAT_VERSION = "0.1.0"

SourceId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]*(-[A-Za-z0-9]+)*$", max_length=64)]
ProfileId = Annotated[
    str, Field(pattern=r"^[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*$", max_length=96)
]
ClaimId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=64)]
Tag = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=48)]
# Tuning keys as produced by `musicascript.theory.tuning_key`: edo<n>, ratios<k>, cents<k>.
TuningKey = Annotated[str, Field(pattern=r"^(edo|ratios|cents)[1-9][0-9]*$")]
Text = Annotated[str, Field(min_length=1, max_length=4000)]
ShortText = Annotated[str, Field(min_length=1, max_length=400)]

SourceType = Literal[
    "book",
    "article",
    "thesis",
    "score-edition",
    "corpus",
    "dataset",
    "recording",
    "lecture",
    "composer-writing",
    "web",
    "synthetic-test",
]
ProfileKind = Literal["composer", "period", "work-group", "culture"]
ClaimStatus = Literal["established", "supported", "contested", "hypothesis"]
Confidence = Literal["high", "medium", "low"]
# PRODUCT_SPEC §D classification of a rule binding. The first four are theory rule kinds;
# `intentional-exception` marks a rule the profile's music deliberately breaks.
BindingKind = Literal["hard", "soft", "statistical", "aesthetic", "intentional-exception"]
AlgorithmStatus = Literal["implemented", "planned"]
# How much of a source was actually read (issues #251, #255).
# - `full`: the text was read.
# - `partial`: only some parts were read; `read_parts` names them. `partial` counts as
#   consulted for a claim ONLY when that claim's locator points inside a read part. Where the
#   locator cannot be checked against what was read, `partial` is treated as record-only: no
#   `read_parts`, no locator, a section range (`§1–3`, `§1-3`, `§§1-3`), or a locator with any
#   part that is not a single `§` section (`ch. 3, §1.2`, `p. 12`, `§1.4, Figs 1.4.1`) (#259).
# - `record-only`: bibliographic record, contents list, abstract or publisher extract only.
# - `unknown`: not recorded; treated like `record-only` by validation.
Consultation = Literal["full", "partial", "record-only", "unknown"]
CONSULTED_TEXT: frozenset[str] = frozenset({"full", "partial"})
# A section number as used in claim locators: `§2`, `§1.4`, `§2.5.9`.
SectionLocator = Annotated[str, Field(pattern=r"^§[0-9]+(\.[0-9]+)*$", max_length=32)]
_SECTION = re.compile(r"§\s*([0-9]+(?:\.[0-9]+)*)")
# Separators between the parts of a claim locator (`§1.6, §2.5.9`).
_LOCATOR_SEP = re.compile(r"[,;]")


def locator_sections(locator: str | None) -> list[tuple[str, ...]]:
    """Section numbers cited in a locator: `"§1.6, §2.5.9"` -> `[("1", "6"), ("2", "5", "9")]`."""
    return [tuple(m.group(1).split(".")) for m in _SECTION.finditer(locator or "")]


def checkable_sections(locator: str | None) -> list[tuple[str, ...]] | None:
    """The `§` sections of a locator that can be checked against `read_parts`, or None.

    A checkable locator is one or more single `§` sections separated by commas or semicolons:
    `"§1.6, §2.5.9"` -> `[("1", "6"), ("2", "5", "9")]`. Anything else is None (#259): no
    locator, a range (`§1–3`, `§1-3`, `§§1-3`), or any part that is not a single `§` section
    (`ch. 3, §1.2`, `p. 12`, `§1.4, Figs 1.4.1-1.4.2`). Reading such a locator by its first
    section would overstate how much of the source was read."""
    if not locator or not locator.strip():
        return None
    out: list[tuple[str, ...]] = []
    for part in _LOCATOR_SEP.split(locator):
        m = _SECTION.fullmatch(part.strip())
        if m is None:
            return None
        out.append(tuple(m.group(1).split(".")))
    return out


def locator_within(locator: str | None, read_parts: list[str]) -> bool:
    """True if `locator` is checkable (see `checkable_sections`) and every cited section lies
    inside one of `read_parts` (`§1` covers `§1` and `§1.4`, not `§10`). Anything else cannot be
    checked against what was read and is False."""
    cited = checkable_sections(locator)
    parts = [p for r in read_parts for p in locator_sections(r)]
    if not cited or not parts:
        return False
    return all(any(c[: len(p)] == p for p in parts) for c in cited)


DIMENSIONS: tuple[str, ...] = (
    "melody",
    "harmony",
    "counterpoint",
    "voice_leading",
    "rhythm",
    "meter",
    "form",
    "motif_development",
    "tuning",
    "orchestration",
    "timbre",
    "dynamics",
    "articulation",
    "silence",
    "resonance",
    "spatial_composition",
    "philosophy",
    "historical_context",
    "period_traits",
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ------------------------------------------------------------------------- sources
class Source(_Strict):
    id: SourceId
    type: SourceType
    title: ShortText
    author: list[ShortText] = Field(default_factory=list)
    year: int | None = Field(default=None, ge=-3000, le=2100)
    publisher: ShortText | None = None
    url: Annotated[str, Field(pattern=r"^https?://\S+$", max_length=2000)] | None = None
    license: ShortText = Field(description="license or usage terms as stated by the provider")
    retrieved: datetime.date = Field(description="date the source was actually accessed")
    stored_in_repo: Literal["no", "derived-data-only"] = "no"
    consulted: Consultation = Field(
        default="unknown",
        description=(
            "how much of the source was read: full | partial (only `read_parts`; consulted "
            "only for claims whose locator points inside them) | record-only (record, "
            "contents, abstract or extract only) | unknown (treated as record-only)"
        ),
    )
    read_parts: list[SectionLocator] = Field(
        default_factory=list,
        max_length=64,
        description=(
            "for consulted: partial, the sections that were read (e.g. `§1`, `§2.5`); without "
            "them a partial source counts as record-only for every claim"
        ),
    )
    notes: Text | None = None

    @property
    def text_consulted(self) -> bool:
        """True if (part of) the text itself was read, not only the bibliographic record."""
        return self.consulted in CONSULTED_TEXT

    def consulted_for(self, locator: str | None) -> bool:
        """True if the text behind a citation with this locator was read: always for `full`;
        for `partial` only when the locator points inside `read_parts` (see `Consultation`)."""
        if self.consulted == "full":
            return True
        return self.consulted == "partial" and locator_within(locator, self.read_parts)

    @model_validator(mode="after")
    def _locatable(self) -> Source:
        if self.type != "synthetic-test" and self.publisher is None and self.url is None:
            raise ValueError(f"source {self.id}: give a publisher or a url")
        if self.type == "synthetic-test" and not self.id.startswith("TEST-"):
            raise ValueError(f"synthetic-test source {self.id}: id must start with 'TEST-'")
        if self.type != "synthetic-test" and self.id.startswith("TEST-"):
            raise ValueError(f"source {self.id}: 'TEST-' ids are reserved for synthetic-test")
        if self.read_parts and self.consulted != "partial":
            raise ValueError(f"source {self.id}: read_parts is only for consulted: partial")
        return self


class SourceRegistry(_Strict):
    format_version: Literal["0.1.0"]
    sources: list[Source] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> SourceRegistry:
        seen: set[str] = set()
        for s in self.sources:
            if s.id in seen:
                raise ValueError(f"duplicate source id {s.id}")
            seen.add(s.id)
        return self


# ------------------------------------------------------------------------ profiles
class Citation(_Strict):
    id: SourceId
    locator: ShortText | None = Field(default=None, description="page, section, bar, track...")


class RuleBinding(_Strict):
    rule: Annotated[str, Field(min_length=3, max_length=200)]
    kind: BindingKind


class AlgorithmBinding(_Strict):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$", max_length=200)]
    status: AlgorithmStatus


class Claim(_Strict):
    id: ClaimId
    statement: Text = Field(description="our own summary; never copied text")
    sources: Annotated[list[Citation], Field(min_length=1)]
    status: ClaimStatus
    confidence: Confidence
    rules: list[RuleBinding] = Field(default_factory=list)
    algorithms: list[AlgorithmBinding] = Field(default_factory=list)
    notes: Text | None = None


class Dimensions(_Strict):
    melody: list[Claim] = Field(default_factory=list)
    harmony: list[Claim] = Field(default_factory=list)
    counterpoint: list[Claim] = Field(default_factory=list)
    voice_leading: list[Claim] = Field(default_factory=list)
    rhythm: list[Claim] = Field(default_factory=list)
    meter: list[Claim] = Field(default_factory=list)
    form: list[Claim] = Field(default_factory=list)
    motif_development: list[Claim] = Field(default_factory=list)
    tuning: list[Claim] = Field(default_factory=list)
    orchestration: list[Claim] = Field(default_factory=list)
    timbre: list[Claim] = Field(default_factory=list)
    dynamics: list[Claim] = Field(default_factory=list)
    articulation: list[Claim] = Field(default_factory=list)
    silence: list[Claim] = Field(default_factory=list)
    resonance: list[Claim] = Field(default_factory=list)
    spatial_composition: list[Claim] = Field(default_factory=list)
    philosophy: list[Claim] = Field(default_factory=list)
    historical_context: list[Claim] = Field(default_factory=list)
    period_traits: list[Claim] = Field(default_factory=list)

    def items(self) -> list[tuple[str, list[Claim]]]:
        return [(d, getattr(self, d)) for d in DIMENSIONS]


class Period(_Strict):
    start: int | None = Field(default=None, ge=-3000, le=2100)
    end: int | None = Field(default=None, ge=-3000, le=2100)
    label: ShortText | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Period:
        if self.start is not None and self.end is not None and self.start > self.end:
            raise ValueError("period.start must not be after period.end")
        return self


class Scope(_Strict):
    """Where the profile applies. Rule bindings must stay inside their ruleset's scope."""

    tunings: list[TuningKey] = Field(
        default_factory=list, description="tuning keys (edo12, edo19, ratios7...); [] = unspecified"
    )
    styles: list[Tag] = Field(
        default_factory=list, description="style tags matched against a piece's meta.style"
    )
    period: Period | None = None
    cultures: list[Tag] = Field(default_factory=list)


class Profile(_Strict):
    format_version: Literal["0.1.0"]
    id: ProfileId
    kind: ProfileKind
    name: ShortText
    summary: Text | None = None
    parent: ProfileId | None = Field(
        default=None, description="e.g. a work-group's composer profile; reference only"
    )
    scope: Scope = Field(default_factory=Scope)
    dimensions: Dimensions = Field(default_factory=Dimensions)
    limitations: Annotated[list[Text], Field(min_length=1)]

    @model_validator(mode="after")
    def _claim_ids_unique(self) -> Profile:
        seen: set[str] = set()
        for _, claims in self.dimensions.items():
            for c in claims:
                if c.id in seen:
                    raise ValueError(f"duplicate claim id {c.id}")
                seen.add(c.id)
        if self.parent == self.id:
            raise ValueError("a profile cannot be its own parent")
        return self

    def claims(self) -> list[tuple[str, Claim]]:
        return [(d, c) for d, cs in self.dimensions.items() for c in cs]

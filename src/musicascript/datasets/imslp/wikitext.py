"""Parsers for IMSLP wikitext templates (composer categories and work pages)."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field

# Bump when parsing output changes: stored pages with an older version are re-parsed offline.
PARSER_VERSION = 1

_HEADER = re.compile(r"^(=+)\s*(.*?)\s*\1\s*$")
_LINK = re.compile(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]")
_TPL_LINK = re.compile(r"\{\{Link(?:Arr|Ed|Perf|Name)?\|([^{}]*)\}\}")
_YEAR = re.compile(r"(\d{3,4})")


def clean(value: str) -> str:
    """Strip common wiki markup from a field value (links, simple Link* templates)."""

    def tpl(m: re.Match[str]) -> str:
        parts = [p for p in m.group(1).split("|") if p and not p.isdigit()]
        return " ".join(parts[:2])

    value = _TPL_LINK.sub(tpl, value)
    value = _LINK.sub(lambda m: m.group(1), value)
    value = re.sub(r"'''?|<[^>]+>", "", value)
    return " ".join(value.split())


def _template_blocks(text: str, name: str) -> list[tuple[int, str]]:
    """Return (start_offset, body) for each top-level ``{{#fte:<name>`` block."""
    out: list[tuple[int, str]] = []
    needle = "{{#fte:" + name
    i = text.find(needle)
    while i != -1:
        depth, j = 0, i
        while j < len(text):
            if text.startswith("{{", j):
                depth += 1
                j += 2
                continue
            if text.startswith("}}", j):
                depth -= 1
                j += 2
                if depth == 0:
                    break
                continue
            j += 1
        out.append((i, text[i + len(needle) : j - 2]))
        i = text.find(needle, j)
    return out


def _split_top(body: str) -> list[str]:
    """Split on ``|`` outside ``[[...]]`` and ``{{...}}``."""
    parts: list[str] = []
    depth, buf, i = 0, [], 0
    while i < len(body):
        two = body[i : i + 2]
        if two in ("[[", "{{"):
            depth += 1
            buf.append(two)
            i += 2
            continue
        if two in ("]]", "}}") and depth > 0:
            depth -= 1
            buf.append(two)
            i += 2
            continue
        if body[i] == "|" and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(body[i])
        i += 1
    parts.append("".join(buf))
    return parts


def parse_fields(body: str) -> dict[str, str]:
    """Parse top-level ``|Key=Value`` fields (several may share one line)."""
    fields: dict[str, str] = {}
    for seg in _split_top(body)[1:]:
        if "=" not in seg:
            continue
        key, value = seg.split("=", 1)
        key = key.strip()
        if key and "\n" not in key:
            fields[key] = value.strip()
    return fields


def year_of(value: str | None) -> int | None:
    if not value:
        return None
    m = _YEAR.search(value)
    return int(m.group(1)) if m else None


@dataclass
class ComposerInfo:
    birth_date: str | None
    death_date: str | None
    birth_year: int | None
    death_year: int | None
    period: str | None
    nationality: str | None


def parse_composer(wikitext: str) -> ComposerInfo:
    text = wikitext.replace("{{#imslpcomposer:", "{{#fte:imslpcomposer")
    blocks = _template_blocks(text, "imslpcomposer") or _template_blocks(text, "person")
    f = parse_fields(blocks[0][1]) if blocks else {}

    def date(prefix: str) -> str | None:
        if f.get(f"{prefix} Date"):
            return f[f"{prefix} Date"]
        y = f.get(f"{prefix} Year")
        if not y:
            return None
        parts = [y, f.get(f"{prefix} Month", ""), f.get(f"{prefix} Day", "")]
        return "-".join(p for p in parts if p)

    birth = date("Born") or date("Birth")
    death = date("Died") or date("Death")
    return ComposerInfo(
        birth_date=birth,
        death_date=death,
        birth_year=year_of(birth),
        death_year=year_of(death),
        period=clean(f.get("Time Period", "")) or None,
        nationality=clean(f.get("Nationality", "")) or None,
    )


@dataclass
class FileEntry:
    kind: str  # "score" | "recording"
    file_name: str
    section: str
    description: str
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def fmt(self) -> str:
        return self.file_name.rsplit(".", 1)[-1].lower() if "." in self.file_name else ""


@dataclass
class WorkInfo:
    info: dict[str, str]
    files: list[FileEntry]


class SectionIndex:
    """Heading path (e.g. ``Arrangements / For Piano``) at any offset, in O(log n) per lookup.

    A heading applies from the end of its line onward.
    """

    def __init__(self, text: str) -> None:
        self._ends: list[int] = []
        self._paths: list[str] = []
        heads: list[tuple[int, str]] = []
        pos = 0
        for line in text.splitlines(keepends=True):
            m = _HEADER.match(line.strip())
            if m:
                level = len(m.group(1))
                heads = [h for h in heads if h[0] < level] + [(level, clean(m.group(2)))]
                self._ends.append(pos + len(line.splitlines()[0]))
                self._paths.append(" / ".join(h[1] for h in heads))
            pos += len(line)

    def at(self, offset: int) -> str:
        i = bisect_right(self._ends, offset) - 1
        return self._paths[i] if i >= 0 else ""


def parse_work(wikitext: str) -> WorkInfo:
    files: list[FileEntry] = []
    sections = SectionIndex(wikitext)
    for kind, tpl in (("score", "imslpfile"), ("recording", "imslpaudio")):
        for start, body in _template_blocks(wikitext, tpl):
            f = parse_fields(body)
            section = sections.at(start)
            n = 1
            while f.get(f"File Name {n}"):
                files.append(
                    FileEntry(
                        kind=kind,
                        file_name=f[f"File Name {n}"].strip(),
                        section=section,
                        description=clean(f.get(f"File Description {n}", "")),
                        fields=f,
                    )
                )
                n += 1
    info: dict[str, str] = {}
    marker = wikitext.find("*****WORK INFO*****")
    if marker != -1:
        end = wikitext.find("| *****", marker + 10)
        section = wikitext[marker : end if end != -1 else None]
        info = {k: clean(v) for k, v in parse_fields(section).items()}
    return WorkInfo(info=info, files=files)

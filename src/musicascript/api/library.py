"""Read-only views of the knowledge profiles, their sources and their analysis evidence for the
Studio's Composer Library and Music History Explorer (#30). No musical logic: this module only
selects and reshapes what `musicascript.knowledge` loads.

Path rules (docs/SECURITY.md): responses never contain the location of a pack, profile file,
derived-data file or evidence report. Packs are named `<kind>:<name>` (e.g.
`builtin:musicascript`), files by their path *inside* the pack (`profiles/composer.bach.yaml`,
`derived/bach-chorales-music21.json`), evidence reports by a stable id (`18-20c-profiles`).
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from musicascript.assets.scanner import safe_lstat
from musicascript.knowledge import Catalog, LoadedProfile, load_catalog
from musicascript.knowledge.models import Profile

# Same pattern as knowledge.models.ProfileId; checked before any lookup.
PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*$")
PROFILE_ID_MAX = 96
PROFILE_KINDS = ("composer", "period", "work-group", "culture")
# A citation locator that points at committed derived data: `derived/<file>.json: <dotted key>`.
DERIVED_LOCATOR_RE = re.compile(
    r"^derived/(?P<file>[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.json):\s*(?P<key>[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*)$"
)
MAX_DERIVED_BYTES = 4 * 1024**2
EVIDENCE_ID_RE = re.compile(r"^[0-9]{1,5}-[a-z0-9][a-z0-9-]{0,80}$")
MAX_EVIDENCE_BYTES = 256 * 1024
MAX_EVIDENCE_FILES = 500
# What an evidence report refers to is read from its title (the first line, the `# ` heading),
# never from the file name: the leading number of `<n>-<slug>.md` is sometimes an issue and
# sometimes a Definition of Done row (#236).
#   `DoD <n>` / `DoD #<n>`  -> dod_row = n   ("# Evidence: DoD 24 security review")
#   `#<n>` anywhere else     -> issue = n     ("# Evidence: ... (Issue #19)")
# The DoD reference is taken out before the issue search, so `DoD #10` is never issue 10.
# A title with neither gives null for both.
EVIDENCE_DOD_REF_RE = re.compile(r"\bDoD\s*#?\s*([0-9]{1,4})\b", re.IGNORECASE)
EVIDENCE_ISSUE_REF_RE = re.compile(r"(?<![\w#&])#([0-9]{1,6})\b")


def default_evidence_dir() -> Path | None:
    """`docs/evidence/` of a source checkout (the reports are not part of the installed
    package); None when the package does not run from a checkout."""
    root = Path(__file__).resolve().parents[3]
    d = root / "docs" / "evidence"
    if (root / "pyproject.toml").is_file() and d.is_dir():
        return d
    return None


@dataclass(frozen=True)
class EvidenceReport:
    id: str
    title: str
    issue: int | None
    dod_row: int | None
    bytes: int
    text: str


class Library:
    """Lazily loaded, cached catalog (profiles do not change while a server runs)."""

    def __init__(self, evidence_dir: Path | None, redact: Any) -> None:
        self._evidence_dir = evidence_dir
        self._redact = redact
        self._lock = threading.Lock()
        self._catalog: Catalog | None = None
        self._reports: list[EvidenceReport] | None = None

    # ------------------------------------------------------------------ loading
    def catalog(self) -> Catalog:
        with self._lock:
            if self._catalog is None:
                self._catalog = load_catalog()
            return self._catalog

    def reports(self) -> list[EvidenceReport]:
        with self._lock:
            if self._reports is None:
                self._reports = _load_reports(self._evidence_dir)
            return self._reports

    # ------------------------------------------------------------------ helpers
    def _pack_label(self, lp: LoadedProfile) -> str:
        return f"{lp.origin.kind}:{lp.origin.name}"

    def _text(self, v: str) -> str:
        """Pack locations become `<kind:name>`; any other absolute path `<path>`."""
        cat = self.catalog()
        for pack in sorted(cat.packs, key=lambda p: -len(str(p.path))):
            v = v.replace(str(pack.path), f"<{pack.kind}:{pack.name}>")
        return str(self._redact(v))

    def _content_prefixes(self) -> list[tuple[str, str]]:
        """Local directories that committed content might quote: the packs, the source
        checkout (repository root) and the home directory, longest first."""
        pairs: dict[str, str] = {}
        for pack in self.catalog().packs:
            for p in (pack.path, pack.path.resolve()):
                pairs[str(p)] = f"<{pack.kind}:{pack.name}>"
        pairs[str(Path(__file__).resolve().parents[3])] = "<repo>"  # source checkout root
        home = Path.home()
        pairs[str(home)] = "~"
        pairs[str(home.resolve())] = "~"
        return sorted(pairs.items(), key=lambda kv: -len(kv[0]))

    def _content(self, v: Any) -> Any:
        """Redaction for committed content (evidence reports, derived data) where URLs and
        "a/b" strings are text, not paths: the server's known prefixes (`generic=False`),
        then the packs, the repository root and the home directory."""
        prefixes = self._content_prefixes()

        def walk(x: Any) -> Any:
            if isinstance(x, str):
                for prefix, repl in prefixes:
                    x = x.replace(prefix, repl)
                return x
            if isinstance(x, dict):
                return {(walk(k) if isinstance(k, str) else k): walk(e) for k, e in x.items()}
            if isinstance(x, list | tuple):
                return [walk(e) for e in x]
            return x

        return walk(self._redact(v, generic=False))

    def _file_label(self, lp: LoadedProfile) -> str:
        try:
            rel = lp.file.relative_to(lp.origin.path).as_posix()
        except ValueError:
            rel = lp.file.name
        return f"{self._pack_label(lp)}/{rel}"

    def _issues(self, lp: LoadedProfile | None = None) -> list[dict[str, str]]:
        cat = self.catalog()
        out = []
        for i in cat.issues:
            if lp is not None and i.file != str(lp.file):
                continue
            out.append(
                {
                    "level": i.level,
                    "file": self._file_label(lp) if lp is not None else self._text(i.file),
                    "where": self._text(i.where),
                    "message": self._text(i.message),
                }
            )
        return out

    def _mentions(self, pid: str) -> list[str]:
        pat = re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(pid)}(?![A-Za-z0-9_-]|\.[a-z0-9])")
        return [r.id for r in self.reports() if pat.search(r.text)]

    # ------------------------------------------------------------------ views
    def summary(self, lp: LoadedProfile) -> dict[str, Any]:
        p = lp.profile
        claims = p.claims()
        cited = sorted({c.id for _, cl in claims for c in cl.sources})
        return {
            "id": p.id,
            "kind": p.kind,
            "name": p.name,
            "summary": p.summary,
            "parent": p.parent,
            "origin": {"kind": lp.origin.kind, "name": lp.origin.name},
            "scope": p.scope.model_dump(mode="json"),
            "claims": len(claims),
            "dimensions": [d for d, cs in p.dimensions.items() if cs],
            "sources": len(cited),
            "measured": any(_derived_locators(p)),
        }

    def list_profiles(self, q: str, kind: str | None) -> dict[str, Any]:
        cat = self.catalog()
        needle = q.casefold().strip()
        rows = []
        for lp in sorted(cat.profiles.values(), key=lambda x: x.profile.id):
            p = lp.profile
            if kind is not None and p.kind != kind:
                continue
            hay = " ".join([p.id, p.name, p.summary or "", *p.scope.styles, *p.scope.cultures])
            if needle and needle not in hay.casefold():
                continue
            rows.append(self.summary(lp))
        errors = sum(1 for i in cat.issues if i.level == "error")
        return {
            "total": len(rows),
            "profiles": rows,
            "catalog": {
                "profiles": len(cat.profiles),
                "sources": len(cat.sources),
                "packs": [f"{p.kind}:{p.name}" for p in cat.packs],
                "errors": errors,
                "warnings": len(cat.issues) - errors,
            },
        }

    def get_profile(self, pid: str) -> dict[str, Any] | None:
        cat = self.catalog()
        lp = cat.profiles.get(pid)
        if lp is None:
            return None
        p = lp.profile
        cited: dict[str, list[str]] = {}
        for _, claim in p.claims():
            for c in claim.sources:
                cited.setdefault(c.id, []).append(claim.id)
        sources = []
        for sid in sorted(cited):
            src = cat.sources.get(sid)
            if src is None:  # reported as an issue by the loader; never invented here
                continue
            item = src.model_dump(mode="json", exclude_none=True)
            pack = cat.source_packs.get(sid)
            item["pack"] = f"{pack.kind}:{pack.name}" if pack else None
            item["cited_by"] = sorted(set(cited[sid]))
            sources.append(item)
        return {
            **self.summary(lp),
            "file": self._file_label(lp),
            "profile": p.model_dump(mode="json", exclude_defaults=True),
            "children": sorted(
                x.profile.id for x in cat.profiles.values() if x.profile.parent == pid
            ),
            "sources": sources,
            "evidence": self._derived(lp),
            "reports": self._mentions(pid),
            "issues": self._issues(lp),
        }

    def _derived(self, lp: LoadedProfile) -> list[dict[str, Any]]:
        """Measured data the profile's claims cite (`derived/<file>.json: <key>` locators),
        read from the profile's own pack. Unresolvable locators are reported, not hidden."""
        groups: dict[tuple[str, str, str], list[str]] = {}
        for claim_id, source_id, m in _derived_locators(lp.profile):
            groups.setdefault((source_id, m["file"], m["key"]), []).append(claim_id)
        out = []
        files: dict[str, dict[str, Any] | str] = {}
        for (source_id, name, key), claims in sorted(groups.items()):
            if name not in files:
                files[name] = _read_derived(lp.origin.path, name)
            doc = files[name]
            item: dict[str, Any] = {
                "source": source_id,
                "file": f"derived/{name}",
                "key": key,
                "claims": sorted(set(claims)),
            }
            if isinstance(doc, str):
                item["error"] = doc
            else:
                value = _lookup(doc, key)
                if value is _MISSING:
                    item["error"] = f"key {key!r} not found in derived/{name}"
                else:
                    item["data"] = value
                item["format"] = doc.get("format")
                item["generator"] = doc.get("generator")
                item["input"] = doc.get("input")
                stats = doc.get("stats")
                item["method"] = stats.get("method") if isinstance(stats, dict) else None
            out.append(self._content(item))
        return out

    def report_list(self) -> dict[str, Any]:
        cat = self.catalog()
        reports = self.reports()
        ids = sorted(cat.profiles)
        return {
            "available": self._evidence_dir is not None,
            "total": len(reports),
            "reports": [
                {
                    "id": r.id,
                    "title": r.title,
                    "issue": r.issue,
                    "dod_row": r.dod_row,
                    "bytes": r.bytes,
                    "profiles": [pid for pid in ids if r.id in self._mentions(pid)],
                }
                for r in reports
            ],
        }

    def report(self, rid: str) -> dict[str, Any] | None:
        for r in self.reports():
            if r.id == rid:
                return {
                    "id": r.id,
                    "title": r.title,
                    "issue": r.issue,
                    "dod_row": r.dod_row,
                    "bytes": r.bytes,
                    "text": self._content(r.text),
                }
        return None


_MISSING = object()


def _derived_locators(p: Profile) -> list[tuple[str, str, re.Match[str]]]:
    out = []
    for _, claim in p.claims():
        for c in claim.sources:
            if c.locator and (m := DERIVED_LOCATOR_RE.match(c.locator)):
                out.append((claim.id, c.id, m))
    return out


def _read_derived(pack: Path, name: str) -> dict[str, Any] | str:
    # Every component below the pack root is lstat-checked, `derived/` itself included: a
    # symlinked `derived` directory (or file) must not lead outside the pack.
    root = pack.resolve()
    target = root / "derived" / name
    st = safe_lstat(root, target)
    if st is None or not target.is_file() or not target.resolve().is_relative_to(root):
        return f"derived/{name} is not in the profile's pack"
    if st.st_size > MAX_DERIVED_BYTES:
        return f"derived/{name} exceeds {MAX_DERIVED_BYTES} bytes"
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"derived/{name} is not readable JSON ({type(e).__name__})"
    if not isinstance(doc, dict):
        return f"derived/{name} is not a JSON object"
    return doc


def _lookup(doc: Any, key: str) -> Any:
    cur = doc
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _load_reports(d: Path | None) -> list[EvidenceReport]:
    if d is None or not d.is_dir() or d.is_symlink():
        return []
    out = []
    base = d.resolve()
    for f in sorted(d.iterdir())[:MAX_EVIDENCE_FILES]:
        rid = f.stem
        if f.suffix != ".md" or not EVIDENCE_ID_RE.match(rid):
            continue
        st = safe_lstat(base, base / f.name)
        if st is None or not (base / f.name).is_file() or st.st_size > MAX_EVIDENCE_BYTES:
            continue
        try:
            text = (base / f.name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        first = text.lstrip().splitlines()[0] if text.strip() else rid
        title = first.lstrip("#").strip()[:300] or rid
        issue, dod_row = evidence_refs(title)
        out.append(EvidenceReport(rid, title, issue, dod_row, st.st_size, text))
    # Display order only (the leading number of the id), not an attribution.
    out.sort(key=lambda r: (int(r.id.split("-", 1)[0]), r.id))
    return out


def evidence_refs(title: str) -> tuple[int | None, int | None]:
    """(issue, dod_row) named by an evidence report's title; see EVIDENCE_DOD_REF_RE."""
    dod = EVIDENCE_DOD_REF_RE.search(title)
    rest = EVIDENCE_DOD_REF_RE.sub(" ", title)
    issue = EVIDENCE_ISSUE_REF_RE.search(rest)
    return (int(issue.group(1)) if issue else None, int(dod.group(1)) if dod else None)

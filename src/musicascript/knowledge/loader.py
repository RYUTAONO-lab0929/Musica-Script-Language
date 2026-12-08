"""Load and validate knowledge packs: source registries and profiles.

A *pack* is a directory::

    <pack>/sources.yaml          # optional source registry
    <pack>/profiles/*.yaml       # profiles (also *.yml)

Packs come from three places: the built-in pack shipped in this package (`data/`), installed
third-party packages that declare an entry point in the group `musicascript.profiles`, and
explicit paths. Profile files are data only: they are parsed with a restricted `yaml.SafeLoader`
(no tags, no aliases, no duplicate keys, size limit) and validated with Pydantic models. No
code from a profile file is ever executed. Loading a third-party pack imports the plugin
package named by its entry point (only to locate its data directory), exactly like any other
installed dependency.

Validation never stops at the first problem: every problem becomes an `Issue`.
"""

from __future__ import annotations

import importlib.metadata
import importlib.resources
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ValidationError

from musicascript.knowledge.bindings import known_algorithms, rule_index
from musicascript.knowledge.models import Profile, Source, SourceRegistry

ENTRY_POINT_GROUP = "musicascript.profiles"
MAX_FILE_BYTES = 1_000_000
SOURCES_FILE = "sources.yaml"
PROFILES_DIR = "profiles"
_PROFILE_SUFFIXES = (".yaml", ".yml")

Level = Literal["error", "warning"]


class KnowledgeError(ValueError):
    """A knowledge file could not be read or validated."""


@dataclass(frozen=True)
class Issue:
    level: Level
    file: str
    where: str
    message: str

    def format(self) -> str:
        loc = f" ({self.where})" if self.where else ""
        return f"{self.file}{loc}: {self.level}: {self.message}"

    def to_dict(self) -> dict[str, str]:
        return {"level": self.level, "file": self.file, "where": self.where, "msg": self.message}


# ------------------------------------------------------------------------ YAML I/O
class _DataOnlyLoader(yaml.SafeLoader):
    """SafeLoader that also rejects aliases (expansion bombs) and duplicate mapping keys."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):  # type: ignore[no-untyped-call]
            ev = self.peek_event()  # type: ignore[no-untyped-call]
            raise yaml.constructor.ConstructorError(
                None, None, "YAML aliases are not allowed in knowledge files", ev.start_mark
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)  # type: ignore[no-untyped-call]
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def read_yaml(path: Path) -> Any:
    """Parse one YAML document as plain data. Raises `KnowledgeError`."""
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise KnowledgeError(f"file is {size} bytes; limit is {MAX_FILE_BYTES}")
        text = path.read_text(encoding="utf-8")
        return yaml.load(text, Loader=_DataOnlyLoader)  # SafeLoader subclass: data only
    except OSError as e:
        raise KnowledgeError(f"cannot read: {e}") from e
    except UnicodeDecodeError as e:
        raise KnowledgeError(f"not UTF-8: {e}") from e
    except yaml.YAMLError as e:
        raise KnowledgeError(f"invalid YAML: {e}") from e


def _validation_issues(file: str, err: ValidationError) -> list[Issue]:
    return [
        Issue("error", file, ".".join(str(p) for p in e["loc"]), e["msg"]) for e in err.errors()
    ]


def _parse[M: BaseModel](model: type[M], path: Path, issues: list[Issue]) -> M | None:
    try:
        data = read_yaml(path)
    except KnowledgeError as e:
        issues.append(Issue("error", str(path), "", str(e)))
        return None
    if not isinstance(data, dict):
        issues.append(Issue("error", str(path), "", "top level must be a mapping"))
        return None
    try:
        return model.model_validate(data)
    except ValidationError as e:
        issues.extend(_validation_issues(str(path), e))
        return None


def load_sources_file(path: Path, issues: list[Issue]) -> SourceRegistry | None:
    return _parse(SourceRegistry, path, issues)


def load_profile_file(path: Path, issues: list[Issue]) -> Profile | None:
    return _parse(Profile, path, issues)


# -------------------------------------------------------------- semantic checks
def check_profile(profile: Profile, sources: Mapping[str, Source], file: str) -> list[Issue]:
    """Cross-reference checks: sources, theory rules and their scope, algorithms."""
    issues: list[Issue] = []
    rules = rule_index()
    algos = known_algorithms()
    tunings = set(profile.scope.tunings)
    styles = set(profile.scope.styles)

    def err(where: str, msg: str) -> None:
        issues.append(Issue("error", file, where, msg))

    for dim, claim in profile.claims():
        base = f"dimensions.{dim}.{claim.id}"
        for c in claim.sources:
            if c.id not in sources:
                err(f"{base}.sources", f"unknown source id {c.id!r} (not in any source registry)")
        for b in claim.rules:
            where = f"{base}.rules.{b.rule}"
            ref = rules.get(b.rule)
            if ref is None:
                err(where, f"unknown theory rule id {b.rule!r}")
                continue
            if b.kind != "intentional-exception" and b.kind != ref.rule.kind:
                err(
                    where,
                    f"bound as {b.kind!r} but the theory engine defines it as "
                    f"{ref.rule.kind!r}; use the engine kind or 'intentional-exception'",
                )
            rs = ref.ruleset
            if rs.tunings is not None:
                if not tunings:
                    err(
                        where,
                        f"rule is scoped to tunings {sorted(rs.tunings)}; "
                        "declare scope.tunings within that set",
                    )
                elif not tunings <= rs.tunings:
                    bad = sorted(tunings - rs.tunings)
                    what = "12-EDO-only rule" if rs.uses_12edo else "tuning-scoped rule"
                    err(
                        where,
                        f"applies {what} {b.rule!r} (tunings {sorted(rs.tunings)}) "
                        f"while the profile declares tunings {bad}",
                    )
            if rs.styles is not None:
                if not styles:
                    err(
                        where,
                        f"rule is scoped to styles {sorted(rs.styles)}; "
                        "declare scope.styles within that set",
                    )
                elif not styles <= rs.styles:
                    err(
                        where,
                        f"rule {b.rule!r} is scoped to styles {sorted(rs.styles)}, "
                        f"profile declares {sorted(styles - rs.styles)}",
                    )
        for a in claim.algorithms:
            where = f"{base}.algorithms.{a.id}"
            if a.status == "implemented" and a.id not in algos:
                err(where, f"algorithm {a.id!r} is marked implemented but is not registered")
            elif a.status == "planned":
                issues.append(Issue("warning", file, where, f"algorithm {a.id!r} is planned only"))
    return issues


# ------------------------------------------------------------------------ catalog
@dataclass(frozen=True)
class Origin:
    kind: Literal["builtin", "plugin", "path"]
    name: str
    path: Path


@dataclass(frozen=True)
class LoadedProfile:
    profile: Profile
    origin: Origin
    file: Path


@dataclass
class Catalog:
    profiles: dict[str, LoadedProfile] = field(default_factory=dict)
    sources: dict[str, Source] = field(default_factory=dict)
    source_files: dict[str, Path] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    packs: list[Origin] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def ok(self) -> bool:
        return not self.errors


def builtin_pack_dir() -> Path:
    return Path(str(importlib.resources.files("musicascript.knowledge") / "data"))


def plugin_packs() -> tuple[list[Origin], list[Issue]]:
    """Packs declared by installed distributions under the `musicascript.profiles` group.

    The entry point value names a package (`my_pkg.knowledge`); its directory is the pack.
    """
    origins: list[Origin] = []
    issues: list[Issue] = []
    for ep in sorted(importlib.metadata.entry_points(group=ENTRY_POINT_GROUP), key=_ep_key):
        label = f"<entry point {ep.name}={ep.value}>"
        if ep.attr:
            issues.append(Issue("error", label, "", "value must be a package name, no ':attr'"))
            continue
        try:
            root = Path(str(importlib.resources.files(ep.module)))
        except (ImportError, TypeError, ValueError) as e:
            issues.append(Issue("error", label, "", f"cannot locate package: {e}"))
            continue
        if not root.is_dir():
            issues.append(Issue("error", label, "", "package is not a directory on disk"))
            continue
        origins.append(Origin("plugin", ep.name, root))
    return origins, issues


def _ep_key(ep: importlib.metadata.EntryPoint) -> tuple[str, str]:
    return (ep.name, ep.value)


def pack_profile_files(root: Path) -> list[Path]:
    d = root / PROFILES_DIR
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and p.suffix in _PROFILE_SUFFIXES)


def load_catalog(
    *, builtin: bool = True, plugins: bool = True, paths: Iterable[Path] = ()
) -> Catalog:
    """Load every pack, merge source registries, then validate all profiles against them."""
    cat = Catalog()
    if builtin:
        cat.packs.append(Origin("builtin", "musicascript", builtin_pack_dir()))
    if plugins:
        found, issues = plugin_packs()
        cat.packs += found
        cat.issues += issues
    cat.packs += [Origin("path", str(p), p) for p in paths]

    for pack in cat.packs:
        src = pack.path / SOURCES_FILE
        if src.is_file():
            _add_sources(cat, src)

    pending: list[tuple[Profile, Origin, Path]] = []
    for pack in cat.packs:
        for f in pack_profile_files(pack.path):
            prof = load_profile_file(f, cat.issues)
            if prof is None:
                continue
            if prof.id in cat.profiles:
                other = cat.profiles[prof.id].file
                cat.issues.append(
                    Issue(
                        "error", str(f), "id", f"profile id {prof.id!r} already defined in {other}"
                    )
                )
                continue
            cat.profiles[prof.id] = LoadedProfile(prof, pack, f)
            pending.append((prof, pack, f))

    for prof, _, f in pending:
        cat.issues += check_profile(prof, cat.sources, str(f))
        if prof.parent is not None and prof.parent not in cat.profiles:
            cat.issues.append(
                Issue("error", str(f), "parent", f"unknown parent profile {prof.parent!r}")
            )
    return cat


def _add_sources(cat: Catalog, path: Path) -> None:
    reg = load_sources_file(path, cat.issues)
    if reg is None:
        return
    for s in reg.sources:
        if s.id in cat.sources:
            cat.issues.append(
                Issue(
                    "error",
                    str(path),
                    s.id,
                    f"source id {s.id!r} already defined in {cat.source_files[s.id]}",
                )
            )
            continue
        cat.sources[s.id] = s
        cat.source_files[s.id] = path


def validate_path(path: Path, *, sources: Path | None = None) -> Catalog:
    """Validate a pack directory, a single profile file or a source registry file.

    A single profile is checked against the built-in and plugin registries plus `sources`
    (default: a `sources.yaml` next to the file or in its parent directory).
    """
    if path.is_dir():
        return load_catalog(paths=[path])
    cat = load_catalog()
    if not path.is_file():
        cat.issues.append(Issue("error", str(path), "", "no such file or directory"))
        return cat
    if path.name == SOURCES_FILE:
        _add_sources(cat, path)
        return cat
    if sources is None:
        for cand in (path.parent / SOURCES_FILE, path.parent.parent / SOURCES_FILE):
            if cand.is_file():
                sources = cand
                break
    if sources is not None and sources not in cat.source_files.values():
        _add_sources(cat, sources)
    prof = load_profile_file(path, cat.issues)
    if prof is None:
        return cat
    if prof.id in cat.profiles and cat.profiles[prof.id].file.resolve() != path.resolve():
        cat.issues.append(
            Issue(
                "error",
                str(path),
                "id",
                f"profile id {prof.id!r} already defined in {cat.profiles[prof.id].file}",
            )
        )
    cat.issues += check_profile(prof, cat.sources, str(path))
    if prof.parent is not None and prof.parent not in cat.profiles:
        cat.issues.append(
            Issue("error", str(path), "parent", f"unknown parent profile {prof.parent!r}")
        )
    cat.profiles.setdefault(prof.id, LoadedProfile(prof, Origin("path", str(path), path), path))
    return cat

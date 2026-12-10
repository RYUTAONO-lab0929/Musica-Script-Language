"""Load and validate knowledge packs: source registries and profiles.

A *pack* is a directory::

    <pack>/sources.yaml          # optional source registry
    <pack>/profiles/*.yaml       # profiles (also *.yml)

Packs come from three places: the built-in pack shipped in this package (`data/`), installed
third-party packages that declare an entry point in the group `musicascript.profiles`, and
explicit paths. Profile files are data only: they are parsed with a restricted `yaml.SafeLoader`
(basic scalar/sequence/mapping tags only, no aliases, no duplicate keys, depth
and size limits) and validated with Pydantic models. No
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

from musicascript.knowledge.bindings import ANALYSIS_TOOLS, known_algorithms, rule_index
from musicascript.knowledge.models import Claim, Profile, Source, SourceRegistry
from musicascript.theory import normalize_style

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
MAX_DEPTH = 64
# Only plain data: null, bool, int, float, str, date/timestamp, sequences and mappings.
# Every other tag (!!binary, !!set, !!omap, !!python/..., custom tags) is rejected.
_BASIC_TAGS = ("null", "bool", "int", "float", "str", "timestamp", "seq", "map")


class _DataOnlyLoader(yaml.SafeLoader):
    """SafeLoader restricted to basic data.

    Also rejects aliases (expansion bombs), duplicate or unhashable mapping keys and nesting
    deeper than `MAX_DEPTH` (which would otherwise exhaust the recursion limit).
    """

    yaml_constructors: dict[Any, Any] = {}
    _depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):  # type: ignore[no-untyped-call]
            ev = self.peek_event()  # type: ignore[no-untyped-call]
            raise yaml.constructor.ConstructorError(
                None, None, "YAML aliases are not allowed in knowledge files", ev.start_mark
            )
        self._depth += 1
        try:
            if self._depth > MAX_DEPTH:
                ev = self.peek_event()  # type: ignore[no-untyped-call]
                raise yaml.composer.ComposerError(
                    None, None, f"nesting deeper than {MAX_DEPTH} levels", ev.start_mark
                )
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)  # type: ignore[no-untyped-call]
            try:
                hash(key)
            except TypeError:
                raise yaml.constructor.ConstructorError(
                    None, None, f"unhashable mapping key {key!r}", key_node.start_mark
                ) from None
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


for _tag in _BASIC_TAGS:
    _DataOnlyLoader.add_constructor(
        f"tag:yaml.org,2002:{_tag}", yaml.SafeLoader.yaml_constructors[f"tag:yaml.org,2002:{_tag}"]
    )
_DataOnlyLoader.add_constructor(None, yaml.SafeLoader.yaml_constructors[None])  # type: ignore[arg-type]


def read_yaml(path: Path) -> Any:
    """Parse one YAML document as plain data. Raises `KnowledgeError`."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise KnowledgeError(f"file is larger than the limit of {MAX_FILE_BYTES} bytes")
        text = raw.decode("utf-8")
        return yaml.load(text, Loader=_DataOnlyLoader)  # SafeLoader subclass: data only
    except OSError as e:
        raise KnowledgeError(f"cannot read: {e}") from e
    except UnicodeDecodeError as e:
        raise KnowledgeError(f"not UTF-8: {e}") from e
    except yaml.YAMLError as e:
        raise KnowledgeError(f"invalid YAML: {e}") from e
    except (RecursionError, TypeError, ValueError) as e:
        raise KnowledgeError(f"invalid YAML: {type(e).__name__}: {e}") from e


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
# Highest confidence a claim may carry when none of its sources was read beyond the record.
RECORD_ONLY_MAX_CONFIDENCE = "medium"
# Start of the warning for a `status: established` claim with no consulted source (#255).
RECORD_ONLY_ESTABLISHED_WARNING = "status 'established' rests on record-only sources"


def record_only(claim: Claim, sources: Mapping[str, Source]) -> bool:
    """True if every cited source is known and none was read where the claim cites it (#251).

    `consulted: unknown` counts as record-only. `partial` counts as consulted only when the
    citation's locator points inside the source's `read_parts`; otherwise it counts as
    record-only (#255, see `Source.consulted_for`). A claim citing an unknown source id is
    not judged here (that is reported separately).
    """
    cited = [(sources.get(c.id), c.locator) for c in claim.sources]
    if any(s is None for s, _ in cited):
        return False
    return not any(s.consulted_for(loc) for s, loc in cited if s is not None)


def check_profile(profile: Profile, sources: Mapping[str, Source], file: str) -> list[Issue]:
    """Cross-reference checks: sources, theory rules and their scope, algorithms."""
    issues: list[Issue] = []
    rules = rule_index()
    algos = known_algorithms()
    tunings = set(profile.scope.tunings)
    # normalised like theory style tags (`twelve-tone` == `twelve_tone`)
    styles = {normalize_style(t) for t in profile.scope.styles}

    def err(where: str, msg: str) -> None:
        issues.append(Issue("error", file, where, msg))

    for dim, claim in profile.claims():
        base = f"dimensions.{dim}.{claim.id}"
        for c in claim.sources:
            if c.id not in sources:
                err(f"{base}.sources", f"unknown source id {c.id!r} (not in any source registry)")
        rec_only = record_only(claim, sources)
        if claim.confidence == "high" and rec_only:
            err(
                f"{base}.confidence",
                "confidence 'high' needs at least one source whose text was consulted "
                "(consulted: full, or partial with the locator inside read_parts); every cited "
                f"source is record-only or unknown, so use at most {RECORD_ONLY_MAX_CONFIDENCE!r}",
            )
        if claim.status == "established" and rec_only:
            issues.append(
                Issue(
                    "warning",
                    file,
                    f"{base}.status",
                    f"{RECORD_ONLY_ESTABLISHED_WARNING}: every cited source is record-only or "
                    "unknown (no text consulted where the claim cites it)",
                )
            )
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
            for msg in _scope_problems(
                "rule", b.rule, rs.tunings, rs.styles, rs.uses_12edo, tunings, styles
            ):
                err(where, msg)
        for a in claim.algorithms:
            where = f"{base}.algorithms.{a.id}"
            if a.status == "implemented" and a.id not in algos:
                err(where, f"algorithm {a.id!r} is marked implemented but is not registered")
            elif a.status == "planned":
                issues.append(Issue("warning", file, where, f"algorithm {a.id!r} is planned only"))
            tool = ANALYSIS_TOOLS.get(a.id)
            if tool is not None:
                uses_12edo = tool.tunings == frozenset({"edo12"})
                for msg in _scope_problems(
                    "tool", a.id, tool.tunings, tool.styles, uses_12edo, tunings, styles
                ):
                    err(where, msg)
    return issues


def _scope_problems(
    what: str,
    ident: str,
    scope_tunings: frozenset[str] | None,
    scope_styles: frozenset[str] | None,
    uses_12edo: bool,
    tunings: set[str],
    styles: set[str],
) -> list[str]:
    """Messages for a rule/tool whose declared scope does not cover the profile's scope."""
    out: list[str] = []
    if scope_tunings is not None:
        if not tunings:
            out.append(
                f"{what} is scoped to tunings {sorted(scope_tunings)}; "
                "declare scope.tunings within that set"
            )
        elif not tunings <= scope_tunings:
            bad = sorted(tunings - scope_tunings)
            label = f"12-EDO-only {what}" if uses_12edo else f"tuning-scoped {what}"
            out.append(
                f"applies {label} {ident!r} (tunings {sorted(scope_tunings)}) "
                f"while the profile declares tunings {bad}"
            )
    if scope_styles is not None:
        if not styles:
            out.append(
                f"{what} is scoped to styles {sorted(scope_styles)}; "
                "declare scope.styles within that set"
            )
        elif not styles <= scope_styles:
            out.append(
                f"{what} {ident!r} is scoped to styles {sorted(scope_styles)}, "
                f"profile declares {sorted(styles - scope_styles)}"
            )
    return out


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
    source_packs: dict[str, Origin] = field(default_factory=dict)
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
        except Exception as e:  # a broken plugin must not take down the whole catalog
            issues.append(
                Issue("error", label, "", f"cannot locate package: {type(e).__name__}: {e}")
            )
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
            _add_sources(cat, src, pack)

    pending: list[LoadedProfile] = []
    for pack in cat.packs:
        for f in pack_profile_files(pack.path):
            lp = _add_profile(cat, f, pack, cat.issues)
            if lp is not None:
                pending.append(lp)

    for lp in pending:
        _check_loaded(cat, lp)
    return cat


def _add_profile(cat: Catalog, f: Path, pack: Origin, issues: list[Issue]) -> LoadedProfile | None:
    prof = load_profile_file(f, issues)
    if prof is None:
        return None
    if prof.id in cat.profiles:
        other = cat.profiles[prof.id].file
        issues.append(
            Issue("error", str(f), "id", f"profile id {prof.id!r} already defined in {other}")
        )
        return None
    lp = LoadedProfile(prof, pack, f)
    cat.profiles[prof.id] = lp
    return lp


def _check_loaded(cat: Catalog, lp: LoadedProfile) -> None:
    f = str(lp.file)
    cat.issues += check_profile(lp.profile, cat.sources, f)
    cat.issues += _provenance_issues(cat, lp)
    cat.issues += _parent_issues(cat, lp)


def _same_dir(a: Path, b: Path) -> bool:
    return a.resolve() == b.resolve()


def _provenance_issues(cat: Catalog, lp: LoadedProfile) -> list[Issue]:
    """Built-in profiles cite only built-in sources; synthetic-test sources stay in their pack."""
    out: list[Issue] = []
    f = str(lp.file)
    for dim, claim in lp.profile.claims():
        for c in claim.sources:
            src, pack = cat.sources.get(c.id), cat.source_packs.get(c.id)
            if src is None or pack is None:
                continue  # unknown ids are reported by check_profile
            where = f"dimensions.{dim}.{claim.id}.sources"
            if lp.origin.kind == "builtin" and pack.kind != "builtin":
                out.append(
                    Issue(
                        "error",
                        f,
                        where,
                        f"built-in profiles may cite only built-in "
                        f"sources; {c.id!r} comes from {pack.kind}:{pack.name}",
                    )
                )
            if src.type != "synthetic-test":
                continue
            if not _same_dir(pack.path, lp.origin.path):
                out.append(
                    Issue(
                        "error",
                        f,
                        where,
                        f"cites synthetic-test source {c.id!r} "
                        f"from another pack ({pack.kind}:{pack.name})",
                    )
                )
            elif lp.origin.kind != "path":
                out.append(
                    Issue(
                        "warning",
                        f,
                        where,
                        f"cites synthetic-test source {c.id!r}; "
                        "synthetic sources are for tests only",
                    )
                )
    return out


def _parent_issues(cat: Catalog, lp: LoadedProfile) -> list[Issue]:
    prof, f = lp.profile, str(lp.file)
    if prof.parent is None:
        return []
    if prof.parent not in cat.profiles:
        return [Issue("error", f, "parent", f"unknown parent profile {prof.parent!r}")]
    chain = [prof.id]
    cur: str | None = prof.parent
    while cur is not None and cur in cat.profiles:
        if cur == prof.id:
            cycle = " -> ".join([*chain, cur])
            return [Issue("error", f, "parent", f"parent cycle: {cycle}")]
        if cur in chain:
            return []  # a cycle further up; reported on the profiles that form it
        chain.append(cur)
        cur = cat.profiles[cur].profile.parent
    return []


def _add_sources(cat: Catalog, path: Path, pack: Origin) -> None:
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
        if pack.kind == "builtin" and s.type == "synthetic-test":
            cat.issues.append(
                Issue("error", str(path), s.id, "synthetic-test sources are not allowed here")
            )
            continue
        cat.sources[s.id] = s
        cat.source_files[s.id] = path
        cat.source_packs[s.id] = pack


def _pack_root(profile_file: Path) -> Path:
    parent = profile_file.parent
    return parent.parent if parent.name == PROFILES_DIR else parent


def validate_path(path: Path, *, sources: Path | None = None) -> Catalog:
    """Validate a pack directory, a single profile file or a source registry file.

    A single profile is checked against the built-in and plugin registries plus `sources`
    (default: `sources.yaml` of its pack, i.e. next to the file or in its parent directory).
    The other profiles of the same pack are loaded for reference (parents, cycles) only;
    their own problems are not reported.
    """
    if path.is_dir():
        return load_catalog(paths=[path])
    cat = load_catalog()
    if not path.is_file():
        cat.issues.append(Issue("error", str(path), "", "no such file or directory"))
        return cat
    loaded = {p.resolve() for p in cat.source_files.values()}
    if path.name == SOURCES_FILE:
        if path.resolve() not in loaded:
            _add_sources(cat, path, Origin("path", str(path.parent), path.parent))
        return cat
    root = _pack_root(path)
    if sources is None:
        for cand in (path.parent / SOURCES_FILE, root / SOURCES_FILE):
            if cand.is_file():
                sources = cand
                break
    pack = Origin("path", str(root), root)
    if sources is not None and sources.resolve() not in loaded:
        _add_sources(cat, sources, pack)
    siblings = {p.resolve(): p for p in [*pack_profile_files(root), *_yaml_files(path.parent)]}
    siblings.pop(path.resolve(), None)
    for sib in siblings.values():
        _add_profile(cat, sib, pack, [])  # reference only; not the file being validated
    existing = cat.profiles.get(_peek_id(path) or "")
    if existing is not None and existing.file.resolve() == path.resolve():
        cat.profiles.pop(existing.profile.id)  # this very file was loaded as built-in/plugin
        cat.issues = [i for i in cat.issues if i.file != str(existing.file)]
    lp = _add_profile(cat, path, pack, cat.issues)
    if lp is not None:
        _check_loaded(cat, lp)
    return cat


def _yaml_files(d: Path) -> list[Path]:
    return sorted(
        p
        for p in d.iterdir()
        if p.is_file() and p.suffix in _PROFILE_SUFFIXES and p.name != SOURCES_FILE
    )


def _peek_id(path: Path) -> str | None:
    try:
        data = read_yaml(path)
    except KnowledgeError:
        return None
    pid = data.get("id") if isinstance(data, dict) else None
    return pid if isinstance(pid, str) else None

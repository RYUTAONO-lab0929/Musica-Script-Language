"""Composer / period / work-group / culture knowledge profiles (format, loader, provenance).

Depends only on `musicascript.theory`, `musicascript.ir` and `musicascript.tuning` (never on
`lang` or `runtime`). See docs/KNOWLEDGE_PROFILES.md.
"""

from musicascript.knowledge.bindings import known_algorithms, register_algorithm, rule_index
from musicascript.knowledge.loader import (
    ENTRY_POINT_GROUP,
    Catalog,
    Issue,
    KnowledgeError,
    LoadedProfile,
    Origin,
    check_profile,
    load_catalog,
    read_yaml,
    validate_path,
)
from musicascript.knowledge.models import (
    DIMENSIONS,
    PROFILE_FORMAT_VERSION,
    Claim,
    Profile,
    Source,
    SourceRegistry,
)

__all__ = [
    "DIMENSIONS",
    "ENTRY_POINT_GROUP",
    "PROFILE_FORMAT_VERSION",
    "Catalog",
    "Claim",
    "Issue",
    "KnowledgeError",
    "LoadedProfile",
    "Origin",
    "Profile",
    "Source",
    "SourceRegistry",
    "check_profile",
    "known_algorithms",
    "load_catalog",
    "read_yaml",
    "register_algorithm",
    "rule_index",
    "validate_path",
]

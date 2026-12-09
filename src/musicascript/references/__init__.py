"""Reference dossiers: an accumulating, provenance-carrying reference library (ADR-0008).

See docs/REFERENCES.md. Models live in `models`, the on-disk library in `store`, the
`musica ref ...` commands in `cli`.
"""

from musicascript.references.models import (
    DOSSIER_FORMAT_VERSION,
    DatasetSource,
    Dossier,
    Licence,
    LicenceSummary,
    ReferenceItem,
    RequestDescriptor,
    UrlSource,
    UserSource,
    composition_licence,
    dataset_id_matches,
    licence_summary,
    looks_like_local_path,
    safe_slug,
)
from musicascript.references.store import (
    AddReport,
    DossierError,
    ReferenceStore,
    default_root,
    load_dossier_file,
    parse_item_input,
)

__all__ = [
    "DOSSIER_FORMAT_VERSION",
    "AddReport",
    "DatasetSource",
    "Dossier",
    "Licence",
    "LicenceSummary",
    "DossierError",
    "ReferenceItem",
    "ReferenceStore",
    "RequestDescriptor",
    "UrlSource",
    "UserSource",
    "composition_licence",
    "dataset_id_matches",
    "default_root",
    "licence_summary",
    "load_dossier_file",
    "looks_like_local_path",
    "parse_item_input",
    "safe_slug",
]

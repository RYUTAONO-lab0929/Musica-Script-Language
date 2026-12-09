"""Read-only views of the local reference store for the Studio (#196).

Dossiers are listed and read by id only (`dos-` + 16 hex digits); no path is ever accepted
or returned. An item's view is its id, kind, title/composer, citation and licence flags:
no excerpt, no derived features and no note data. Every string goes through the same
credential scrub as the agents' rendering (`agent.dossier.scrub_all`) and the API's
`Redactor` (local paths), and a title that looks like a local path is dropped.
"""

from __future__ import annotations

from typing import Any

from musicascript.agent.dossier import citation, scrub_all
from musicascript.references.models import DOSSIER_ID_RE, ReferenceItem, looks_like_local_path
from musicascript.references.store import DossierError, ReferenceStore

MAX_LABEL = 200  # characters of a title or composer in the view


def _label(value: str | None) -> str | None:
    if not value or looks_like_local_path(value):
        return None
    return value if len(value) <= MAX_LABEL else value[: MAX_LABEL - 1] + "…"


def item_view(it: ReferenceItem) -> dict[str, Any]:
    """One item, for display: citation and licence flags only."""
    d: dict[str, Any] = {
        "id": it.id,
        "kind": it.kind,
        "title": _label(it.title),
        "composer": _label(it.composer),
        "citation": citation(it),
        "licence": {
            "id": it.license.id,
            "non_commercial": it.license.non_commercial,
            "share_alike": it.license.share_alike,
            "no_derivatives": it.license.no_derivatives,
            "attribution_required": it.license.attribution_required,
        },
    }
    return scrub_all(d)  # type: ignore[no-any-return]


def list_dossiers(store: ReferenceStore | None = None) -> dict[str, Any]:
    """Summaries of the dossiers in the store (a broken file is listed with its error)."""
    store = store if store is not None else ReferenceStore()
    try:
        summaries = store.list_dossiers()
    except OSError:
        summaries = []
    root = str(store.root)
    out = []
    for s in summaries:
        d = s.to_dict()
        if "error" in d:
            d["error"] = d["error"].replace(root, "<references>")
        out.append(scrub_all(d))
    return {"total": len(out), "dossiers": out}


def get_dossier(dossier_id: str, store: ReferenceStore | None = None) -> dict[str, Any] | None:
    """One dossier by id with its items' citations, or None when it is not in the store."""
    if not DOSSIER_ID_RE.fullmatch(dossier_id):
        return None
    store = store if store is not None else ReferenceStore()
    try:
        d = store.load_dossier(dossier_id)
    except (DossierError, OSError):
        return None
    return {
        "id": d.id,
        "request": scrub_all(d.request.model_dump(mode="json", exclude_none=True)),
        "content_hash": d.content_hash,
        "updated_at": d.updated_at.isoformat(),
        "items_total": len(d.items),
        "items": [item_view(it) for it in d.items],
    }

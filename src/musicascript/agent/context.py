"""Deterministic, structured inputs for the agent roles and checks on their hand-offs.

Nothing here calls an LLM. Knowledge claims keep their sources and confidence; asset search
results are reduced to metadata (ids, names, scores, measured descriptors), never paths.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from musicascript.ir.models import AudioEvent, MusicIR, NoteEvent, SynthEvent
from musicascript.lang.stdlib import DEVICES
from musicascript.theory import get_ruleset, ruleset_names

from .roles import Critique, HistorianBrief, OrchestrationPlan, SoundDesign, TheoryPlan

AssetSearch = Callable[[str], dict[str, Any]]

MAX_VIOLATIONS_IN_PROMPT = 12
_ASSET_KEYS = ("id", "name", "score", "matched", "explanation")


# ------------------------------------------------------------------------------ knowledge
def knowledge_input(profile_ids: list[str]) -> dict[str, Any]:
    """Claims of the requested profiles with their sources (bibliographic data only),
    status and confidence, plus the profiles' stated limitations."""
    if not profile_ids:
        return {"profiles": [], "note": "no knowledge profile requested"}
    from musicascript.knowledge import load_catalog

    cat = load_catalog(plugins=False)
    out: list[dict[str, Any]] = []
    missing: list[str] = []
    for pid in profile_ids:
        lp = cat.profiles.get(pid)
        if lp is None:
            missing.append(pid)
            continue
        p = lp.profile
        claims = []
        for dim, c in p.claims():
            claims.append(
                {
                    "claim_id": f"{p.id}#{c.id}",
                    "dimension": dim,
                    "statement": c.statement,
                    "status": c.status,
                    "confidence": c.confidence,
                    "sources": [_source(cat.sources, s.id, s.locator) for s in c.sources],
                    "rules": [{"rule": r.rule, "kind": r.kind} for r in c.rules],
                }
            )
        out.append(
            {
                "id": p.id,
                "kind": p.kind,
                "name": p.name,
                "scope": p.scope.model_dump(mode="json"),
                "limitations": list(p.limitations),
                "claims": claims,
            }
        )
    res: dict[str, Any] = {"profiles": out}
    if missing:
        res["unknown_profiles"] = missing
    return res


def _source(sources: dict[str, Any], sid: str, locator: str | None) -> dict[str, Any]:
    s = sources.get(sid)
    if s is None:
        return {"id": sid, "unresolved": True}
    d: dict[str, Any] = {
        "id": s.id,
        "type": s.type,
        "title": s.title,
        "year": s.year,
        "consulted": s.consulted,  # full | partial | record-only | unknown (#251)
        # #259: whether the text was read where THIS citation points (`Source.consulted_for`),
        # so `partial` never reaches the model without saying which parts were read
        "consulted_at_locator": s.consulted_for(locator),
    }
    if s.consulted == "partial":
        d["read_parts"] = list(s.read_parts)
    if s.author:
        d["author"] = list(s.author)
    if locator:
        d["locator"] = locator
    return d


def claim_ids(knowledge: dict[str, Any]) -> set[str]:
    return {c["claim_id"] for p in knowledge.get("profiles", []) for c in p["claims"]}


def check_brief(
    brief: HistorianBrief, knowledge: dict[str, Any], dossier_items: set[str] | None = None
) -> dict[str, Any]:
    """Drop claim and dossier item references the historian was not given (no invented
    sources). `dossier_items` is the item ids of the dossier the historian saw (#157); with
    no dossier every cited item id is rejected."""
    known = claim_ids(knowledge)
    rejected = [u.claim_id for u in brief.claims_used if u.claim_id not in known]
    brief.claims_used = [u for u in brief.claims_used if u.claim_id in known]
    items = dossier_items or set()
    bad_items = [u.item_id for u in brief.dossier_items_used if u.item_id not in items]
    brief.dossier_items_used = [u for u in brief.dossier_items_used if u.item_id in items]
    return {"rejected_claim_ids": rejected, "rejected_dossier_item_ids": bad_items}


# --------------------------------------------------------------------------------- theory
def rulesets_input() -> list[dict[str, Any]]:
    out = []
    for name in ruleset_names():
        rs = get_ruleset(name)
        out.append({"name": name, "description": rs.description, "scope": rs.scope_dict()})
    return out


def check_plan(plan: TheoryPlan) -> dict[str, Any]:
    if plan.ruleset in ruleset_names():
        return {}
    bad = plan.ruleset
    plan.ruleset = "generic.ranges"
    return {"unknown_ruleset": bad, "fallback": "generic.ranges"}


def theory_summary(report: dict[str, Any] | None) -> dict[str, Any] | None:
    if report is None:
        return None
    if "error" in report:
        return report
    return {
        "ruleset": report["ruleset"],
        "passed": report["passed"],
        "counts": report["counts"],
        "violations": [
            {k: v[k] for k in ("rule", "kind", "location", "reason") if k in v}
            for v in report["violations"][:MAX_VIOLATIONS_IN_PROMPT]
        ],
        "violations_total": len(report["violations"]),
    }


# --------------------------------------------------------------------------------- assets
def default_asset_search(limit: int = 5) -> AssetSearch | None:
    """Search the local registry if it already exists (never creates one)."""
    from musicascript.assets import registry_path

    if not registry_path().is_file():
        return None

    def run(query: str) -> dict[str, Any]:
        from musicascript.assets import connect, search_samples

        with connect() as con:
            return search_samples(con, query, limit=limit)

    return run


def asset_input(search: AssetSearch | None, query: str) -> dict[str, Any]:
    # `consulted_material_search` (not `consulted`, #255): whether the local material search
    # ran. A knowledge source's `consulted` (how much of it was read) is a different thing.
    if search is None:
        return {
            "consulted_material_search": False,
            "reason": "no local asset registry",
            "results": [],
        }
    try:
        res = search(query)
    except Exception as e:  # noqa: BLE001 — a broken registry must not stop composition
        return {
            "consulted_material_search": False,
            "reason": f"search failed: {type(e).__name__}",
            "results": [],
        }
    return {
        "consulted_material_search": True,
        "query_terms": res.get("terms", []),
        "unknown_terms": res.get("unknown_terms", []),
        # metadata only: never paths
        "results": [{k: r[k] for k in _ASSET_KEYS if k in r} for r in res.get("results", [])],
    }


def check_orchestration(plan: OrchestrationPlan, assets: dict[str, Any]) -> dict[str, Any]:
    allowed = {r["id"] for r in assets.get("results", [])}
    rejected = [a for a in plan.asset_ids if a not in allowed]
    plan.asset_ids = [a for a in plan.asset_ids if a in allowed]
    return {"rejected_asset_ids": rejected}


# ------------------------------------------------------------------------- sound design
def device_catalogue() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for kind, params in DEVICES.items():
        out[kind] = {
            name: {
                k: v
                for k, v in (
                    ("type", p.type),
                    ("min", p.min),
                    ("max", p.max),
                    ("choices", list(p.choices) or None),
                )
                if v is not None
            }
            for name, p in params.items()
        }
    return out


def check_sound_design(sd: SoundDesign, allowed_assets: list[str]) -> dict[str, Any]:
    """Drop unknown device kinds and parameter names; report out-of-range values."""
    problems: list[str] = []

    def check(dev: Any, effect: bool) -> bool:
        spec = DEVICES.get(dev.kind)
        if spec is None or dev.kind.startswith("fx.") != effect:
            problems.append(
                f"{dev.name}: unknown {'effect' if effect else 'instrument'} kind "
                f"{dev.kind!r} (removed)"
            )
            return False
        for pname in list(dev.params):
            if pname not in spec:
                problems.append(f"{dev.name}: unknown param {pname!r} for {dev.kind} (removed)")
                del dev.params[pname]
                continue
            p, v = spec[pname], dev.params[pname]
            if isinstance(v, int | float) and not isinstance(v, bool):
                if (p.min is not None and v < p.min) or (p.max is not None and v > p.max):
                    problems.append(f"{dev.name}.{pname}={v} outside [{p.min}, {p.max}]")
        asset = dev.params.get("asset") if dev.kind == "sampler" else None
        if dev.kind == "synth.granular" and dev.params.get("source") not in (None, "sine", "noise"):
            asset = dev.params.get("source")
        if asset is not None and asset not in allowed_assets:
            problems.append(f"{dev.name}: asset {asset!r} not among the searched assets (removed)")
            return False
        return True

    sd.instruments = [d for d in sd.instruments if check(d, False)]
    for b in sd.buses:
        b.effects = [d for d in b.effects if check(d, True)]
    return {"problems": problems}


# --------------------------------------------------------------------------------- critic
def check_critique(c: Critique, metric_keys: set[str]) -> dict[str, Any]:
    unsupported = [
        {"aspect": o.aspect, "evidence": e}
        for o in c.observations
        for e in o.evidence
        if e.split(".")[0] not in metric_keys
    ]
    return {"evidence_not_in_inputs": unsupported}


# ---------------------------------------------------------------------------- IR summary
def ir_summary(ir: MusicIR) -> dict[str, Any]:
    tracks = []
    n_events = 0
    for t in ir.tracks:
        freqs = [
            e.freq for e in t.events if isinstance(e, NoteEvent | SynthEvent) and e.freq is not None
        ]
        n_events += len(t.events)
        tracks.append(
            {
                "id": t.id,
                "instrument": t.instrument,
                "bus": t.bus,
                "notes": sum(isinstance(e, NoteEvent) for e in t.events),
                "tones": sum(isinstance(e, SynthEvent) for e in t.events),
                "audio_events": sum(isinstance(e, AudioEvent) for e in t.events),
                "freq_range_hz": [round(min(freqs), 2), round(max(freqs), 2)] if freqs else None,
                "first_onset_s": round(min((e.start for e in t.events), default=0.0), 3),
                "last_end_s": round(max((e.start + e.dur for e in t.events), default=0.0), 3),
                "controls": [c.target for c in t.controls],
            }
        )
    return {
        "title": ir.title,
        "duration_s": round(ir.duration, 3),
        "channels": ir.channels,
        "meter": list(ir.meter) if ir.meter else None,
        "tempo_bpm": [round(s.bpm, 2) for s in ir.tempo],
        "tuning": {"kind": ir.tuning.kind, "divisions": ir.tuning.divisions},
        "instruments": [{"id": i.id, "kind": i.kind} for i in ir.instruments],
        "buses": [{"id": b.id, "effects": [e.kind for e in b.effects]} for b in ir.buses],
        "tracks": tracks,
        "events_total": n_events,
        "meta": dict(ir.meta),
    }


CRITIC_METRICS = (
    "duration_s",
    "peak_dbfs",
    "true_peak_dbfs",
    "rms_dbfs",
    "crest_factor_db",
    "dynamic_range_db",
    "silence_ratio",
    "spectral_centroid_hz",
    "spectral_flux",
    "stereo_correlation",
    "onset_count",
    "dominant_frequencies_hz",
    # evaluation v2 (#27)
    "integrated_lufs",
    "momentary_max_lufs",
    "short_term_max_lufs",
    "loudness_range_lu",
    "structure_boundaries_s",
)


def audio_metrics(analysis: dict[str, Any]) -> dict[str, Any]:
    return {k: analysis.get(k) for k in CRITIC_METRICS}

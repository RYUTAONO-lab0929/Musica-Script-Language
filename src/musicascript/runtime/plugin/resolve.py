"""Registry id -> PluginSpec, restricted to plugins inside allow-listed roots.

Plugins are identified by local Asset Registry ids (`plugin.<id>` in the IR); the IR never
contains paths. AU plugins are instantiated by the component description recorded from the
bundle's Info.plist; VST3 plugins by their bundle path (kept local).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from musicascript.assets.config import AssetConfigError, load_roots
from musicascript.assets.registry import connect, get_asset, set_parameters
from musicascript.assets.scanner import safe_lstat

from .base import ParamInfo, PluginSpec, PluginUnavailableError

PLUGIN_KIND_PREFIX = "plugin."
AU_INSTRUMENT_TYPES = frozenset({"aumu"})
AU_EFFECT_TYPES = frozenset({"aufx", "aumf"})


def registry_id(device_kind: str) -> str:
    return device_kind.removeprefix(PLUGIN_KIND_PREFIX)


def _fourcc_int(v: object) -> int | None:
    if isinstance(v, str) and len(v.encode("latin-1", "replace")) == 4:
        return int.from_bytes(v.encode("latin-1"), "big")
    return None


def _component_matches(c: dict[str, Any], wanted: str) -> bool:
    name = c.get("name") or ""
    return bool(name) and (name == wanted or name.split(": ", 1)[-1] == wanted)


def _pick_au(asset: dict[str, Any], component: str | None, role: str) -> dict[str, Any]:
    comps = [c for c in asset["meta"].get("components", []) if isinstance(c, dict)]
    allowed = AU_INSTRUMENT_TYPES if role == "instrument" else AU_EFFECT_TYPES
    usable = [c for c in comps if c.get("type") in allowed]
    if component is not None:
        hits = [c for c in usable if _component_matches(c, component)]
        if not hits:
            names = ", ".join(sorted(str(c.get("name")) for c in usable)) or "(none)"
            raise PluginUnavailableError(
                f"asset '{asset['id']}' has no {role} component '{component}'. "
                f"{role.capitalize()} components: {names}"
            )
        return hits[0]
    if len(usable) == 1:
        return usable[0]
    if not usable:
        raise PluginUnavailableError(f"asset '{asset['id']}' has no AU {role} component")
    raise PluginUnavailableError(
        f"asset '{asset['id']}' contains {len(usable)} {role} components; "
        'choose one with component: "<name>"'
    )


def _checked_path(asset: dict[str, Any]) -> Path:
    try:
        roots = {r.label: r.path for r in load_roots()}
    except AssetConfigError as e:
        raise PluginUnavailableError(f"asset config error: {e}") from e
    root = roots.get(asset["root_label"])
    path = Path(asset["abs_path"])
    if root is None or not path.is_absolute():
        raise PluginUnavailableError(f"plugin '{asset['id']}' is outside the allow-listed roots")
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError) as e:
        raise PluginUnavailableError(f"plugin '{asset['id']}' is missing on disk (rescan)") from e
    if real != path or not real.is_relative_to(root) or safe_lstat(root, real) is None:
        raise PluginUnavailableError(f"plugin '{asset['id']}' is outside the allow-listed roots")
    return real


def resolve_spec(asset_id: str, role: str, component: str | None = None) -> PluginSpec:
    with connect() as con:
        asset = get_asset(con, asset_id)
    if asset is None:
        raise PluginUnavailableError(
            f"unknown plugin asset id '{asset_id}' (run `musica assets scan`)"
        )
    kind = asset["kind"]
    if kind not in ("au", "vst3"):
        raise PluginUnavailableError(f"asset '{asset_id}' is a {kind}, not a VST3/AU plugin")
    path = _checked_path(asset)
    if kind == "au":
        c = _pick_au(asset, component, role)
        desc = tuple(_fourcc_int(c.get(k)) for k in ("type", "subtype", "manufacturer"))
        if any(x is None for x in desc):
            raise PluginUnavailableError(f"asset '{asset_id}': incomplete AU component description")
        a, b, m = desc
        assert a is not None and b is not None and m is not None
        return PluginSpec(
            asset_id=asset_id,
            format="au",
            name=str(c.get("name") or asset["name"]),
            component=str(c.get("name")) if c.get("name") else None,
            au_description=(a, b, m),
        )
    return PluginSpec(
        asset_id=asset_id, format="vst3", name=asset["name"], component=component, path=str(path)
    )


def record_parameters(spec: PluginSpec, infos: list[ParamInfo]) -> None:
    """Store what the plugin reported in the local registry (never in the repo).

    Entries of other components of the same bundle are kept.
    """
    with connect() as con:
        asset = get_asset(con, spec.asset_id)
        if asset is None:
            return
        keep = [
            p
            for p in asset.get("parameters", [])
            if isinstance(p, dict) and p.get("component") != spec.component
        ]
        new = [{**i.to_dict(), "component": spec.component} for i in infos]
        set_parameters(con, spec.asset_id, keep + new)

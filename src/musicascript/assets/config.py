"""Local asset configuration: `~/.musicascript/config.toml` (overridable via MUSICASCRIPT_HOME).

Example config::

    [[roots]]
    label = "vst3"
    path = "/Library/Audio/Plug-Ins/VST3"

    [[roots]]
    label = "samples"
    path = "~/Music/Samples"

Only directories listed here are ever scanned or read by the asset loader. A top-level
`system_plugins = true` adds the standard macOS AU/VST3 folders that exist on this machine
(see `discovery.STANDARD_PLUGIN_DIRS`; labels `plugins-au`, `plugins-au-user`,
`plugins-vst3`, `plugins-vst3-user`) unless a `[[roots]]` entry already uses that label.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

ENV_HOME = "MUSICASCRIPT_HOME"
_LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class AssetConfigError(ValueError):
    """Invalid or unsafe asset configuration."""


@dataclass(frozen=True)
class Root:
    """An allow-listed scan root. `label` is stable; `path` may move between machines."""

    label: str
    path: Path


def home_dir() -> Path:
    env = os.environ.get(ENV_HOME)
    return Path(env).expanduser() if env else Path.home() / ".musicascript"


def config_path() -> Path:
    return home_dir() / "config.toml"


def registry_path() -> Path:
    return home_dir() / "registry.sqlite"


def load_roots() -> list[Root]:
    """Read allow-listed roots. A missing config means no roots (nothing is scanned)."""
    path = config_path()
    if not path.is_file():
        return []
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise AssetConfigError(f"{path.name}: {e}") from e
    raw = data.get("roots", [])
    if not isinstance(raw, list):
        raise AssetConfigError("'roots' must be an array of tables")
    roots: list[Root] = []
    seen: set[str] = set()
    home = home_dir().expanduser().resolve()
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise AssetConfigError(f"roots[{i}] must be a table")
        label, p = entry.get("label"), entry.get("path")
        if not isinstance(label, str) or not _LABEL_RE.match(label):
            raise AssetConfigError(f"roots[{i}].label must match {_LABEL_RE.pattern}")
        if label in seen:
            raise AssetConfigError(f"duplicate root label '{label}'")
        if not isinstance(p, str) or not p:
            raise AssetConfigError(f"roots[{i}].path must be a non-empty string")
        root_path = Path(p).expanduser()
        if not root_path.is_absolute():
            raise AssetConfigError(f"roots[{i}].path must be absolute")
        resolved = root_path.resolve()
        if home == resolved or home.is_relative_to(resolved):
            # the registry would then live inside a scanned root
            raise AssetConfigError(f"root '{label}' must not contain the MusicaScript home")
        seen.add(label)
        roots.append(Root(label=label, path=resolved))
    sp = data.get("system_plugins", False)
    if not isinstance(sp, bool):
        raise AssetConfigError("'system_plugins' must be true or false")
    if sp:
        from .discovery import standard_plugin_roots

        roots += [r for r in standard_plugin_roots() if r.label not in seen]
    return roots

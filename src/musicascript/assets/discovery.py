"""Discovery of the plugins installed in the standard macOS plugin folders (#48).

These are the folders every macOS host scans, Ableton Live included when no custom plugin
folder is set:

- AU:   /Library/Audio/Plug-Ins/Components, ~/Library/Audio/Plug-Ins/Components
- VST3: /Library/Audio/Plug-Ins/VST3,       ~/Library/Audio/Plug-Ins/VST3

They become scan roots (fixed labels below) when `config.toml` has `system_plugins = true`,
so `musica assets scan` registers them and `plugin.<id>` resolves to them. Any other
folder, such as a custom VST3 folder configured in Ableton Live, is added as an ordinary
`[[roots]]` entry; `discover_plugins` lists plugin bundles of every configured root too.
Live's own preference file is a binary format and is not parsed.

What leaves this module is public: registry id, plugin name, format and vendor. Paths stay
in the local registry (see `registry.to_public`).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .config import Root
from .scanner import _read_plist, clean_text, open_regular, safe_lstat, scan_root

# (label, path) of the standard plugin folders; labels are stable registry ids' namespace.
STANDARD_PLUGIN_DIRS: tuple[tuple[str, str], ...] = (
    ("plugins-au", "/Library/Audio/Plug-Ins/Components"),
    ("plugins-au-user", "~/Library/Audio/Plug-Ins/Components"),
    ("plugins-vst3", "/Library/Audio/Plug-Ins/VST3"),
    ("plugins-vst3-user", "~/Library/Audio/Plug-Ins/VST3"),
)
PLUGIN_KINDS = ("au", "vst3")
MAX_MODULEINFO_BYTES = 1_000_000
# "1.4.6, Copyright © 2022 Some Vendor GmbH" -> "Some Vendor GmbH"
_COPYRIGHT_RE = re.compile(
    r"(?:copyright|\(c\)|©)\s*(?:©\s*)?(?:\d{4}(?:\s*[-–]\s*\d{4})?,?\s+)?(?:by\s+)?"
    r"([^,;\n]{2,80})",
    re.IGNORECASE,
)
_VENDOR_RE = re.compile(r'"Vendor"\s*:\s*"((?:[^"\\]|\\.){1,200})"')


def standard_plugin_roots(dirs: tuple[tuple[str, str], ...] | None = None) -> list[Root]:
    """The standard plugin folders (default: STANDARD_PLUGIN_DIRS) that exist here, as roots."""
    out = []
    for label, p in STANDARD_PLUGIN_DIRS if dirs is None else dirs:
        path = Path(p).expanduser()
        if path.is_dir():
            out.append(Root(label=label, path=path.resolve()))
    return out


def vst3_vendor(bundle: Path) -> str | None:
    """Vendor of a VST3 bundle: `Contents/Resources/moduleinfo.json` (VST3 SDK 3.7+) if
    present, else the copyright holder in Info.plist; None if neither says. The real vendor
    string is what the host reports once the plugin is loaded."""
    return _moduleinfo_vendor(bundle) or _copyright_vendor(bundle)


def _copyright_vendor(bundle: Path) -> str | None:
    info = _read_plist(bundle, bundle / "Contents" / "Info.plist")
    for key in ("NSHumanReadableCopyright", "CFBundleGetInfoString"):
        v = info.get(key) if info else None
        if isinstance(v, str) and (m := _COPYRIGHT_RE.search(v)):
            vendor = m.group(1).strip().rstrip(".")
            if vendor and not vendor[0].isdecimal():
                return vendor
    return None


def _moduleinfo_vendor(bundle: Path) -> str | None:
    """The file is JSON5-like (trailing commas), so only the first "Vendor" string is read."""
    p = bundle / "Contents" / "Resources" / "moduleinfo.json"
    if safe_lstat(bundle, p) is None:
        return None
    try:
        with open_regular(bundle, p) as f:
            text = f.read(MAX_MODULEINFO_BYTES + 1)
    except OSError:
        return None
    if len(text) > MAX_MODULEINFO_BYTES:
        return None
    m = _VENDOR_RE.search(text.decode("utf-8", "replace"))
    if m is None:
        return None
    try:
        vendor = json.loads(f'"{m.group(1)}"')
    except ValueError:
        return None
    return str(vendor).strip() or None


def _split_au_name(name: str) -> tuple[str | None, str]:
    """AU component names are "Vendor: Plugin" by convention."""
    vendor, sep, short = name.partition(": ")
    return (vendor.strip() or None, short.strip()) if sep else (None, name)


def discover_plugins(roots: list[Root]) -> list[dict[str, Any]]:
    """Plugins in `roots`, one entry per AU component / VST3 bundle, sorted by name.

    Each entry: `id` (registry id), `name`, `format` ("au" | "vst3"), `vendor` (or None),
    plus `component` and `type` (four-char code, e.g. "aumu" instrument, "aufx" effect)
    for AU. Never a path. AU bundles that declare no component (e.g. an empty folder left
    by an installer) cannot be loaded and are left out; VST3 bundles without an Info.plist
    are listed (the host decides)."""
    out: list[dict[str, Any]] = []
    for root in roots:
        for rec in scan_root(root).assets:
            if rec.kind == "vst3":
                vendor = vst3_vendor(Path(rec.abs_path)) if rec.abs_path.endswith(".vst3") else None
                out.append({"id": rec.id, "name": rec.name, "format": "vst3", "vendor": vendor})
            elif rec.kind == "au":
                comps = rec.meta.get("components") or []
                for c in comps:
                    full = c.get("name") or rec.name
                    vendor, short = _split_au_name(full)
                    out.append(
                        {
                            "id": rec.id,
                            "name": short,
                            "format": "au",
                            "vendor": vendor or c.get("manufacturer"),
                            "component": short,
                            "type": c.get("type"),
                        }
                    )
    out = [_clean_entry(e) for e in out]
    out.sort(key=lambda e: (str(e["name"]).lower(), e["format"], e["id"]))
    return out


def _clean_entry(e: dict[str, Any]) -> dict[str, Any]:
    """Every string is plugin-supplied (a file name, plist or moduleinfo text): no control
    characters, bounded length, so printing an entry cannot drive the terminal."""
    out: dict[str, Any] = {}
    for k, v in e.items():
        if isinstance(v, str):
            v = clean_text(v).strip()
            if not v and k != "name":
                v = None
        out[k] = v
    return out

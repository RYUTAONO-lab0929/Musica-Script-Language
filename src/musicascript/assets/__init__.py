"""Local Asset Registry: read-only scanning of allow-listed roots into a local SQLite store.

The IR refers to assets by registry id only; paths never leave the local registry.
"""

from .config import AssetConfigError, Root, config_path, home_dir, load_roots, registry_path
from .loader import AssetError, load_asset, resolve_path
from .registry import (
    connect,
    get_asset,
    list_assets,
    public_export,
    scan_all,
    set_parameters,
    to_public,
)
from .scanner import KINDS, AssetRecord, ScanResult, asset_id, scan_root

__all__ = [
    "KINDS",
    "AssetConfigError",
    "AssetError",
    "AssetRecord",
    "Root",
    "ScanResult",
    "asset_id",
    "config_path",
    "connect",
    "get_asset",
    "home_dir",
    "list_assets",
    "load_asset",
    "load_roots",
    "public_export",
    "registry_path",
    "resolve_path",
    "scan_all",
    "scan_root",
    "set_parameters",
    "to_public",
]

"""Plugin discovery in the standard plugin folders (#48). CI-safe: fake bundles only."""

from __future__ import annotations

import json
import plistlib
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from musicascript import assets
from musicascript.assets import discovery
from musicascript.assets.config import AssetConfigError, Root
from musicascript.assets.discovery import discover_plugins, standard_plugin_roots, vst3_vendor
from musicascript.cli import main


def _plist(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        plistlib.dump(data, f, fmt=plistlib.FMT_BINARY)  # binary: may hold control chars


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    au, vst3 = tmp_path / "Components", tmp_path / "VST3"
    _plist(
        au / "Synth.component" / "Contents" / "Info.plist",
        {
            "CFBundleName": "Synth",
            "AudioComponents": [
                {"manufacturer": "Exmp", "type": "aumu", "subtype": "syn1", "name": "Ex Co: Synth"},
                {
                    "manufacturer": "Exmp",
                    "type": "aumf",
                    "subtype": "syn2",
                    "name": "Ex Co: Synth FX",
                },
            ],
        },
    )
    (au / "Empty.component").mkdir()  # installer leftover: no Info.plist, cannot load
    _plist(
        vst3 / "Verb.vst3" / "Contents" / "Info.plist",
        {"CFBundleName": "Verb", "CFBundleGetInfoString": "2.1, Copyright © 2023 Verb Makers Ltd."},
    )
    mod = vst3 / "Comp.vst3" / "Contents" / "Resources" / "moduleinfo.json"
    _plist(mod.parents[1] / "Info.plist", {"CFBundleName": "Comp"})
    mod.parent.mkdir()
    mod.write_text('{"Name": "Comp", "Factory Info": {"Vendor": "Comp \\"Labs\\"", }, }')
    _plist(vst3 / "Anon.vst3" / "Contents" / "Info.plist", {"CFBundleName": "Anon"})
    dirs = (
        ("plugins-au", str(au)),
        ("plugins-vst3", str(vst3)),
        ("plugins-gone", str(tmp_path / "x")),
    )
    monkeypatch.setattr(discovery, "STANDARD_PLUGIN_DIRS", dirs)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(home))
    return {"au": au, "vst3": vst3, "home": home, "tmp": tmp_path}


def test_standard_roots_are_the_existing_folders(folders: dict[str, Path]) -> None:
    roots = standard_plugin_roots(discovery.STANDARD_PLUGIN_DIRS)
    assert [r.label for r in roots] == ["plugins-au", "plugins-vst3"]


def test_discovery_lists_name_format_vendor_and_id_only(folders: dict[str, Path]) -> None:
    found = discover_plugins(standard_plugin_roots(discovery.STANDARD_PLUGIN_DIRS))
    view = [(p["name"], p["format"], p["vendor"], p.get("type")) for p in found]
    assert view == [
        ("Anon", "vst3", None, None),
        ("Comp", "vst3", 'Comp "Labs"', None),
        ("Synth", "au", "Ex Co", "aumu"),
        ("Synth FX", "au", "Ex Co", "aumf"),
        ("Verb", "vst3", "Verb Makers Ltd", None),
    ]
    text = json.dumps(found)
    assert str(folders["tmp"]) not in text and "/" not in text.replace("\\/", "")
    assert all(set(p) <= {"id", "name", "format", "vendor", "component", "type"} for p in found)


def test_vendor_needs_a_real_holder(tmp_path: Path) -> None:
    b = tmp_path / "X.vst3"
    _plist(b / "Contents" / "Info.plist", {"CFBundleGetInfoString": "1.0, Copyright 2020"})
    assert vst3_vendor(b) is None


def test_system_plugins_config_adds_the_folders(folders: dict[str, Path]) -> None:
    cfg = folders["home"] / "config.toml"
    cfg.write_text("system_plugins = true\n")
    roots = assets.load_roots()
    assert [r.label for r in roots] == ["plugins-au", "plugins-vst3"]
    # an explicit root with the same label wins (e.g. a different folder for that label)
    cfg.write_text(
        f'system_plugins = true\n[[roots]]\nlabel = "plugins-au"\npath = "{folders["tmp"] / "x"}"\n'
    )
    assert [(r.label, r.path.name) for r in assets.load_roots()] == [
        ("plugins-au", "x"),
        ("plugins-vst3", "VST3"),
    ]
    cfg.write_text('system_plugins = "yes"\n')
    with pytest.raises(AssetConfigError, match="system_plugins"):
        assets.load_roots()


def test_scanned_system_plugins_resolve_by_id(folders: dict[str, Path]) -> None:
    (folders["home"] / "config.toml").write_text("system_plugins = true\n")
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
        ids = {a["id"] for a in assets.list_assets(con)}
    found = discover_plugins(standard_plugin_roots(discovery.STANDARD_PLUGIN_DIRS))
    assert {p["id"] for p in found} <= ids
    from musicascript.runtime.plugin.resolve import resolve_spec

    synth = next(p for p in found if p["name"] == "Synth")
    spec = resolve_spec(synth["id"], "instrument", "Synth")
    assert spec.format == "au" and spec.name == "Ex Co: Synth"


def test_cli_discover_prints_no_paths(
    folders: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["plugins", "discover", "--json"]) == 0
    out = capsys.readouterr().out
    assert str(folders["tmp"]) not in out
    assert {p["name"] for p in json.loads(out)} == {"Anon", "Comp", "Synth", "Synth FX", "Verb"}
    assert main(["plugins", "discover"]) == 0
    captured = capsys.readouterr()
    assert "Synth\tau [aumu]\tEx Co\tau_" in captured.out
    assert "system_plugins = true" in captured.err
    assert str(folders["tmp"]) not in captured.out + captured.err


def test_configured_root_plugins_are_discovered_too(folders: dict[str, Path]) -> None:
    extra = folders["tmp"] / "LiveCustomVST3"
    _plist(extra / "Custom.vst3" / "Contents" / "Info.plist", {"CFBundleName": "Custom"})
    found = discover_plugins([Root("ableton-vst3", extra.resolve())])
    assert [(p["name"], p["format"]) for p in found] == [("Custom", "vst3")]


@pytest.mark.skipif(sys.platform != "darwin", reason="cfprefsd is macOS only")
def test_sandbox_blocks_preference_writes(tmp_path: Path) -> None:
    """#48: a plugin created its preferences file in the real Library through cfprefsd,
    which the file-write rules do not cover; the profile denies the daemons' services.

    Uses a throwaway domain that nothing else can own (random suffix). If the rule ever
    regressed, the write would land in that domain only, and exactly that domain is removed
    again; no other preference is read or touched."""
    from musicascript.runtime.plugin.executor import SANDBOX_EXEC, sandbox_profile

    domain = f"org.musicascript.test.sandbox-probe.{uuid.uuid4().hex}"
    plist = Path.home() / "Library" / "Preferences" / f"{domain}.plist"
    assert not plist.exists()
    proc = subprocess.run(
        [SANDBOX_EXEC, "-p", sandbox_profile(str(tmp_path)), "/usr/bin/defaults", "write",
         domain, "probe", "-int", "1"],
        capture_output=True,
        check=False,
        timeout=30,
    )  # fmt: skip
    try:
        assert proc.returncode != 0, "a sandboxed process wrote a preference"
    finally:
        if proc.returncode == 0 or plist.exists():  # regression: undo only this domain
            subprocess.run(["/usr/bin/defaults", "delete", domain], check=False, timeout=30)
            plist.unlink(missing_ok=True)
    assert not plist.exists()


def test_bundle_text_cannot_inject_terminal_escapes(
    folders: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    evil = "Nice\x1b]0;owned\x07\x1b[2J\x9b31m" + "y" * 500
    _plist(
        folders["vst3"] / "Evil.vst3" / "Contents" / "Info.plist",
        {"CFBundleName": evil, "CFBundleGetInfoString": "Copyright 2020 Bad\x1b[5m Co"},
    )
    _plist(
        folders["au"] / "EvilAU.component" / "Contents" / "Info.plist",
        {"AudioComponents": [{"manufacturer": "Ev\x1bl", "type": "aumu", "subtype": "e1",
                              "name": "Ve\x1b[1mndor: " + evil}]},
    )  # fmt: skip
    found = discover_plugins(standard_plugin_roots())
    evil_ones = [p for p in found if p["name"].startswith("Nice")]
    assert len(evil_ones) == 2
    for p in found:
        for v in p.values():
            if isinstance(v, str):
                assert not any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in v), v
                assert len(v) <= 200
    # only the control characters go; the rest is harmless text
    assert {p["vendor"] for p in evil_ones} == {"Bad[5m Co", "Ve[1mndor"}
    assert main(["plugins", "discover"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "\x9b" not in out


def test_format_and_bidi_characters_are_dropped() -> None:
    from musicascript.assets.scanner import clean_text

    s = "Good\u202eevil\u2066x\u2069\u200b\u2028\u2029\ufeff\u00adEnd"
    assert clean_text(s) == "GoodevilxEnd"
    assert clean_text("Ünïcödé 日本語 – fine") == "Ünïcödé 日本語 – fine"


def test_smoke_targets_are_opt_in_only() -> None:
    from test_plugin_smoke_local import parse_targets

    assert parse_targets(None) == [] and parse_targets("") == [] and parse_targets(" , ") == []
    assert parse_targets("FM8:vst3:instrument:FM8, Cardinal:vst3:effect") == [
        ("FM8", "vst3", "instrument", "FM8"),
        ("Cardinal", "vst3", "effect", None),
    ]
    for bad in ("FM8", "FM8:dll:instrument", "FM8:au:drums", "a:au:effect:b:c"):
        with pytest.raises(ValueError):
            parse_targets(bad)


def test_local_only_is_deselected_by_default() -> None:
    import tomllib

    cfg = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert cfg["tool"]["pytest"]["ini_options"]["addopts"] == ["-m", "not local_only"]

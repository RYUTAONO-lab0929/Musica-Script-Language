"""Asset Registry tests: temp dirs only (MUSICASCRIPT_HOME), fake bundles, generated WAVs."""

from __future__ import annotations

import getpass
import json
import os
import plistlib
import shutil
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from musicascript import assets
from musicascript.cli import main
from musicascript.lang.compiler import compile_source
from musicascript.runtime.standalone.renderer import render


def _write_config(home: Path, roots: dict[str, Path]) -> None:
    lines = [f'[[roots]]\nlabel = "{k}"\npath = "{v}"\n' for k, v in roots.items()]
    (home / "config.toml").write_text("\n".join(lines), encoding="utf-8")


def _plist(path: Path, data: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        plistlib.dump(data, f)


def _wav(path: Path, sr: int, seconds: float, channels: int, freq: float = 440.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(sr * seconds)) / sr
    x = 0.5 * np.sin(2 * np.pi * freq * t)
    sf.write(str(path), np.stack([x] * channels, axis=1), sr)


def _make_library(root: Path) -> None:
    _plist(
        root / "Plugins" / "FakeSynth.vst3" / "Contents" / "Info.plist",
        {
            "CFBundleName": "FakeSynth",
            "CFBundleIdentifier": "com.example.fakesynth",
            "CFBundleShortVersionString": "1.2.3",
            "NSHumanReadableCopyright": "Licensed to Secret Person",
        },
    )
    (root / "Plugins" / "Bare.vst3").mkdir(parents=True)  # bundle without Info.plist
    _plist(
        root / "Components" / "FakeAU.component" / "Contents" / "Info.plist",
        {
            "CFBundleName": "FakeAU",
            "CFBundleIdentifier": "com.example.fakeau",
            "CFBundleVersion": "4.5",
            "AudioComponents": [
                {
                    "manufacturer": "Exmp",
                    "type": "aumu",
                    "subtype": "FkAu",
                    "name": "Example: FakeAU",
                    "version": 1,
                }
            ],
        },
    )
    for rel in ("Racks/Pad.adg", "Racks/Comp.adv", "M4L/LFO.amxd", "Kontakt/Piano.nki"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"\x00fake")
    _wav(root / "Samples" / "tone.wav", 44100, 1.0, 2)
    _wav(root / "Samples" / "deep" / "mono.flac", 48000, 0.5, 1)
    (root / "Samples" / "notes.txt").write_text("ignored")


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            p = Path(dirpath) / n
            st = p.lstat()
            out[str(p.relative_to(root))] = (st.st_mtime_ns, st.st_size)
    out["."] = (root.stat().st_mtime_ns, 0)
    return out


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home = tmp_path / "mshome"
    home.mkdir()
    lib = tmp_path / "library"
    _make_library(lib)
    monkeypatch.setenv(assets.config.ENV_HOME, str(home))
    _write_config(home, {"lib": lib})
    return home, lib


def _scan() -> list[assets.ScanResult]:
    with assets.connect() as con:
        return assets.scan_all(assets.load_roots(), con)


def _by_name() -> dict[str, dict]:  # type: ignore[type-arg]
    with assets.connect() as con:
        return {a["name"]: a for a in assets.list_assets(con)}


def test_registry_lives_in_musicascript_home(env: tuple[Path, Path]) -> None:
    home, _ = env
    assert assets.registry_path() == home / "registry.sqlite"
    _scan()
    assert (home / "registry.sqlite").is_file()


def test_scan_finds_each_kind(env: tuple[Path, Path]) -> None:
    (res,) = _scan()
    assert not res.truncated
    kinds = sorted(a.kind for a in res.assets)
    assert kinds == sorted(["vst3", "vst3", "au", "adg", "adv", "amxd", "nki", "audio", "audio"])
    items = _by_name()
    vst = items["FakeSynth"]
    assert vst["meta"]["bundle_id"] == "com.example.fakesynth"
    assert vst["meta"]["version"] == "1.2.3"
    assert vst["parameters"] == []  # never invented; filled only by a real plugin host
    assert items["Bare"]["meta"] == {"info_plist": False}
    au = items["Example: FakeAU"]
    assert au["kind"] == "au"
    assert au["meta"]["components"] == [
        {"manufacturer": "Exmp", "type": "aumu", "subtype": "FkAu", "name": "Example: FakeAU"}
    ]
    assert au["meta"]["version"] == "4.5"
    tone = items["tone"]
    assert tone["meta"]["sample_rate"] == 44100
    assert tone["meta"]["channels"] == 2
    assert tone["meta"]["duration_s"] == pytest.approx(1.0)
    assert items["mono"]["meta"]["channels"] == 1
    for n in ("Pad", "Comp", "LFO", "Piano"):
        assert n in items
    # license/copyright text is never stored
    with assets.connect() as con:
        dump = json.dumps(assets.list_assets(con))
    assert "Secret Person" not in dump


def test_scan_is_read_only(env: tuple[Path, Path]) -> None:
    _, lib = env
    before = _snapshot(lib)
    _scan()
    _scan()
    assert _snapshot(lib) == before


def test_symlinks_out_of_root_not_followed(env: tuple[Path, Path], tmp_path: Path) -> None:
    _, lib = env
    outside = tmp_path / "outside"
    _wav(outside / "secret.wav", 22050, 0.2, 1)
    (lib / "link_dir").symlink_to(outside, target_is_directory=True)
    (lib / "link.wav").symlink_to(outside / "secret.wav")
    _scan()
    names = _by_name()
    assert "secret" not in names and "link" not in names


def test_file_cap_and_depth_cap(env: tuple[Path, Path]) -> None:
    _, lib = env
    deep = lib.joinpath(*[f"d{i}" for i in range(6)])
    _wav(deep / "far.wav", 22050, 0.1, 1)
    root = assets.load_roots()[0]
    assert "far" not in {a.name for a in assets.scan_root(root, max_depth=3).assets}
    assert "far" in {a.name for a in assets.scan_root(root).assets}
    assert assets.scan_root(root, max_files=2).truncated


def test_ids_stable_across_rescans_and_root_moves(env: tuple[Path, Path], tmp_path: Path) -> None:
    home, lib = env
    (first,) = _scan()
    ids1 = sorted(a.id for a in first.assets)
    (second,) = _scan()
    assert sorted(a.id for a in second.assets) == ids1
    moved = tmp_path / "elsewhere" / "library2"
    shutil.copytree(lib, moved)
    shutil.rmtree(lib)
    _write_config(home, {"lib": moved})
    (third,) = _scan()
    assert sorted(a.id for a in third.assets) == ids1
    with assets.connect() as con:
        rows = assets.list_assets(con)
    assert sorted(r["id"] for r in rows) == ids1
    assert all(r["abs_path"].startswith(str(moved.resolve())) for r in rows)
    # id depends on the root label, not the absolute path
    assert assets.asset_id("audio", "lib", "Samples/tone.wav") in ids1
    assert assets.asset_id("audio", "other", "Samples/tone.wav") not in ids1


def test_public_export_has_no_paths_or_user(
    env: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _scan()
    assert main(["assets", "list", "--public"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["schema"] == assets.registry.PUBLIC_SCHEMA
    assert len(data["assets"]) == 9
    for bad in (str(tmp_path), str(tmp_path.resolve()), str(Path.home()), getpass.getuser()):
        assert bad not in out
    assert "/" not in "".join(json.dumps(a["meta"]) for a in data["assets"] if a["kind"] != "au")
    for a in data["assets"]:
        assert set(a) == {"id", "kind", "name", "meta", "parameters"}
        assert a["parameters"] == []
    assert "Secret Person" not in out and "Licensed" not in out


def test_public_scrub_redacts_path_like_values() -> None:
    pub = assets.to_public(
        {
            "id": "x",
            "kind": "audio",
            "name": "/Users/someone/x",
            "abs_path": "/a/b",
            "meta": {"note": "see ~/Music/x", "ok": "Bass / Lead"},
        }
    )
    assert pub["name"] == "<redacted>"
    assert pub["meta"] == {"note": "<redacted>", "ok": "Bass / Lead"}


def test_cli_scan_list_show(env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["assets", "scan"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary[0]["counts"] == {
        "vst3": 2,
        "au": 1,
        "adg": 1,
        "adv": 1,
        "amxd": 1,
        "nki": 1,
        "audio": 2,
    }
    assert main(["assets", "list", "--kind", "audio"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2
    aid = lines[0].split("\t")[0]
    assert main(["assets", "show", aid]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == aid
    assert main(["assets", "show", "audio_nope"]) == 1


def test_cli_scan_without_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(assets.config.ENV_HOME, str(tmp_path / "empty"))
    assert main(["assets", "scan"]) == 1


def test_config_rejects_bad_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setenv(assets.config.ENV_HOME, str(home))
    (home / "config.toml").write_text('[[roots]]\nlabel = "x"\npath = "relative/dir"\n')
    with pytest.raises(assets.AssetConfigError):
        assets.load_roots()
    _write_config(home, {"x": tmp_path})  # would contain the registry
    with pytest.raises(assets.AssetConfigError):
        assets.load_roots()


def test_load_asset_mono_resampled(env: tuple[Path, Path]) -> None:
    _scan()
    items = _by_name()
    x = assets.load_asset(items["tone"]["id"], 22050)
    assert x.dtype == np.float64 and x.ndim == 1
    assert len(x) == pytest.approx(22050, abs=2)
    assert 0.4 < float(np.max(np.abs(x))) < 0.6
    y = assets.load_asset(items["mono"]["id"], 48000)
    assert len(y) == 24000


def test_load_asset_refuses_outside_roots(env: tuple[Path, Path], tmp_path: Path) -> None:
    home, lib = env
    _scan()
    aid = _by_name()["tone"]["id"]
    # root removed from allow-list -> refused even though registry still knows the path
    other = tmp_path / "other"
    other.mkdir()
    _write_config(home, {"other": other})
    with pytest.raises(assets.AssetError, match="outside"):
        assets.load_asset(aid, 48000)
    # registry entry tampered to point outside the roots -> refused
    _write_config(home, {"lib": lib})
    outside = tmp_path / "evil.wav"
    _wav(outside, 22050, 0.1, 1)
    with assets.connect() as con:
        con.execute("UPDATE assets SET abs_path = ? WHERE id = ?", (str(outside), aid))
    with pytest.raises(assets.AssetError, match="outside"):
        assets.load_asset(aid, 48000)
    # symlink inside the root pointing out -> refused (resolved path is checked)
    link = lib / "Samples" / "sneaky.wav"
    link.symlink_to(outside)
    with assets.connect() as con:
        con.execute("UPDATE assets SET abs_path = ? WHERE id = ?", (str(link), aid))
    with pytest.raises(assets.AssetError, match="outside"):
        assets.load_asset(aid, 48000)
    with pytest.raises(assets.AssetError, match="unknown"):
        assets.load_asset("audio_doesnotexist", 48000)
    vst = _by_name()["FakeSynth"]["id"]
    with pytest.raises(assets.AssetError, match="not audio"):
        assets.load_asset(vst, 48000)


def test_sampler_renders_registry_asset(env: tuple[Path, Path]) -> None:
    _scan()
    aid = _by_name()["tone"]["id"]
    src = (
        'piece "s" { length 3s '
        f'instrument smp = sampler(asset: "{aid}", root: 440hz, release: 50ms) '
        "part p on smp { at 0s: seq [A4:500ms, E5:500ms, A3:500ms] } }"
    )
    ir, _ = compile_source(src)
    assert aid in json.dumps(ir.model_dump()) and "/" not in aid
    res = render(ir, sr=22050, load_asset=assets.load_asset)
    peak = float(np.max(np.abs(res.mix)))
    rms = float(np.sqrt(np.mean(res.mix**2)))
    assert np.all(np.isfinite(res.mix))
    assert peak > 0.05 and rms > 0.01


def test_symlinks_inside_bundles_not_followed(env: tuple[Path, Path], tmp_path: Path) -> None:
    _, lib = env
    outside = tmp_path / "outside_bundle"
    _plist(
        outside / "Contents" / "Info.plist",
        {"CFBundleName": "Leaked", "CFBundleIdentifier": "com.outside.leak"},
    )
    evil = lib / "Plugins" / "Evil.vst3"
    evil.mkdir()
    (evil / "Contents").symlink_to(outside / "Contents", target_is_directory=True)
    evil2 = lib / "Plugins" / "Evil2.component" / "Contents"
    evil2.mkdir(parents=True)
    (evil2 / "Info.plist").symlink_to(outside / "Contents" / "Info.plist")
    _scan()
    items = _by_name()
    assert items["Evil"]["meta"] == {"info_plist": False}
    assert items["Evil2"]["meta"] == {"info_plist": False}
    with assets.connect() as con:
        assert "leak" not in json.dumps(assets.list_assets(con)).lower()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
def test_fifo_with_audio_extension_is_skipped_quickly(env: tuple[Path, Path]) -> None:
    import time

    _, lib = env
    os.mkfifo(lib / "Samples" / "pipe.wav")
    os.mkfifo(lib / "Plugins" / "pipe.vst3")
    os.mkfifo(lib / "Racks" / "pipe.adg")
    t0 = time.monotonic()
    _scan()
    assert time.monotonic() - t0 < 10
    assert "pipe" not in _by_name()
    # a registry entry pointed at a FIFO must be refused by the loader, not hang it
    aid = _by_name()["tone"]["id"]
    with assets.connect() as con:
        con.execute(
            "UPDATE assets SET abs_path = ? WHERE id = ?", (str(lib / "Samples" / "pipe.wav"), aid)
        )
    t0 = time.monotonic()
    with pytest.raises(assets.AssetError):
        assets.load_asset(aid, 48000)
    assert time.monotonic() - t0 < 10


def test_missing_root_or_errors_keep_registry_entries(
    env: tuple[Path, Path], tmp_path: Path
) -> None:
    _, lib = env
    (first,) = _scan()
    n = len(first.assets)
    hidden = tmp_path / "unmounted"
    lib.rename(hidden)  # root disappears (e.g. external drive unplugged)
    (res,) = _scan()
    assert res.errors == 1 and res.assets == []
    with assets.connect() as con:
        assert len(assets.list_assets(con)) == n
    hidden.rename(lib)
    # an unreadable sub-directory is an error too: nothing gets deleted
    (lib / "Samples" / "tone.wav").unlink()
    locked = lib / "Racks"
    locked.chmod(0)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("running with privileges that ignore permissions")
        (res,) = _scan()
        assert res.errors >= 1
        with assets.connect() as con:
            assert len(assets.list_assets(con)) == n
    finally:
        locked.chmod(0o755)
    (res,) = _scan()  # clean scan: the vanished file is removed now
    assert res.errors == 0
    with assets.connect() as con:
        assert len(assets.list_assets(con)) == n - 1


def test_file_cap_enforced_within_flat_directory(env: tuple[Path, Path], tmp_path: Path) -> None:
    flat = tmp_path / "flat"
    flat.mkdir()
    for i in range(50):
        (flat / f"k{i:03d}.nki").write_bytes(b"x")
    res = assets.scan_root(assets.Root("flat", flat), max_files=10)
    assert res.truncated
    assert res.files_seen == 10
    assert len(res.assets) == 10


def test_loader_cache_bounded_by_bytes(env: tuple[Path, Path]) -> None:
    from musicascript.assets import loader

    _scan()
    ids = [_by_name()[n]["id"] for n in ("tone", "mono")]
    cache = loader._ByteBoundedCache(max_bytes=300_000)
    orig = loader._cache
    loader._cache = cache
    try:
        for sr in (22050, 44100, 48000, 96000):
            for aid in ids:
                assets.load_asset(aid, sr)
                assert cache.nbytes <= 300_000
    finally:
        loader._cache = orig


def test_resolve_path_uses_the_assets_own_root(env: tuple[Path, Path], tmp_path: Path) -> None:
    home, lib = env
    _scan()
    aid = _by_name()["tone"]["id"]
    # same directory allow-listed under another label: the asset's own root label is gone
    _write_config(home, {"renamed": lib})
    with pytest.raises(assets.AssetError, match="outside"):
        assets.resolve_path(aid)


@pytest.mark.parametrize(
    "value",
    [
        "file:///Volumes/x/y.wav",
        "C:\\Users\\me\\x.wav",
        "see D:/Samples/kick.wav",
        "\\\\server\\share",
    ],
)
def test_public_scrub_catches_urls_and_windows_paths(value: str) -> None:
    pub = assets.to_public({"id": "x", "kind": "audio", "name": "n", "meta": {"v": value}})
    assert pub["meta"]["v"] == "<redacted>"


@pytest.mark.local_only
def test_local_scan_real_vst3_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path("/Library/Audio/Plug-Ins/VST3")
    if not real.is_dir():
        pytest.skip("no system VST3 folder")
    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setenv(assets.config.ENV_HOME, str(home))
    _write_config(home, {"system_vst3": real})
    top_before = {p.name: p.lstat().st_mtime_ns for p in real.iterdir()}
    (res,) = _scan()
    assert {p.name: p.lstat().st_mtime_ns for p in real.iterdir()} == top_before
    vst3 = [a for a in res.assets if a.kind == "vst3"]
    with_plist = sum(1 for a in vst3 if a.meta.get("info_plist"))
    print(
        f"\nlocal_only scan: vst3={len(vst3)} with_info_plist={with_plist} "
        f"files_seen={res.files_seen} truncated={res.truncated} errors={res.errors}"
    )
    assert len(vst3) >= 1
    with assets.connect() as con:
        out = json.dumps(assets.public_export(con))
    assert str(real) not in out and getpass.getuser() not in out

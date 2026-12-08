"""Plugin runtime tests that run in CI: fake host backends, fake bundles, temp registry.

Nothing here loads a real plugin; see test_plugin_local.py (local_only) for that.
"""

from __future__ import annotations

import json
import plistlib
import re
import time
from pathlib import Path

import numpy as np
import pytest
from _plugin_fakes import FakeBackend, UnavailableBackend

from musicascript import assets
from musicascript.ir.models import (
    Bus,
    ControlCurve,
    DeviceDef,
    MusicIR,
    NoteEvent,
    Provenance,
    SynthEvent,
    TempoSegment,
    Track,
    Tuning,
)
from musicascript.runtime.plugin import (
    InProcessExecutor,
    PluginParamError,
    PluginTimeoutError,
    PluginUnavailableError,
    SubprocessExecutor,
    render,
)
from musicascript.runtime.plugin.executor import Job, load_backend
from musicascript.runtime.plugin.params import bind, param_key, unique_keys
from musicascript.runtime.plugin.resolve import resolve_spec
from musicascript.runtime.standalone.renderer import RenderError
from musicascript.runtime.standalone.renderer import render as standalone_render

ABS_PATH = re.compile(r"(^|[\s\"'=(])(/[A-Za-z]|~/)")


# ---------------------------------------------------------------- fixtures
@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A temp MUSICASCRIPT_HOME with one fake AU bundle (instrument + effect component)."""
    home, root = tmp_path / "home", tmp_path / "lib"
    home.mkdir()
    bundle = root / "FakeAU.component" / "Contents" / "Info.plist"
    bundle.parent.mkdir(parents=True)
    with bundle.open("wb") as f:
        plistlib.dump(
            {
                "CFBundleName": "FakeAU",
                "AudioComponents": [
                    {"manufacturer": "Exmp", "type": "aumu", "subtype": "inst", "name": "Ex: Inst"},
                    {"manufacturer": "Exmp", "type": "aufx", "subtype": "gain", "name": "Ex: Gain"},
                    {
                        "manufacturer": "Exmp",
                        "type": "aufx",
                        "subtype": "gai2",
                        "name": "Ex: Gain2",
                    },
                ],
            },
            f,
        )
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "lib"\npath = "{root}"\n')
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(home))
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
        (au,) = assets.list_assets(con, "au")
    return {"id": au["id"], "home": str(home), "root": str(root)}


def _ir(
    asset: str,
    inst_params: dict | None = None,
    fx_params: dict | None = None,
    controls: list[ControlCurve] | None = None,
    events: list | None = None,
    channels: int = 2,
) -> MusicIR:
    evs = events or [
        NoteEvent(start=0.0, dur=0.4, freq=440.0, velocity=1.0),
        NoteEvent(start=0.5, dur=0.4, freq=440.0 * 2 ** (0.5 / 12), velocity=1.0),
    ]
    return MusicIR(
        title="t",
        duration=1.0,
        channels=channels,
        tempo=[TempoSegment(start_beat=0, start_time=0, bpm=120, bpm_end=120)],
        tuning=Tuning(kind="edo", reference_hz=440, divisions=12),
        instruments=[
            DeviceDef(
                id="keys",
                kind=f"plugin.{asset}",
                params={"component": "Inst", **(inst_params or {})},
            )
        ],
        buses=[
            Bus(
                id="b",
                effects=[
                    DeviceDef(
                        id="amp",
                        kind=f"plugin.{asset}",
                        params={"component": "Gain", **(fx_params or {})},
                    ),
                    DeviceDef(id="verb", kind="fx.reverb", params={"size": 0.3, "mix": 0.2}),
                ],
            )
        ],
        tracks=[Track(id="t1", instrument="keys", bus="b", events=evs, controls=controls or [])],
        provenance=Provenance(compiler="test", source_sha256="0"),
    )


FAKE = InProcessExecutor(FakeBackend())


# ---------------------------------------------------------------- params
def test_param_keys_are_derived_from_reported_names() -> None:
    assert param_key("Dry/Wet Mix") == "dry_wet_mix"
    assert param_key("2nd Osc") == "p_2nd_osc"
    assert param_key("   ") == "param"
    # reserved runtime/mixer keys are never produced, duplicates get suffixes
    assert unique_keys(["Gain", "Gain", "Component", "Pan"]) == [
        "gain_2",
        "gain_3",
        "component_2",
        "pan_2",
    ]


def test_bind_rejects_invented_and_out_of_range_params() -> None:
    infos = FakeBackend().load(resolve_dummy(), 48000).parameters()
    with pytest.raises(PluginParamError, match="reported no parameter 'drive'.*output_gain"):
        bind(infos, {"drive": 1.0}, [], "amp", 48000, 10)
    with pytest.raises(PluginParamError, match="outside the range 0..2"):
        bind(infos, {"output_gain": 3.0}, [], "amp", 48000, 10)
    with pytest.raises(PluginParamError, match="read-only"):
        bind(infos, {"meter": 0.5}, [], "amp", 48000, 10)
    with pytest.raises(PluginParamError, match="take numbers"):
        bind(infos, {"output_gain": "loud"}, [], "amp", 48000, 10)
    curve = ControlCurve(target="output_gain", points=[(0.0, 0.0), (1.0, 5.0)])
    with pytest.raises(PluginParamError, match="curve"):
        bind(infos, {}, [curve], "amp", 48000, 10)
    b = bind(infos, {"component": "x", "output_gain": 1.5}, [], "amp", 48000, 10)
    assert b.values == {"7": 1.5}


def resolve_dummy():  # type: ignore[no-untyped-def]
    from musicascript.runtime.plugin.base import PluginSpec

    return PluginSpec(asset_id="au_x", format="au", name="Ex: Gain", component="Ex: Gain")


# ---------------------------------------------------------------- midi (internal only)
# ---------------------------------------------------------------- resolve
def test_resolve_picks_components_and_reports_choices(registry: dict[str, str]) -> None:
    spec = resolve_spec(registry["id"], "instrument")
    assert spec.format == "au" and spec.component == "Ex: Inst" and spec.path is None
    assert spec.au_description == tuple(
        int.from_bytes(s.encode(), "big") for s in ("aumu", "inst", "Exmp")
    )
    with pytest.raises(PluginUnavailableError, match="2 effect components"):
        resolve_spec(registry["id"], "effect")
    with pytest.raises(PluginUnavailableError, match="Effect components: Ex: Gain, Ex: Gain2"):
        resolve_spec(registry["id"], "effect", "Nope")
    with pytest.raises(PluginUnavailableError, match="unknown plugin asset id"):
        resolve_spec("au_doesnotexist", "effect")


def test_resolve_refuses_plugins_outside_roots(registry: dict[str, str]) -> None:
    (Path(registry["home"]) / "config.toml").write_text("")
    with pytest.raises(PluginUnavailableError, match="outside the allow-listed roots"):
        resolve_spec(registry["id"], "instrument")


# ---------------------------------------------------------------- render
def test_render_through_fake_plugins(registry: dict[str, str]) -> None:
    ir = _ir(registry["id"], inst_params={"level": 1.0}, fx_params={"output_gain": 2.0})
    res = render(ir, sr=22050, executor=FAKE)
    x = res.mix
    assert x.shape == (22050, 2) and np.all(np.isfinite(x))
    assert 20 * np.log10(np.max(np.abs(x))) <= -1.0 + 1e-9
    assert np.sqrt(np.mean(x**2)) > 1e-3
    rep = res.report
    assert rep["midi_used"] is True and rep["fallbacks"] == []
    kinds = [(p["device"], p["role"]) for p in rep["plugins"]]  # type: ignore[union-attr]
    assert kinds == [("keys", "instrument"), ("amp", "effect")]  # stem reuses the bus output
    inst = rep["plugins"][0]  # type: ignore[index]
    assert inst["microtonal_notes"] == 1 and inst["pitch_bend_range_semitones_assumed"] == 2.0
    assert np.allclose(res.stems["t1"], res.mix)
    # parameters reported by the plugin were recorded in the local registry only
    with assets.connect() as con:
        params = assets.get_asset(con, registry["id"])["parameters"]  # type: ignore[index]
    assert {(p["component"], p["key"]) for p in params} == {
        ("Ex: Inst", "level"),
        ("Ex: Gain", "output_gain"),
        ("Ex: Gain", "meter"),
    }


def test_effect_param_changes_output(registry: dict[str, str]) -> None:
    lo = render(_ir(registry["id"], fx_params={"output_gain": 0.25}), sr=22050, executor=FAKE)
    hi = render(_ir(registry["id"], fx_params={"output_gain": 0.5}), sr=22050, executor=FAKE)
    assert hi.report["pre_ceiling_peak_dbfs"] == pytest.approx(  # type: ignore[operator]
        lo.report["pre_ceiling_peak_dbfs"] + 20 * np.log10(2),
        abs=1e-6,  # type: ignore[operator]
    )


def test_continuous_automation_of_instrument_param(registry: dict[str, str]) -> None:
    events = [NoteEvent(start=0.0, dur=1.0, freq=440.0, velocity=1.0)]
    curve = ControlCurve(target="level", points=[(0.0, 0.0), (1.0, 1.0)])
    res = render(_ir(registry["id"], controls=[curve], events=events), sr=22050, executor=FAKE)
    assert res.report["plugins"][0]["automated"] == ["level"]  # type: ignore[index]
    x = res.mix[:, 0]
    first, last = np.abs(x[:2205]).max(), np.abs(x[-2205:]).max()
    assert last > 5 * first > 0


def test_report_and_errors_leak_no_paths(registry: dict[str, str]) -> None:
    res = render(_ir(registry["id"]), sr=22050, executor=FAKE)
    blob = json.dumps(res.report, default=str)
    assert registry["root"] not in blob and registry["home"] not in blob
    assert not ABS_PATH.search(blob)
    with assets.connect() as con:
        pub = json.dumps(assets.public_export(con))
    assert registry["root"] not in pub and "Output Gain" in pub
    with pytest.raises(RenderError) as ei:
        render(_ir(registry["id"], fx_params={"drive": 1.0}), sr=22050, executor=FAKE)
    assert "reported no parameter 'drive'" in str(ei.value)
    assert registry["root"] not in str(ei.value)


def test_unavailable_plugin_fails_loudly_by_default(registry: dict[str, str]) -> None:
    ex = InProcessExecutor(UnavailableBackend())
    with pytest.raises(RenderError, match="plugin instrument 'keys' unavailable.*authorization"):
        render(_ir(registry["id"]), sr=22050, executor=ex)


def test_unavailable_plugin_fallback_is_reported(registry: dict[str, str]) -> None:
    ex = InProcessExecutor(UnavailableBackend())
    res = render(_ir(registry["id"]), sr=22050, executor=ex, fallback="standalone")
    fbs = res.report["fallbacks"]
    assert [(f["device"], f["substitute"]) for f in fbs] == [  # type: ignore[union-attr]
        ("keys", "synth.sine"),
        ("amp", "bypass"),
    ]
    assert res.report["plugins"] == [] and res.report["midi_used"] is False
    assert np.sqrt(np.mean(res.mix**2)) > 1e-3


def test_invented_params_never_fall_back(registry: dict[str, str]) -> None:
    with pytest.raises(RenderError, match="reported no parameter"):
        render(_ir(registry["id"], inst_params={"cutoff": 1.0}), sr=22050, executor=FAKE,
               fallback="standalone")  # fmt: skip


def test_plugin_instrument_rejects_unpitched_events(registry: dict[str, str]) -> None:
    ir = _ir(registry["id"], events=[SynthEvent(start=0.0, dur=0.5)])
    with pytest.raises(RenderError, match="needs a pitch"):
        render(ir, sr=22050, executor=FAKE)


def test_limits_match_standalone(registry: dict[str, str]) -> None:
    with pytest.raises(RenderError, match="sample rate"):
        render(_ir(registry["id"]), sr=12345, executor=FAKE)
    with pytest.raises(RenderError, match="1- or 2-channel"):
        render(_ir(registry["id"], channels=4), sr=22050, executor=FAKE)
    mono = render(_ir(registry["id"], channels=1), sr=22050, executor=FAKE)
    assert mono.mix.shape == (22050, 1)


def test_standalone_still_refuses_plugin_devices(registry: dict[str, str]) -> None:
    with pytest.raises(RenderError, match="needs the plugin runtime"):
        standalone_render(_ir(registry["id"]), sr=22050)


# ---------------------------------------------------------------- isolation
TESTS = (str(Path(__file__).parent),)


def _job(registry: dict[str, str]) -> Job:
    spec = resolve_spec(registry["id"], "effect", "Gain")
    audio = np.full((100, 2), 0.25)
    return Job(spec, "effect", "amp", {"output_gain": 2.0}, [], 22050, 100, audio=audio)


def test_subprocess_executor_roundtrip(registry: dict[str, str]) -> None:
    res = SubprocessExecutor("_plugin_fakes:FakeBackend", TESTS).run(_job(registry), timeout=60)
    assert res.backend == "fake" and np.allclose(res.audio, 0.5)  # type: ignore[arg-type]


def test_subprocess_executor_kills_hanging_plugin(registry: dict[str, str]) -> None:
    t0 = time.monotonic()
    with pytest.raises(PluginTimeoutError, match="did not finish within"):
        SubprocessExecutor("_plugin_fakes:HangBackend", TESTS).run(_job(registry), timeout=3)
    assert time.monotonic() - t0 < 30


def test_subprocess_executor_reports_crash(registry: dict[str, str]) -> None:
    with pytest.raises(PluginUnavailableError, match="crashed"):
        SubprocessExecutor("_plugin_fakes:CrashBackend", TESTS).run(_job(registry), timeout=60)


def test_missing_host_backend_is_a_clear_error() -> None:
    with pytest.raises(PluginUnavailableError, match="not installed"):
        load_backend("musicascript_no_such_host:Backend")


def test_language_to_plugin_runtime(registry: dict[str, str]) -> None:
    from musicascript.lang.compiler import compile_source

    aid = registry["id"]
    src = f"""
piece "p" {{
  tempo 120
  length 1s
  instrument keys = plugin.{aid}(component: "Inst", level: 0.8)
  bus b = plugin.{aid}(component: "Gain", output_gain: 0.5)
  part m on keys -> b {{
    at 0b: seq [A4:1b, A4+50c:1b]
    level: curve(0s: 0.2, 1s: 1)
  }}
}}
"""
    ir, _ = compile_source(src)
    assert ir.instruments[0].kind == f"plugin.{aid}"
    res = render(ir, sr=22050, executor=FAKE)
    assert res.report["plugins"][0]["automated"] == ["level"]  # type: ignore[index]
    assert np.sqrt(np.mean(res.mix**2)) > 1e-3


def test_loud_plugin_output_hits_the_ceiling(registry: dict[str, str]) -> None:
    events = [NoteEvent(start=0.0, dur=0.9, freq=f, velocity=1.0) for f in (220.0, 330.0, 440.0)]
    ir = _ir(registry["id"], inst_params={"level": 1.0}, fx_params={"output_gain": 2.0},
             events=events)  # fmt: skip
    res = render(ir, sr=22050, executor=FAKE)
    assert res.report["safety_gain_db"] < 0  # type: ignore[operator]
    assert 20 * np.log10(np.max(np.abs(res.mix))) == pytest.approx(-1.0, abs=1e-6)


# ---------------------------------------------------------------- spatial (IR 0.3.0)
def _spatial_ir(asset: str, layout: str, controls: list[ControlCurve], bus: str | None) -> MusicIR:
    from musicascript.ir import speaker_layout

    base = _ir(asset)
    spk = speaker_layout(layout)
    data = base.model_dump()
    data["channels"] = len(spk.speakers)
    data["speakers"] = spk.model_dump()
    data["tracks"][0]["bus"] = bus
    data["tracks"][0]["controls"] = [c.model_dump() for c in controls]
    return MusicIR.model_validate(data)


def _const(target: str, v: float) -> ControlCurve:
    return ControlCurve(target=target, points=[(0.0, v)])


def test_plugin_distance_param_is_addressed_by_device_qualified_curve() -> None:
    """Plugin keys stay as #46 derived them ("Distance" -> `distance`); a track curve
    `distance` with device = the instrument is forwarded to the plugin, while the trajectory
    curve (device null) stays with the mixer."""
    from musicascript.runtime.plugin.base import ParamInfo

    assert unique_keys(["Distance", "Elevation", "Azimuth", "Level"]) == [
        "distance",
        "elevation",
        "azimuth_2",
        "level",
    ]
    infos = [ParamInfo("distance", "Distance", "9", 0.0, 1.0, 0.5)]
    as_param = ControlCurve(target="distance", points=[(0.0, 0.2), (1.0, 0.8)], device="keys")
    trajectory = ControlCurve(target="distance", points=[(0.0, 3.0)])
    b = bind(infos, {}, [trajectory, as_param], "keys", 22050, 22050)
    assert b.automated_keys == ["distance"]
    assert "9" in b.automation and b.automation["9"][0] == pytest.approx(0.2)


def test_plugin_track_routes_device_qualified_distance_to_plugin(
    registry: dict[str, str],
) -> None:
    ir = _ir(registry["id"], controls=[ControlCurve(target="distance", points=[(0.0, 0.5)],
                                                    device="keys")])  # fmt: skip
    # forwarded to the (fake) plugin, which reports no such parameter -> clear error
    with pytest.raises(RenderError, match="no parameter 'distance'"):
        render(ir, sr=22050, executor=FAKE)


def test_plugin_instrument_is_spatialized_on_a_layout(registry: dict[str, str]) -> None:
    """Plugin output is folded to mono and panned by VBAP + distance, like standalone."""
    near = render(
        _spatial_ir(registry["id"], "ring8", [_const("azimuth", 90.0)], None),
        sr=22050,
        executor=FAKE,
    )
    far = render(
        _spatial_ir(
            registry["id"], "ring8", [_const("azimuth", 90.0), _const("distance", 4.0)], None
        ),
        sr=22050,
        executor=FAKE,
    )
    assert near.mix.shape == (22050, 8)
    e = np.sum(near.mix**2, axis=0)
    assert e[2] / e.sum() > 0.999999  # 90 deg = speaker 2 of ring8
    ratio = np.sqrt(np.sum(far.mix**2) / np.sum(near.mix**2))
    assert abs(20 * np.log10(ratio) - (-12.0412)) < 0.001  # 1/r law: 4 m -> -12.04 dB
    assert near.report["speakers"]["layout"] == "ring8"  # type: ignore[index]
    # between speakers: constant-power pair, equal split at 22.5 deg
    mid = render(
        _spatial_ir(registry["id"], "ring8", [_const("azimuth", 22.5)], None),
        sr=22050,
        executor=FAKE,
    )
    em = np.sum(mid.mix**2, axis=0)
    assert abs(em[0] / em.sum() - 0.5) < 1e-9 and abs(em[1] / em.sum() - 0.5) < 1e-9
    assert abs(em.sum() / e.sum() - 1.0) < 1e-9


def test_plugin_stereo_layout_with_plugin_effect(registry: dict[str, str]) -> None:
    res = render(
        _spatial_ir(registry["id"], "stereo", [_const("azimuth", 30.0)], "b"),
        sr=22050,
        executor=FAKE,
    )
    assert res.mix.shape == (22050, 2)
    assert float(np.max(np.abs(res.mix[:, 0]))) > 0.05
    # only the reverb's (linear, per-channel) output could reach R; source is hard left
    assert float(np.max(np.abs(res.mix[:, 1]))) == 0.0


def test_plugin_effect_on_multichannel_layout_is_rejected(registry: dict[str, str]) -> None:
    with pytest.raises(RenderError, match="1- or 2-channel"):
        render(
            _spatial_ir(registry["id"], "ring8", [_const("azimuth", 0.0)], "b"),
            sr=22050,
            executor=FAKE,
        )

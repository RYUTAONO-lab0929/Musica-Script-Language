"""Spatial audio (MS-023, Music IR 0.3.0): speaker layouts, 2-D VBAP, distance, 8-ch WAV."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from musicascript.ir import (
    SCHEMA_VERSION,
    MigrationError,
    MusicIR,
    load_ir,
    migrate,
    speaker_layout,
)
from musicascript.ir.models import control_key, is_trajectory
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.runtime.standalone import renderer, spatial
from musicascript.runtime.standalone.renderer import export, render

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "ir"
SR = 22050
CEILING = 10 ** (-1 / 20)


def _compile(src: str) -> MusicIR:
    ir, diags = compile_source(src)
    assert not [d for d in diags if d.severity == "error"], diags
    return ir


def _sweep_ir(seconds: int = 8, extra: str = "") -> MusicIR:
    """A steady sine circling ring8 once: azimuth = 45 deg per second."""
    return _compile(
        f'piece "sweep" {{ length {seconds}s channels 8 speakers ring8 '
        "instrument s = synth.sine(attack: 1ms, release: 1ms) "
        f"part p on s {{ at 0s: tone {seconds}s at A4 vel 0.5 "
        f"azimuth: curve(0s: 0, {seconds}s: {45 * seconds}) {extra} }} }}"
    )


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x**2)))


# ------------------------------------------------------------------ VBAP gains
LAYOUTS = {
    "stereo": [30.0, -30.0],
    "ring8": [k * 45.0 for k in range(8)],
    "irregular5": [0.0, 30.0, 110.0, 250.0, 330.0],
}


@pytest.mark.parametrize("name", LAYOUTS)
def test_vbap_constant_power_and_pairwise(name: str) -> None:
    az = np.random.default_rng(1).uniform(-720, 720, 20000)
    g = spatial.vbap_2d_gains(LAYOUTS[name], az)
    power = np.sum(g**2, axis=1)
    assert np.max(np.abs(power - 1.0)) < 1e-12
    assert np.all(g >= -1e-15)
    assert np.all(np.sum(g > 1e-12, axis=1) <= 2), "at most one speaker pair is active"


@pytest.mark.parametrize("name", ["ring8", "irregular5"])
def test_vbap_gain_vector_points_at_source(name: str) -> None:
    """Pulkki's defining property: sum_i g_i l_i is parallel to the source direction p
    (all pairs of these layouts are < 180 deg apart)."""
    spk = np.radians(LAYOUTS[name])
    az = np.linspace(0, 360, 3601)
    g = spatial.vbap_2d_gains(LAYOUTS[name], az)
    vx, vy = g @ np.cos(spk), g @ np.sin(spk)
    err = np.degrees(np.angle(np.exp(1j * (np.arctan2(vy, vx) - np.radians(az)))))
    assert np.max(np.abs(err)) < 1e-9


def test_vbap_speaker_directions_and_midpoints() -> None:
    ring = LAYOUTS["ring8"]
    g = spatial.vbap_2d_gains(ring, np.array([k * 45.0 for k in range(8)]))
    np.testing.assert_allclose(g, np.eye(8), atol=1e-15)
    mid = spatial.vbap_2d_gains(ring, np.array([22.5, -22.5]))
    np.testing.assert_allclose(mid[0, :2], [2**-0.5, 2**-0.5], atol=1e-15)
    np.testing.assert_allclose(mid[1, [0, 7]], [2**-0.5, 2**-0.5], atol=1e-15)


def test_vbap_stereo_center_and_clamp_outside_the_pair() -> None:
    g = spatial.vbap_2d_gains(LAYOUTS["stereo"], np.array([0.0, 30.0, -30.0, 90.0, -90.0]))
    np.testing.assert_allclose(g[0], [2**-0.5, 2**-0.5], atol=1e-15)
    np.testing.assert_allclose(g[1:], [[1, 0], [0, 1], [1, 0], [0, 1]], atol=1e-15)


# ------------------------------------------------------------------ distance
def test_distance_gain_law() -> None:
    d = np.array([0.0, 0.5, 1.0, 2.0, 4.0, 10.0])
    np.testing.assert_allclose(spatial.distance_gain(d), [1, 1, 1, 0.5, 0.25, 0.1])


@pytest.mark.parametrize("dist", [0.5, 1.0, 2.0, 4.0, 8.0])
def test_rendered_distance_attenuation(dist: float) -> None:
    def level(d: float) -> float:
        ir = _compile(
            'piece "d" { length 1s channels 8 speakers ring8 '
            "instrument s = synth.sine(attack: 1ms, release: 1ms) "
            f"part p on s {{ at 0s: tone 1s at A4 vel 0.5 azimuth: 45 distance: {d} }} }}"
        )
        mix = render(ir, sr=SR, stems=False).mix
        return 20 * np.log10(_rms(mix[SR // 10 : -SR // 10, 1]))

    measured = level(dist) - level(1.0)
    expected = -20 * np.log10(max(dist, 1.0))  # -6.02 dB per doubling beyond 1 m
    assert abs(measured - expected) < 0.01, (dist, measured, expected)


def test_distance_curve_follows_inverse_law_over_time() -> None:
    ir = _sweep_ir(extra="distance: curve(0s: 1, 8s: 8) interp exp")
    mix = render(ir, sr=SR, stems=False).mix
    for t in (1.0, 2.0, 4.0, 6.0):
        w = mix[int((t - 0.05) * SR) : int((t + 0.05) * SR)]
        total = 10 * np.log10(np.mean(np.sum(w**2, axis=1)))
        if t == 1.0:
            ref, ref_d = total, 8 ** (1 / 8)
        else:
            d = 8 ** (t / 8)
            assert abs((total - ref) - (-20 * np.log10(d / ref_d))) < 0.05


# ------------------------------------------------------------------ 8-ch trajectory
def test_eight_channel_energy_follows_rotating_trajectory() -> None:
    """Measured: per-channel energy of a 0 -> 360 deg sweep over ring8."""
    ir = _sweep_ir()
    mix = render(ir, sr=SR, stems=False).mix
    assert mix.shape == (8 * SR, 8)
    spk = np.radians(LAYOUTS["ring8"])
    # 1) at t = k s the source sits on speaker k: that channel holds > 99 % of the energy
    for k in range(1, 8):
        w = mix[int((k - 0.02) * SR) : int((k + 0.02) * SR)]
        e = np.sum(w**2, axis=0)
        assert int(np.argmax(e)) == k
        assert e[k] / e.sum() > 0.99, (k, e / e.sum())
    # 2) halfway between speakers k and k+1 the pair shares the energy equally
    for k in range(7):
        w = mix[int((k + 0.5 - 0.02) * SR) : int((k + 0.5 + 0.02) * SR)]
        e = np.sum(w**2, axis=0)
        assert e[k] / e.sum() > 0.49 and e[k + 1] / e.sum() > 0.49
        assert abs(10 * np.log10(e[k] / e[k + 1])) < 0.2
    # 3) direction of the amplitude vector sum_i rms_i l_i tracks the trajectory
    errs, powers = [], []
    hop = SR // 20
    for s in range(SR // 10, 8 * SR - SR // 10, hop):
        w = mix[s : s + hop]
        a = np.sqrt(np.mean(w**2, axis=0))
        est = np.degrees(np.arctan2(a @ np.sin(spk), a @ np.cos(spk)))
        want = 45.0 * (s + hop / 2) / SR
        errs.append(abs((est - want + 180) % 360 - 180))
        powers.append(np.sum(a**2))
    assert max(errs) < 2.0, max(errs)
    # 4) constant power: total level does not move while the source rotates
    lv = 10 * np.log10(np.array(powers))
    assert np.ptp(lv) < 0.1, np.ptp(lv)


def test_stereo_layout_azimuth() -> None:
    ir = _compile(
        'piece "st" { length 1s speakers stereo instrument s = synth.sine(attack: 1ms, release: 1ms) '
        "part l on s { at 0s: tone 0.4s at A4 azimuth: 30 } "
        "part r on s { at 0.5s: tone 0.4s at A4 azimuth: -90 } }"
    )
    mix = render(ir, sr=SR, stems=False).mix
    first, second = mix[: int(0.45 * SR)], mix[int(0.5 * SR) :]
    assert np.max(np.abs(first[:, 1])) == 0.0 and np.max(np.abs(first[:, 0])) > 0.1
    assert np.max(np.abs(second[:, 0])) == 0.0 and np.max(np.abs(second[:, 1])) > 0.1


# ------------------------------------------------------------------ WAV export, safety
def test_eight_channel_wav_export_and_readback(tmp_path: Path) -> None:
    ir = load_ir((FIXTURES / "spatial_ring.json").read_text(encoding="utf-8"))
    res = render(ir, sr=SR)
    out = tmp_path / "ring.wav"
    written = export(res, out, stems_dir=tmp_path / "stems")
    info = sf.info(str(out))
    assert info.channels == 8 and info.samplerate == SR and info.subtype == "PCM_24"
    assert info.frames == res.mix.shape[0]
    back, sr = sf.read(str(out), dtype="float64", always_2d=True)
    assert sr == SR and back.shape == res.mix.shape
    assert np.max(np.abs(back - res.mix)) <= 2.0**-23  # 24-bit quantisation
    assert float(np.max(np.abs(back))) <= CEILING + 2.0**-23
    for p in written[1:]:
        assert sf.info(str(p)).channels == 8
    assert res.report["speakers"] == {
        "layout": "ring8",
        "azimuths_deg": LAYOUTS["ring8"],
        "panning": "vbap-2d-pairwise-constant-power",
        "distance_law": "inverse-distance, unity within 1 m",
        "elevation_ignored_tracks": ["orbit"],
    }


def test_loud_spatial_mix_respects_ceiling() -> None:
    parts = " ".join(
        f"part p{i} on s {{ at 0s: tone 1s at A4 vel 1 azimuth: {i * 45} gain: 12dB }}"
        for i in range(8)
    )
    ir = _compile(
        f'piece "loud" {{ length 1s channels 8 speakers ring8 instrument s = synth.sine() {parts} }}'
    )
    res = render(ir, sr=SR)
    assert float(np.max(np.abs(res.mix))) <= CEILING + 1e-12
    assert res.report["safety_gain_db"] < 0


# ------------------------------------------------------------------ legacy behaviour
def test_documents_without_layout_never_use_the_spatial_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No speaker layout -> legacy stereo pan / equal-ring panning, untouched (the render
    hashes of all fixtures were also compared against main before this change)."""

    def boom(*a: Any, **k: Any) -> None:
        raise AssertionError("spatial path used for a document without speakers")

    monkeypatch.setattr(spatial, "spatialize", boom)
    for name in ("hello", "azimuth_8ch", "param_control"):
        ir = load_ir((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
        assert ir.speakers is None
        res = render(ir, sr=SR, stems=False)
        assert res.report["speakers"] is None


def test_stereo_pan_law_unchanged() -> None:
    ir = _compile(
        'piece "p" { length 1s instrument s = synth.sine(attack: 1ms, release: 1ms) '
        "part p on s { at 0s: tone 1s at A4 vel 0.5 pan: 0.5 } }"
    )
    mono = _compile(
        'piece "p" { length 1s channels 1 instrument s = synth.sine(attack: 1ms, release: 1ms) '
        "part p on s { at 0s: tone 1s at A4 vel 0.5 } }"
    )
    st, m = render(ir, sr=SR).mix, render(mono, sr=SR).mix[:, 0]
    theta = 1.5 * np.pi / 4  # legacy constant-power pan law: (pan + 1) * pi / 4
    np.testing.assert_array_equal(st[:, 0], m * np.cos(theta))
    np.testing.assert_array_equal(st[:, 1], m * np.sin(theta))


# ------------------------------------------------------------------ IR validation, migration
def _spatial_doc() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / "spatial_ring.json").read_text("utf-8"))
    return data


def test_spatial_fixture_loads_and_round_trips() -> None:
    data = _spatial_doc()
    assert data["schema_version"] == "0.3.0"  # frozen 0.3.0 document
    ir = load_ir(json.dumps(data))
    assert ir.schema_version == SCHEMA_VERSION
    assert ir.speakers == speaker_layout("ring8")
    assert {c.target for c in ir.tracks[0].controls} == {"azimuth", "distance", "elevation"}
    assert ir.form == []
    out = json.loads(ir.to_json())
    assert out == json.loads(MusicIR.model_validate(migrate(data)).to_json())


def test_migrate_020_to_030() -> None:
    data = json.loads((FIXTURES / "param_control.json").read_text("utf-8"))
    assert data["schema_version"] == "0.2.0"
    out = migrate(data)
    assert out["schema_version"] == SCHEMA_VERSION
    assert {k: v for k, v in out.items() if k != "schema_version"} == {
        k: v for k, v in data.items() if k != "schema_version"
    }
    assert MusicIR.model_validate(out).speakers is None


@pytest.mark.parametrize("version", ["0.1.0", "0.2.0"])
def test_migration_qualifies_old_elevation_distance_controls(version: str) -> None:
    """Before 0.3.0 a track control `distance`/`elevation` could only be an instrument
    parameter (e.g. a plugin parameter keyed `distance`): it is migrated losslessly to the
    device-qualified form, which 0.3.0 still reads as that parameter."""
    hello = json.loads((FIXTURES / "hello.json").read_text("utf-8"))
    hello["schema_version"] = version
    with_layout = {**hello, "speakers": {"name": "ring8", "speakers": []}}
    with pytest.raises(MigrationError, match="0.2.0 has no MusicIR.speakers"):
        migrate(with_layout)
    d = json.loads(json.dumps(hello))
    inst = d["tracks"][0]["instrument"]
    d["tracks"][0]["controls"] += [
        {"target": "distance", "points": [[0, 0.3]]},
        {"target": "elevation", "points": [[0, 0.7]]},
    ]
    out = migrate(d)
    added = out["tracks"][0]["controls"][-2:]
    assert [(c["target"], c["device"]) for c in added] == [
        ("distance", inst),
        ("elevation", inst),
    ]
    ir = MusicIR.model_validate(out)  # valid without a layout: not a trajectory
    assert ir.speakers is None
    assert not any(is_trajectory(c) for t in ir.tracks for c in t.controls)
    assert all("device" not in c for c in d["tracks"][0]["controls"][-2:]), (
        "migrate must not mutate its input"
    )


def test_trajectory_and_instrument_param_of_the_same_name_coexist() -> None:
    d = _spatial_doc()
    d["tracks"][0]["controls"].append(
        {"target": "distance", "points": [[0, 5]], "device": d["tracks"][0]["instrument"]}
    )
    ir = load_ir(json.dumps(d))
    keys = [control_key(c) for c in ir.tracks[0].controls]
    assert (None, "distance") in keys and ("drone", "distance") in keys
    # the instrument-param curve does not move the source: render equals the original
    base = render(load_ir(json.dumps(_spatial_doc())), sr=SR, stems=False).mix
    np.testing.assert_array_equal(render(ir, sr=SR, stems=False).mix, base)
    dup = _spatial_doc()
    dup["tracks"][0]["controls"].append({"target": "distance", "points": [[0, 2]]})
    with pytest.raises(ValueError, match="duplicate"):
        load_ir(json.dumps(dup))


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d.update(channels=2), "number of speakers must equal 'channels'"),
        (lambda d: d.update(speakers=None), "needs a speaker layout"),
        (
            lambda d: d["tracks"][0]["controls"].append({"target": "pan", "points": [[0, 0]]}),
            "'pan' is not used",
        ),
        (
            lambda d: d["tracks"][1]["controls"][1].update(points=[[0, -1]]),
            "distance values must be in",
        ),
        (
            lambda d: d["tracks"][0]["controls"][2].update(points=[[0, 91]]),
            "elevation values must be in",
        ),
        (
            lambda d: d["speakers"]["speakers"][1].update(azimuth=360),
            "share a direction",
        ),
        (lambda d: d["speakers"].update(speakers=[{"azimuth": 0}]), "at least 2"),
    ],
)
def test_ir_rejects_invalid_spatial_data(mutate: Any, match: str) -> None:
    d = _spatial_doc()
    assert [c["target"] for c in d["tracks"][0]["controls"]] == [
        "azimuth",
        "distance",
        "elevation",
    ]
    assert [c["target"] for c in d["tracks"][1]["controls"]] == ["azimuth", "distance"]
    mutate(d)
    with pytest.raises(ValueError, match=match):
        load_ir(json.dumps(d))


def test_speaker_presets() -> None:
    assert [s.azimuth for s in speaker_layout("stereo").speakers] == [30.0, -30.0]
    assert [s.azimuth for s in speaker_layout("ring8").speakers] == LAYOUTS["ring8"]
    with pytest.raises(ValueError, match="unknown speaker layout"):
        speaker_layout("dome")


# ------------------------------------------------------------------ language
_HEAD = 'piece "x" {\n'
_PART = "  instrument s = synth.sine()\n  part p on s {\n    at 0s: tone 1s\n"


@pytest.mark.parametrize(
    ("decls", "controls", "code", "line", "col"),
    [
        ("  speakers ring8\n", "", "MS205", 2, 3),
        ("  channels 8\n  speakers cube\n", "", "MS205", 3, 3),
        ("  channels 8\n", "    distance: 2\n", "MS206", 6, 5),
        ("  channels 8\n", "    elevation: 10\n", "MS206", 6, 5),
        ("  speakers stereo\n", "    pan: 0.3\n", "MS206", 6, 5),
        ("  channels 8\n  speakers ring8\n", "    elevation: 120\n", "MS284", 7, 5),
        ("  channels 8\n  speakers ring8\n", "    q.cutoff: 100hz\n", "MS280", 7, 5),
    ],
)
def test_language_spatial_errors_at_their_own_span(
    decls: str, controls: str, code: str, line: int, col: int
) -> None:
    src = _HEAD + decls + _PART + controls + "  }\n}\n"
    with pytest.raises(MusicaError) as e:
        compile_source(src)
    hits = [d for d in e.value.diagnostics if d.code == code]
    assert hits, e.value.diagnostics
    assert (hits[0].line, hits[0].column) == (line, col), (hits[0], src)


def test_language_messages_and_elevation_warning() -> None:
    with pytest.raises(MusicaError, match="'distance' needs a speaker layout"):
        compile_source(_HEAD + _PART + "    distance: 2\n  }\n}\n")
    _ir, diags = compile_source(
        _HEAD + "  channels 8\n  speakers ring8\n" + _PART + "    elevation: 20\n  }\n}\n"
    )
    warn = [d for d in diags if d.code == "MS207"]
    assert len(warn) == 1 and warn[0].severity == "warning" and warn[0].line == 7
    assert "horizontal" in warn[0].message
    _ir2, diags2 = compile_source(
        _HEAD + "  channels 8\n  speakers ring8\n" + _PART + "    distance: 3\n  }\n}\n"
    )
    assert not [d for d in diags2 if d.code == "MS207"]


def test_language_device_qualified_instrument_param() -> None:
    """`<instrument>.<param>` is the instrument parameter, never the trajectory; it is how a
    plugin parameter keyed `distance` / `elevation` is addressed."""
    ir, diags = compile_source(
        'piece "x" { instrument k = plugin.someid() '
        "part p on k { at 0s: seq [C4:1s] k.distance: curve(0s: 0.2, 1s: 0.8) "
        "k.elevation: 0.5 } }"
    )
    assert not [d for d in diags if d.severity == "error"]
    assert ir.speakers is None
    cs = ir.tracks[0].controls
    assert [(c.target, c.device) for c in cs] == [("distance", "k"), ("elevation", "k")]
    assert not any(is_trajectory(c) for c in cs)
    with pytest.raises(MusicaError, match="plugin parameter"):
        compile_source(
            'piece "x" { instrument k = plugin.someid() part p on k { at 0s: seq [C4:1s] distance: 2 } }'
        )
    # both forms on one part with a layout: the trajectory and the plugin parameter
    ir2, _ = compile_source(
        'piece "x" { channels 8 speakers ring8 instrument k = plugin.someid() '
        "part p on k { at 0s: seq [C4:1s] distance: 2 k.distance: 0.4 } }"
    )
    assert [(c.target, c.device) for c in ir2.tracks[0].controls] == [
        ("distance", None),
        ("distance", "k"),
    ]


def test_example_compiles_to_fixture_content() -> None:
    ir = _compile((ROOT / "examples" / "spatial_ring.msc").read_text("utf-8"))
    fixture = load_ir((FIXTURES / "spatial_ring.json").read_text("utf-8"))
    assert ir.speakers == fixture.speakers
    assert ir.tracks == fixture.tracks
    assert renderer.render(ir, sr=SR, stems=False).mix.shape[1] == 8


# ------------------------------------------------------------------ gaps >= 180 deg
@pytest.mark.parametrize("name", ["stereo", "irregular5"])
def test_moving_source_crosses_large_gaps_without_a_gain_jump(name: str) -> None:
    """A source sweeping 0 -> 360 deg in 8 s (22050 Hz) never steps a speaker gain by more
    than ~1e-4 per sample, also through the >= 180 deg gap behind a stereo pair (where a
    hard switch would step by 1.0)."""
    az = np.linspace(0.0, 360.0, 8 * SR, endpoint=False)
    g = spatial.vbap_2d_gains(LAYOUTS[name], az)
    step = float(np.max(np.abs(np.diff(g, axis=0))))
    assert step < 2e-4, step
    assert np.max(np.abs(np.sum(g**2, axis=1) - 1.0)) < 1e-12


def test_gap_crossfade_shape_behind_stereo() -> None:
    g = spatial.vbap_2d_gains(LAYOUTS["stereo"], np.array([90.0, 164.0, 180.0, 196.0, 270.0]))
    np.testing.assert_allclose(g[0], [1, 0], atol=1e-15)  # still hard left at 90 deg
    np.testing.assert_allclose(g[1], [1, 0], atol=1e-15)  # crossfade starts at 165 deg
    np.testing.assert_allclose(g[2], [2**-0.5, 2**-0.5], atol=1e-15)  # middle of the gap
    np.testing.assert_allclose(g[3], [0, 1], atol=1e-15)  # ends at 195 deg
    np.testing.assert_allclose(g[4], [0, 1], atol=1e-15)
    assert spatial.GAP_CROSSFADE_DEG == 30.0


def test_rendered_stereo_sweep_has_no_click() -> None:
    ir = _compile(
        'piece "s" { length 8s speakers stereo '
        "instrument s = synth.sine(attack: 1ms, release: 1ms) "
        "part p on s { at 0s: tone 8s at 110hz vel 0.5 azimuth: curve(0s: 0, 8s: 360) } }"
    )
    mix = render(ir, sr=SR, stems=False).mix
    body = mix[SR // 10 : -SR // 10]
    # a 110 Hz sine of peak a changes by at most a * 2 pi 110 / SR per sample
    bound = float(np.max(np.abs(body))) * 2 * np.pi * 110 / SR
    assert float(np.max(np.abs(np.diff(body, axis=0)))) < 1.05 * bound


# ------------------------------------------------------------------ golden (bit identity)
def test_legacy_eight_channel_ring_is_pinned() -> None:
    """Without a layout, >2-channel pieces keep the v0.1 equal-ring sin/cos crossfade:
    recompute it independently from the mono track signal and require exact equality."""
    ir8 = load_ir((FIXTURES / "azimuth_8ch.json").read_text("utf-8"))
    ir1 = ir8.model_copy(update={"channels": 1})
    n = int(np.ceil(ir8.duration * SR))
    tr = ir8.tracks[0]
    got = renderer._render_track(ir8, tr, SR, n, None)
    mono = renderer._render_track(ir1, tr, SR, n, None)[:, 0]
    az = renderer.curve_values(next(c for c in tr.controls if c.target == "azimuth"), n, SR)
    pos = (az % 360.0) / 360.0 * 8
    lo = np.floor(pos).astype(int) % 8
    frac = pos - np.floor(pos)
    want = np.zeros((n, 8))
    rows = np.arange(n)
    want[rows, lo] += mono * np.cos(frac * np.pi / 2)
    want[rows, (lo + 1) % 8] += mono * np.sin(frac * np.pi / 2)
    np.testing.assert_array_equal(got, want)


# A sha256 golden of the full render is not portable: CI (Linux x86-64) and macOS arm64
# differ in the last bits of numpy's transcendental functions, so main and this branch
# were compared per platform outside the test suite (see the PR). The pinned tests here
# recompute the legacy panning independently and require exact equality instead.
def test_legacy_stereo_pan_is_pinned_on_a_fixture() -> None:
    """Without a layout, stereo tracks keep the v0.1 constant-power pan law, bit for bit:
    recompute it from the mono track signal of the `hello` fixture (two tracks, pan curves,
    a gain curve)."""
    ir2 = load_ir((FIXTURES / "hello.json").read_text("utf-8"))
    assert ir2.channels == 2 and ir2.speakers is None
    ir1 = ir2.model_copy(update={"channels": 1})
    n = int(np.ceil(ir2.duration * SR))
    for tr in ir2.tracks:
        got = renderer._render_track(ir2, tr, SR, n, None)
        mono = renderer._render_track(ir1, tr, SR, n, None)[:, 0]
        pan_c = next((c for c in tr.controls if c.target == "pan"), None)
        pan = renderer.curve_values(pan_c, n, SR) if pan_c else np.zeros(n)
        theta = (np.clip(pan, -1, 1) + 1) * np.pi / 4
        np.testing.assert_array_equal(got[:, 0], mono * np.cos(theta))
        np.testing.assert_array_equal(got[:, 1], mono * np.sin(theta))


def test_multichannel_plugin_bus_effect_is_a_compile_error() -> None:
    src = (
        'piece "x" {\n  channels 8\n  speakers ring8\n  instrument s = synth.sine()\n'
        '  bus b = fx.reverb() | plugin.someid(component: "Verb")\n'
        "  part p on s -> b {\n    at 0s: tone 1s\n  }\n}\n"
    )
    with pytest.raises(MusicaError) as e:
        compile_source(src)
    hits = [d for d in e.value.diagnostics if d.code == "MS208"]
    assert hits and hits[0].line == 5 and "1- or 2-channel" in hits[0].message
    ok, _ = compile_source(src.replace("channels 8\n  speakers ring8", "speakers stereo"))
    assert ok.channels == 2


def test_plugin_effect_keys_keep_plain_spatial_names() -> None:
    """Plugin parameter keys are derived the same way for instruments and effects, and
    `distance` / `elevation` are not reserved: an effect's "Distance" stays `distance`, so
    #46-era bus controls (`Bus.controls`, device = effect id) keep binding."""
    from musicascript.ir.models import ControlCurve
    from musicascript.runtime.plugin.base import ParamInfo
    from musicascript.runtime.plugin.params import bind, unique_keys

    assert unique_keys(["Distance", "Elevation", "Mix"]) == ["distance", "elevation", "mix"]
    infos = [ParamInfo("distance", "Distance", "3", 0.0, 1.0, 0.5)]
    c = ControlCurve(target="distance", points=[(0.0, 0.25)], device="verb")
    b = bind(infos, {"distance": 0.5}, [c], "verb", SR, SR)
    assert b.values["3"] == 0.5 and b.automated_keys == ["distance"]


# ------------------------------------------------------------------ #57 follow-ups
@pytest.mark.parametrize("param", ["gain", "pan", "azimuth"])
@pytest.mark.parametrize("layout", ["", "channels 8 speakers ring8 "])
def test_dotted_mixer_control_is_rejected(param: str, layout: str) -> None:
    """`<instrument>.gain|pan|azimuth` would compile to a device-qualified mixer control that
    the layout path ignores and that skips the `pan`-with-speakers check: reject it."""
    with pytest.raises(MusicaError) as e:
        compile_source(
            f'piece "x" {{ {layout}instrument k = plugin.someid() '
            f"part p on k {{ at 0s: seq [C4:1s] k.{param}: 0.5 }} }}"
        )
    hits = [d for d in e.value.diagnostics if d.code == "MS280"]
    assert len(hits) == 1, e.value.diagnostics
    assert f"'k.{param}'" in hits[0].message and "mixer control" in hits[0].message
    assert hits[0].hint is not None
    assert f"bare '{param}'" in hits[0].hint and f"'k.{param}_2'" in hits[0].hint
    # the suffixed plugin key stays addressable in the dotted form
    ir, _ = compile_source(
        f'piece "x" {{ {layout}instrument k = plugin.someid() '
        f"part p on k {{ at 0s: seq [C4:1s] k.{param}_2: 0.5 }} }}"
    )
    assert [(c.target, c.device) for c in ir.tracks[0].controls] == [(f"{param}_2", "k")]


def test_dotted_mixer_control_on_builtin_instrument_has_no_plugin_hint() -> None:
    with pytest.raises(MusicaError) as e:
        compile_source(_HEAD + _PART + "    s.gain: -3dB\n  }\n}\n")
    hits = [d for d in e.value.diagnostics if d.code == "MS280"]
    assert len(hits) == 1 and (hits[0].line, hits[0].column) == (5, 5)
    assert hits[0].hint == "write a bare 'gain'"
    # the bare form is still the track gain
    ir = _compile(_HEAD + _PART + "    gain: -3dB\n  }\n}\n")
    assert [(c.target, c.device) for c in ir.tracks[0].controls] == [("gain", None)]


# ------------------------------------------------------------------ #115
def test_compiler_reserved_keys_match_the_plugin_runtime() -> None:
    """lang never imports the runtime, so the compiler keeps copies of the reserved keys."""
    from musicascript.lang import compiler
    from musicascript.runtime.plugin.params import MIXER_TARGETS, RESERVED_KEYS

    assert compiler._MIXER_CONTROLS == MIXER_TARGETS
    assert compiler._PLUGIN_HOST_PARAMS == RESERVED_KEYS


def _plugin_piece(control: str, layout: str = "") -> str:
    return (
        f'piece "x" {{ {layout}instrument k = plugin.someid(component: "Synth") '
        f"part p on k {{ at 0s: seq [C4:1s] {control} }} }}"
    )


@pytest.mark.parametrize("dotted", [True, False])
@pytest.mark.parametrize("layout", ["", "channels 8 speakers ring8 "])
def test_reserved_component_key_is_rejected_on_plugin_instruments(
    dotted: bool, layout: str
) -> None:
    """`component` picks the AU component / VST3 sub-plugin; as a control it used to compile
    to a `component` curve that failed only at render time."""
    target = "k.component" if dotted else "component"
    with pytest.raises(MusicaError) as e:
        compile_source(_plugin_piece(f"{target}: 0.5", layout))
    hits = [d for d in e.value.diagnostics if d.code == "MS280"]
    assert len(hits) == 1, e.value.diagnostics
    assert f"'{target}'" in hits[0].message and "plugin host setting" in hits[0].message
    assert hits[0].hint is not None and "'k.component_2'" in hits[0].hint
    # the declaration parameter itself is still accepted, and so is the suffixed key
    ir, _ = compile_source(_plugin_piece("k.component_2: 0.5", layout))
    assert [(c.target, c.device) for c in ir.tracks[0].controls] == [("component_2", "k")]


@pytest.mark.parametrize("key", ["gain", "pan", "azimuth", "component"])
def test_every_reserved_key_is_rejected_as_a_qualified_plugin_control(key: str) -> None:
    from musicascript.runtime.plugin.params import MIXER_TARGETS, RESERVED_KEYS

    assert key in MIXER_TARGETS | RESERVED_KEYS
    with pytest.raises(MusicaError) as e:
        compile_source(_plugin_piece(f"k.{key}: 0.5"))
    hits = [d for d in e.value.diagnostics if d.code == "MS280"]
    assert len(hits) == 1, e.value.diagnostics
    assert hits[0].hint is not None
    # the suffix is order-dependent: the hint says "usually" and points to the exact key list
    assert "usually" in hits[0].hint
    # the CLI defaults to `--role effect`: the hint names the instrument role and the asset
    assert "`musica plugins params someid --role instrument [--component <name>]`" in hits[0].hint


def test_suffix_of_a_reserved_key_depends_on_report_order() -> None:
    """What the MS280 hint's "usually gain_2" refers to."""
    from musicascript.runtime.plugin.params import unique_keys

    assert unique_keys(["Gain", "Mix"]) == ["gain_2", "mix"]
    assert unique_keys(["Gain 2", "Gain"]) == ["gain_2", "gain_3"]
    assert unique_keys(["Component"]) == ["component_2"]


def test_component_is_not_reserved_on_builtin_instruments() -> None:
    """Built-in instruments have no `component`: the generic MS280, no plugin hint."""
    with pytest.raises(MusicaError) as e:
        compile_source(_HEAD + _PART + "    s.component: 0.5\n  }\n}\n")
    hits = [d for d in e.value.diagnostics if d.code == "MS280"]
    assert len(hits) == 1 and "no numeric parameter" in hits[0].message


def test_speaker_report_lists_only_the_elevation_trajectory() -> None:
    """A device-qualified `elevation` is a plugin parameter, not the (ignored) trajectory."""
    ir = _compile(
        'piece "x" { channels 8 speakers ring8 instrument k = plugin.someid() '
        "instrument s = synth.sine() "
        "part plug on k { at 0s: seq [C4:1s] k.elevation: 0.5 } "
        "part traj on s { at 0s: tone 1s elevation: 20 } }"
    )
    by_track = {
        tr.id: [(c.target, c.device) for c in tr.controls if c.target == "elevation"]
        for tr in ir.tracks
    }
    plug = next(t for t, cs in by_track.items() if cs == [("elevation", "k")])
    traj = next(t for t, cs in by_track.items() if cs == [("elevation", None)])
    report = renderer.speaker_report(ir)
    assert report is not None
    assert report["elevation_ignored_tracks"] == [traj]
    assert plug != traj


def test_legacy_stereo_granular_direct_path_is_pinned() -> None:
    """Without a layout, granular stereo voices bypass the pan law and are added to the two
    channels with the track gain only (v0.1). Recompute that sum independently, voice by
    voice, and require exact equality (halving or panning `stereo_direct` fails here)."""
    ir = _compile(
        'piece "g" { length 1s meta { seed: 3 } '
        "instrument g = synth.granular(grain: 30ms, density: 40, jitter: 0.2, spread: 0.9, "
        "attack: 5ms, release: 50ms) "
        "part p on g { at 0s: seq [220hz:0.4s, 330hz:0.4s] "
        "pan: curve(0s: -0.8, 1s: 0.8) gain: curve(0s: -6dB, 1s: 0dB) } }"
    )
    assert ir.channels == 2 and ir.speakers is None
    n = int(np.ceil(ir.duration * SR))
    tr = ir.tracks[0]
    dev = ir.instruments[0]
    got = renderer._render_track(ir, tr, SR, n, None)
    rng = np.random.default_rng(renderer._seed(ir.seed, tr.id))
    direct = np.zeros((n, 2))
    for ev in tr.events:
        s = int(ev.start * SR)
        v = renderer._voice(
            dev, ev.freq, ev.dur, ev.velocity, SR, rng, None, max_len=n - s, mods={}, start=s
        )
        assert v.ndim == 2 and not np.array_equal(v[:, 0], v[:, 1])  # really stereo
        direct[s : s + len(v)] += v
    gain_c = next(c for c in tr.controls if c.target == "gain")
    gain = 10 ** (renderer.curve_values(gain_c, n, SR) / 20)
    assert np.any(direct)
    np.testing.assert_array_equal(got, direct * gain[:, None])


@pytest.mark.parametrize("channels", [3, 4, 8])
def test_ms208_applies_without_a_speaker_layout(channels: int) -> None:
    """MS208 is a compile-time change for any >2-channel piece with a plugin bus effect, not
    only for pieces with `speakers` (see ADR-0005)."""
    src = (
        f'piece "x" {{\n  channels {channels}\n  instrument s = synth.sine()\n'
        '  bus b = plugin.someid(component: "Verb")\n'
        "  part p on s -> b {\n    at 0s: tone 1s\n  }\n}\n"
    )
    with pytest.raises(MusicaError) as e:
        compile_source(src)
    hits = [d for d in e.value.diagnostics if d.code == "MS208"]
    assert hits and hits[0].line == 4 and f"has {channels}" in hits[0].message
    for ok_channels in (1, 2):
        ir, _ = compile_source(src.replace(f"channels {channels}", f"channels {ok_channels}"))
        assert ir.channels == ok_channels and ir.speakers is None

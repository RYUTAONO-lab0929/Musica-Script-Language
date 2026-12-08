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


def test_spatial_fixture_is_current_and_round_trips() -> None:
    data = _spatial_doc()
    assert data["schema_version"] == SCHEMA_VERSION == "0.3.0"
    ir = load_ir(json.dumps(data))
    assert ir.speakers == speaker_layout("ring8")
    assert {c.target for c in ir.tracks[0].controls} == {"azimuth", "distance", "elevation"}
    assert json.loads(ir.to_json()) == data


def test_migrate_020_to_030() -> None:
    data = json.loads((FIXTURES / "param_control.json").read_text("utf-8"))
    assert data["schema_version"] == "0.2.0"
    out = migrate(data)
    assert out["schema_version"] == "0.3.0"
    assert {k: v for k, v in out.items() if k != "schema_version"} == {
        k: v for k, v in data.items() if k != "schema_version"
    }
    assert MusicIR.model_validate(out).speakers is None


@pytest.mark.parametrize("version", ["0.1.0", "0.2.0"])
def test_migration_rejects_old_documents_using_spatial_names(version: str) -> None:
    hello = json.loads((FIXTURES / "hello.json").read_text("utf-8"))
    hello["schema_version"] = version
    with_layout = {**hello, "speakers": {"name": "ring8", "speakers": []}}
    with pytest.raises(MigrationError, match="0.2.0 has no MusicIR.speakers"):
        migrate(with_layout)
    for target in ("distance", "elevation"):
        d = json.loads(json.dumps(hello))
        d["tracks"][0]["controls"].append({"target": target, "points": [[0, 1]]})
        with pytest.raises(MigrationError, match="reserved for spatial"):
            migrate(d)


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d.update(channels=2), "has 8 speakers but channels is 2"),
        (lambda d: d.update(speakers=None), "need a speaker layout"),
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
@pytest.mark.parametrize(
    ("src", "code"),
    [
        (
            'piece "x" { speakers ring8 instrument s = synth.sine() '
            "part p on s { at 0s: tone 1s } }",
            "MS205",
        ),
        (
            'piece "x" { channels 8 speakers cube instrument s = synth.sine() '
            "part p on s { at 0s: tone 1s } }",
            "MS205",
        ),
        (
            'piece "x" { channels 8 instrument s = synth.sine() '
            "part p on s { at 0s: tone 1s distance: 2 } }",
            "MS206",
        ),
        (
            'piece "x" { speakers stereo instrument s = synth.sine() '
            "part p on s { at 0s: tone 1s pan: 0.3 } }",
            "MS206",
        ),
        (
            'piece "x" { channels 8 speakers ring8 instrument s = synth.sine() '
            "part p on s { at 0s: tone 1s elevation: 120 } }",
            "MS2",
        ),
    ],
)
def test_language_spatial_errors(src: str, code: str) -> None:
    with pytest.raises(MusicaError) as e:
        compile_source(src)
    assert any(d.code.startswith(code) for d in e.value.diagnostics)


def test_example_compiles_to_fixture_content() -> None:
    ir = _compile((ROOT / "examples" / "spatial_ring.msc").read_text("utf-8"))
    fixture = load_ir((FIXTURES / "spatial_ring.json").read_text("utf-8"))
    assert ir.speakers == fixture.speakers
    assert ir.tracks == fixture.tracks
    assert renderer.render(ir, sr=SR, stems=False).mix.shape[1] == 8

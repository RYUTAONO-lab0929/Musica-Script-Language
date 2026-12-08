"""Sample analysis + descriptor search (MS-041). Synthetic signals in temp dirs only."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import butter, sosfilt

from musicascript import assets
from musicascript.assets import analysis
from musicascript.assets.search import VOCABULARY, Rule, parse_query
from musicascript.cli import main

SR = 44100
BELL_RATIOS = (1.0, 2.756, 5.404, 8.933, 13.34)  # free-bar-like, off the harmonic series


def _t(sec: float) -> np.ndarray:
    return np.arange(int(SR * sec)) / SR


def _rng() -> np.random.Generator:
    return np.random.default_rng(1234)


def sine(f: float = 440.0, dur: float = 2.0) -> np.ndarray:
    return 0.5 * np.sin(2 * np.pi * f * _t(dur))


def harmonic(f: float = 220.0, dur: float = 2.0) -> np.ndarray:
    t = _t(dur)
    y = sum(np.sin(2 * np.pi * f * k * t) / k for k in range(1, 12))
    return 0.5 * y / np.max(np.abs(y))


def _norm(y: np.ndarray, peak: float) -> np.ndarray:
    return peak * y / np.max(np.abs(y))


def white(dur: float = 2.0) -> np.ndarray:
    return _norm(_rng().standard_normal(int(SR * dur)), 0.5)


def dark_noise(dur: float = 3.0) -> np.ndarray:
    """Sustained low-pass (600 Hz) filtered noise."""
    y = sosfilt(butter(4, 600, "low", fs=SR, output="sos"), _rng().standard_normal(int(SR * dur)))
    return _norm(y, 0.3)


def bright_noise(dur: float = 3.0) -> np.ndarray:
    y = sosfilt(butter(4, 4000, "high", fs=SR, output="sos"), _rng().standard_normal(int(SR * dur)))
    return _norm(y, 0.3)


def metallic(
    attack: float = 0.0, peak: float = 0.6, tau: float = 0.6, dur: float = 2.5
) -> np.ndarray:
    """Decaying inharmonic partials; higher partials decay faster."""
    t = _t(dur)
    y = sum(
        np.sin(2 * np.pi * 520.0 * r * t) / (1 + i * 0.5) * np.exp(-t * (1 + 0.3 * i) / tau)
        for i, r in enumerate(BELL_RATIOS)
    )
    if attack > 0:
        y = y * np.minimum(1.0, t / attack)
    return _norm(y, peak)


def soft_metallic() -> np.ndarray:
    return metallic(attack=0.08, peak=0.12, tau=1.2)


def clicks(bpm: float = 120.0, dur: float = 4.0) -> np.ndarray:
    """Click train at a known tempo: 4 ms decaying noise bursts."""
    y = np.zeros(int(SR * dur))
    n = int(0.004 * SR)
    burst = _rng().standard_normal(n) * np.exp(-np.arange(n) / (0.001 * SR))
    period = 60.0 / bpm
    for k in range(int(dur / period)):
        i = int(round(k * period * SR))
        y[i : i + n] += burst[: len(y) - i]
    return _norm(y, 0.8)


def rain(dur: float = 4.0, rate: float = 25.0) -> np.ndarray:
    """Non-periodic rain-like texture: Poisson-timed band-passed noise drops."""
    rng = _rng()
    y = 0.003 * rng.standard_normal(int(SR * dur))
    n = int(0.02 * SR)
    for tm in np.sort(rng.uniform(0, dur - 0.05, rng.poisson(rate * dur))):
        i = int(tm * SR)
        y[i : i + n] += (
            rng.standard_normal(n) * np.exp(-np.arange(n) / (0.004 * SR)) * rng.uniform(0.2, 1)
        )
    y = sosfilt(butter(2, [1500, 7000], "band", fs=SR, output="sos"), y)
    return _norm(y, 0.5)


LIBRARY: dict[str, Callable[[], np.ndarray]] = {
    "sine": sine,
    "harmonic": harmonic,
    "dark_noise": dark_noise,
    "bright_noise": bright_noise,
    "metallic": metallic,
    "soft_metallic": soft_metallic,
    "clicks": clicks,
    "rain": rain,
}


# ------------------------------------------------------------------ measured descriptors


def test_sine_descriptors() -> None:
    f = analysis.analyze_signal(sine(), SR)
    assert f["pitch"] == "pitched"
    assert f["f0_hz"] == pytest.approx(440.0, abs=1.0)
    assert f["f0_midi"] == pytest.approx(69.0, abs=0.05)
    assert f["pitch_confidence"] > 0.9
    assert f["harmonicity"] > 0.95
    assert f["inharmonicity"] == 0.0
    assert f["spectral_flatness"] < 0.02
    assert f["spectral_centroid_hz"] == pytest.approx(440.0, rel=0.05)
    assert f["peak_dbfs"] == pytest.approx(-6.02, abs=0.05)
    assert f["rms_dbfs"] == pytest.approx(-9.03, abs=0.05)
    assert f["crest_db"] == pytest.approx(3.01, abs=0.1)
    assert f["attack_s"] < 0.01
    assert f["decay_s"] is None  # never decays by 20 dB
    assert f["sustain_ratio"] > 0.95
    assert f["onset_count"] == 1
    assert f["tempo_bpm"] is None and f["rhythmic"] is False


def test_harmonic_tone_has_low_inharmonicity() -> None:
    f = analysis.analyze_signal(harmonic(), SR)
    assert f["f0_hz"] == pytest.approx(220.0, abs=1.0)
    assert f["inharmonicity"] < 0.05
    assert f["harmonicity"] > 0.95


@pytest.mark.parametrize("make", [white, dark_noise, bright_noise])
def test_noise_is_unpitched_and_flat(make: Callable[[], np.ndarray]) -> None:
    f = analysis.analyze_signal(make(), SR)
    assert f["pitch"] == "unpitched" and f["f0_hz"] is None
    assert f["harmonicity"] < 0.35
    assert f["spectral_flatness"] > 0.45  # band-limited noise still reads as noise
    assert f["sustain_ratio"] > 0.9
    assert f["rhythmic"] is False


def test_spectral_centroid_orders_dark_and_bright() -> None:
    dark = analysis.analyze_signal(dark_noise(), SR)
    bright = analysis.analyze_signal(bright_noise(), SR)
    assert dark["spectral_centroid_hz"] < 600
    assert dark["spectral_rolloff_hz"] < 1000
    assert bright["spectral_centroid_hz"] > 8000
    assert bright["spectral_bandwidth_hz"] > dark["spectral_bandwidth_hz"]


def test_metallic_partials_are_inharmonic_and_decaying() -> None:
    f = analysis.analyze_signal(metallic(), SR)
    assert f["inharmonicity"] > 0.35
    assert f["spectral_flatness"] < 0.05
    assert f["spectral_peaks"] >= 4
    assert f["attack_s"] < 0.01
    # the 520 Hz partial (strongest) decays with tau = 0.6 s: -20 dB after 0.6*ln(10) = 1.38 s
    assert 0.8 < f["decay_s"] < 1.8
    assert f["sustain_ratio"] < 0.4


def test_soft_attack_is_measured() -> None:
    f = analysis.analyze_signal(soft_metallic(), SR)
    assert 0.03 < f["attack_s"] < 0.1  # 80 ms linear ramp, 10% -> 90%
    assert f["peak_dbfs"] == pytest.approx(20 * np.log10(0.12), abs=0.1)
    assert f["onset_count"] == 1


@pytest.mark.parametrize("bpm", [90.0, 120.0, 150.0])
def test_click_train_tempo(bpm: float) -> None:
    f = analysis.analyze_signal(clicks(bpm), SR)
    assert f["rhythmic"] is True
    assert f["tempo_bpm"] == pytest.approx(bpm, abs=2.0)
    assert f["tempo_confidence"] > 0.5
    assert f["onset_count"] == int(4.0 / (60.0 / bpm))
    assert f["pitch"] == "unpitched"


def test_rain_has_many_irregular_onsets() -> None:
    f = analysis.analyze_signal(rain(), SR)
    assert f["onset_rate_hz"] > 5
    assert f["rhythmic"] is False and f["tempo_bpm"] is None
    assert f["tempo_confidence"] < 0.3


def test_silence_and_stereo() -> None:
    assert analysis.analyze_signal(np.zeros(SR), SR)["silent"] is True
    st = np.stack([sine(), 0.5 * sine()], axis=1)
    f = analysis.analyze_signal(st, SR)
    assert f["peak_dbfs"] == pytest.approx(-6.02, abs=0.05)  # peak over all channels
    assert f["f0_hz"] == pytest.approx(440.0, abs=1.0)


def test_high_sample_rate_is_downsampled_for_analysis() -> None:
    sr = 96000
    x = 0.5 * np.sin(2 * np.pi * 1000.0 * np.arange(sr) / sr)
    f = analysis.analyze_signal(x, sr)
    assert f["analysis_sr"] == 48000
    assert f["f0_hz"] == pytest.approx(1000.0, abs=3.0)


# ------------------------------------------------------------------ vocabulary / parsing


def test_rule_membership_soft_margin() -> None:
    r = Rule("x", lo=0.5, soft=0.2)
    assert r.membership(0.6) == 1.0
    assert r.membership(0.4) == pytest.approx(0.5)
    assert r.membership(0.2) == 0.0
    assert r.membership(None) is None
    lg = Rule("c", hi=800, soft=1.0, log=True)
    assert lg.membership(1600) == pytest.approx(0.0)
    assert lg.membership(800 * 2**0.5) == pytest.approx(0.5)


def test_parse_query_aliases_negation_and_unknown_words() -> None:
    p = parse_query("Dark, NOT bright; rain like and non periodic piano")
    assert [(t.name, neg) for t, neg in p.terms] == [
        ("dark", False),
        ("bright", True),
        ("rain-like", False),
        ("non-periodic", False),
    ]
    assert p.unknown == ["piano"]
    assert [t.name for t, _ in parse_query("bell-like hiss").terms] == ["metallic", "noisy"]


def test_vocabulary_rules_reference_real_descriptors() -> None:
    f = analysis.analyze_signal(sine(), SR) | {"duration_s": 2.0}
    for term in VOCABULARY.values():
        for rule in term.rules:
            assert rule.descriptor in f, (term.name, rule.descriptor)


# ------------------------------------------------------------------ registry integration


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home, root = tmp_path / "home", tmp_path / "lib"
    home.mkdir()
    (root / "fx").mkdir(parents=True)
    for name, make in LIBRARY.items():
        sf.write(str(root / "fx" / f"{name}.wav"), make(), SR)
    (root / "fx" / "broken.wav").write_bytes(b"RIFF\x00\x00\x00\x00WAVEjunk")
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "lib"\npath = "{root}"\n')
    monkeypatch.setenv(assets.config.ENV_HOME, str(home))
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
    return root


def _names(res: dict) -> list[str]:  # type: ignore[type-arg]
    return [r["name"] for r in res["results"]]


QUERIES = [
    ("dark sustained granular texture", "dark_noise"),
    ("metallic but soft resonance", "soft_metallic"),
    ("percussive metallic", "metallic"),
    ("non-periodic rain-like texture", "rain"),
    ("rhythmic clicks", "clicks"),
    ("bright noisy sustained", "bright_noise"),
    ("pure harmonic tonal sine", "harmonic"),  # sine and harmonic tie at 1.0; name order
]


def test_analyze_then_search_ranks_expected_sample_first(library: Path) -> None:
    with assets.connect() as con:
        summary = assets.analyze_registry(con)
        assert summary.to_dict() == {"analyzed": len(LIBRARY), "skipped": 0, "errors": 1}
        for query, expected in QUERIES:
            res = assets.search_samples(con, query, limit=5)
            assert _names(res)[0] == expected, (query, res["results"][:2])
            top = res["results"][0]
            assert top["explanation"] and top["matched"]
            if expected != "harmonic":
                assert top["score"] > res["results"][1]["score"], query


def test_search_explanations_list_measured_descriptors(library: Path) -> None:
    with assets.connect() as con:
        assets.analyze_registry(con)
        res = assets.search_samples(con, "dark sustained granular texture")
    top = res["results"][0]
    assert res["terms"] == ["dark", "sustained", "granular", "texture"]
    assert res["coverage"] == 1.0
    assert {"spectral_centroid_hz", "sustain_ratio", "spectral_flatness", "harmonicity"} <= set(
        top["matched"]
    )
    assert "+spectral_centroid_hz=" in top["explanation"]
    dark = next(t for t in top["terms"] if t["term"] == "dark")
    ev = next(e for e in dark["evidence"] if e["descriptor"] == "spectral_centroid_hz")
    assert ev["matched"] and ev["value"] < 600 and ev["condition"] == "<= 800 Hz"


def test_search_reports_unknown_words_and_partial_coverage(library: Path) -> None:
    with assets.connect() as con:
        assets.analyze_registry(con)
        res = assets.search_samples(con, "fragile acoustic piano")
        none = assets.search_samples(con, "acoustic piano")
    assert res["unknown_terms"] == ["acoustic", "piano"]
    assert res["terms"] == ["soft"] and res["coverage"] == pytest.approx(1 / 3, abs=1e-3)
    assert none["terms"] == [] and none["results"] == []


def test_analysis_is_cached_errors_recorded_and_no_paths(library: Path) -> None:
    with assets.connect() as con:
        assets.analyze_registry(con)
        again = assets.analyze_registry(con)
        assert again.skipped == len(LIBRARY) and again.analyzed == 0
        assert again.errors == 1  # broken file is retried, still an error
        forced = assets.analyze_registry(con, force=True, limit=3)
        assert forced.analyzed + forced.errors == 3
        broken = next(a for a in assets.list_assets(con, "audio") if a["name"] == "broken")
        rec = assets.get_analysis(con, broken["id"])
        assert rec is not None and rec["features"] is None and rec["error"]
        rows = con.execute("SELECT features_json, error FROM sample_analysis").fetchall()
        res = assets.search_samples(con, "dark sustained granular texture")
    blob = json.dumps([list(r) for r in rows]) + json.dumps(res)
    assert str(library) not in blob and str(Path.home()) not in blob


def test_bounds_size_and_duration(library: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analysis, "MAX_ANALYSIS_SECONDS", 1.0)
    with assets.connect() as con:
        assets.analyze_registry(con)
        rain_id = next(a["id"] for a in assets.list_assets(con, "audio") if a["name"] == "rain")
        rec = assets.get_analysis(con, rain_id)
        assert rec is not None and rec["features"]["truncated"] is True
        assert rec["features"]["duration_s"] == pytest.approx(4.0, abs=0.01)
        assert rec["features"]["analyzed_s"] == pytest.approx(1.0, abs=0.01)
        monkeypatch.setattr(analysis, "MAX_FILE_BYTES", 1000)
        s = assets.analyze_registry(con, force=True)
        assert s.analyzed == 0 and s.errors == len(LIBRARY) + 1
        assert "larger than" in (assets.get_analysis(con, rain_id) or {})["error"]
        # failed analyses are not searchable
        assert assets.search_samples(con, "rain-like")["results"] == []


def test_rescan_drops_analysis_of_removed_files(library: Path) -> None:
    with assets.connect() as con:
        assets.analyze_registry(con)
        (library / "fx" / "rain.wav").unlink()
        assets.scan_all(assets.load_roots(), con)
        assets.analyze_registry(con)
        ids = {r[0] for r in con.execute("SELECT id FROM sample_analysis")}
        assert ids == {a["id"] for a in assets.list_assets(con, "audio")}
        assert "rain" not in _names(assets.search_samples(con, "rain-like"))


def test_cli_analyze_search_show_vocabulary(
    library: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["assets", "analyze"]) == 0
    assert json.loads(capsys.readouterr().out)["analyzed"] == len(LIBRARY)
    assert main(["assets", "search", "metallic but soft resonance", "--limit", "3"]) == 0
    out = capsys.readouterr().out
    first = out.splitlines()[0].split("\t")
    assert first[2] == "soft_metallic"
    assert "+inharmonicity=" in out and str(library) not in out
    assert main(["assets", "search", "dark granular", "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["results"][0]["name"] == "dark_noise"
    aid = res["results"][0]["id"]
    assert main(["assets", "show", aid]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["analysis"]["features"]["spectral_centroid_hz"] < 600
    assert main(["assets", "search", "acoustic piano"]) == 1
    assert "acoustic, piano" in capsys.readouterr().out
    assert main(["assets", "vocabulary"]) == 0
    assert "metallic (also:" in capsys.readouterr().out
    assert main(["assets", "analyze", "--limit", "0"]) == 2

"""Build, validate, render and measure the demonstration works in `demos/` (issue #32).

    python demos/build.py                      # compile + validate every demo, compare with
                                               # the committed ir.json / validation.json
    python demos/build.py --write              # rewrite ir.json and validation.json
    python demos/build.py --render --wav-dir /tmp/wavs [--keep-wav] [01 03 ...]
                                               # render (48 kHz), measure, write analysis.json,
                                               # refresh the measured blocks of the READMEs

Every demo is a directory `demos/NN-slug/` with a `demo.toml`:

    number = 1
    slug = "isorhythmic-motet"
    title = "..."
    source = "motet.msc"          # MusicaScript source, or a .py module with build_ir() -> MusicIR
    sketch = "sketch.py"          # optional: a drafting aid that prints `source` exactly
    rulesets = ["common_practice.chorale"]   # theory rulesets the IR must pass (no hard errors)
    isorhythm_tracks = ["tenor"]  # tracks that must be detected as isorhythmic
    raga_checks = [{track = "gat", raga = "bhimpalasi"}]     # Hindustani rag grammar (no issue)
    tala_checks = [{track = "theka", tala = "jhaptal", sam_beat = 24,   # onsets located on the tal
                    all_on_matra = true, no_onsets_in = ["0"]}]         # optional expectations

demo.toml is validated when the demos are loaded: an unknown top-level key is an error, and so
is, in a `raga_checks` / `tala_checks` entry (`RAGA_CHECK_KEYS`, `TALA_CHECK_KEYS`), an unknown
key (a typo such as `sambeat`), a missing required key, a value of the wrong type (`track`,
`tala`, `raga` are strings, `sam_beat`, `matra_beats` numbers) or a second check of the same
track. Without expectations a tal check fails only for onsets before sam or
notes without a source beat; `all_on_matra = true` also requires every onset to fall on a
matra, and `no_onsets_in = [labels]` requires no onset in the vibhags with those labels (e.g.
`"0"`, the khali vibhag). Expectation failures are written to `validation.json` and fail it.

Outputs next to the source: `ir.json` (Music IR), `validation.json` (ruleset reports and
isorhythm analyses) and, after `--render`, `analysis.json` (render report + evaluation v2 of
the rendered WAV: v1 measurements, BS.1770 loudness and structure). WAV files are never
written into the repository: `--render` needs `--wav-dir`, writes one WAV at a time, measures
it with the same code as `musica analyze --v2` and deletes it unless `--keep-wav` is given.
Rendering refuses to start a demo when the WAV directory's file system has less than
`MIN_FREE_BYTES` free.

New works (7-13) slot in by adding a directory with a `demo.toml`; nothing here lists them.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEMOS = Path(__file__).resolve().parent
MIN_FREE_BYTES = int(1.2 * 2**30)
MIN_SECONDS, MAX_SECONDS = 30.0, 90.0
CEILING_DBFS = -1.0
MEASURED_BEGIN = "<!-- measured:begin (written by demos/build.py --render) -->"
MEASURED_END = "<!-- measured:end -->"

# allowed keys of the check entries in demo.toml: {key: required}
RAGA_CHECK_KEYS = {"track": True, "raga": True}
TALA_CHECK_KEYS = {
    "track": True,
    "tala": True,
    "sam_beat": True,
    "matra_beats": False,
    "all_on_matra": False,
    "no_onsets_in": False,
}


@dataclass(frozen=True)
class Demo:
    path: Path
    number: int
    slug: str
    title: str
    source: str
    sketch: str | None = None
    rulesets: tuple[str, ...] = ()
    isorhythm_tracks: tuple[str, ...] = ()
    raga_checks: tuple[dict[str, Any], ...] = ()
    tala_checks: tuple[dict[str, Any], ...] = ()

    @property
    def id(self) -> str:
        return self.path.name

    @property
    def source_path(self) -> Path:
        return self.path / self.source


def check_entries(where: str, entries: Any, keys: dict[str, bool]) -> tuple[dict[str, Any], ...]:
    """Validate the `raga_checks` / `tala_checks` entries of a demo.toml.

    Every entry must be a table whose keys are in `keys` and that has every required key, so a
    typo such as `sambeat` is an error instead of silently falling back to a default."""
    if not isinstance(entries, list):
        raise ValueError(f"{where} must be an array of tables")
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            raise ValueError(f"{where}[{i}] must be a table")
        unknown = sorted(set(e) - set(keys))
        if unknown:
            raise ValueError(f"{where}[{i}]: unknown key(s) {unknown}; allowed: {sorted(keys)}")
        missing = sorted(k for k, required in keys.items() if required and k not in e)
        if missing:
            raise ValueError(f"{where}[{i}]: missing required key(s) {missing}")
        for k in ("track", "tala", "raga"):
            if k in e and not isinstance(e[k], str):
                raise ValueError(f"{where}[{i}]: {k} must be a string")
        for k in ("sam_beat", "matra_beats"):
            # bool is an int subclass: `sam_beat = true` must not become 1.0
            if k in e and (isinstance(e[k], bool) or not isinstance(e[k], int | float)):
                raise ValueError(f"{where}[{i}]: {k} must be a number")
        if not isinstance(e.get("all_on_matra", False), bool):
            raise ValueError(f"{where}[{i}]: all_on_matra must be true or false")
        labels = e.get("no_onsets_in", [])
        if not (isinstance(labels, list) and all(isinstance(x, str) for x in labels)):
            raise ValueError(f"{where}[{i}]: no_onsets_in must be an array of vibhag labels")
    tracks = [e["track"] for e in entries]
    dupes = sorted({t for t in tracks if tracks.count(t) > 1})
    if dupes:
        # reports are keyed by track: a second check of a track would overwrite the first
        raise ValueError(f"{where}: more than one check of track(s) {dupes}")
    return tuple(entries)


def load_demo(toml: Path) -> Demo:
    """Read one `demos/NN-slug/demo.toml`."""
    d = tomllib.loads(toml.read_text(encoding="utf-8"))
    demo = Demo(
        path=toml.parent,
        number=int(d.pop("number")),
        slug=str(d.pop("slug")),
        title=str(d.pop("title")),
        source=str(d.pop("source")),
        sketch=d.pop("sketch", None),
        rulesets=tuple(d.pop("rulesets", ())),
        isorhythm_tracks=tuple(d.pop("isorhythm_tracks", ())),
        raga_checks=check_entries(
            f"{toml}: raga_checks", d.pop("raga_checks", []), RAGA_CHECK_KEYS
        ),
        tala_checks=check_entries(
            f"{toml}: tala_checks", d.pop("tala_checks", []), TALA_CHECK_KEYS
        ),
    )
    if d:
        raise ValueError(f"{toml}: unknown key(s) {sorted(d)}")
    if toml.parent.name != f"{demo.number:02d}-{demo.slug}":
        raise ValueError(f"{toml}: directory name must be {demo.number:02d}-{demo.slug}")
    return demo


def load_demos(only: list[str] | None = None) -> list[Demo]:
    out = []
    for toml in sorted(DEMOS.glob("[0-9][0-9]-*/demo.toml")):
        demo = load_demo(toml)
        if only and not any(toml.parent.name.startswith(o) for o in only):
            continue
        out.append(demo)
    return out


def tala_expectation_failures(check: dict[str, Any], report: dict[str, Any]) -> list[str]:
    """The declared expectations (`all_on_matra`, `no_onsets_in`) a tal report does not meet."""
    bad = []
    if check.get("all_on_matra") and report["onsets_on_matra"] != report["onsets"]:
        off = report["onsets"] - report["onsets_on_matra"]
        bad.append(f"all_on_matra: {off} of {report['onsets']} onsets fall between matras")
    for label in check.get("no_onsets_in", ()):
        if label not in report["tala"]["labels"]:
            bad.append(f"no_onsets_in {label!r}: not a vibhag label of {report['tala']['id']}")
            continue
        n = report["per_vibhag_label"].get(label, 0)
        if n:
            bad.append(f"no_onsets_in {label!r}: {n} onsets in that vibhag")
    return bad


def tala_expectation_labels(check: dict[str, Any]) -> list[str]:
    """Short labels of a tal check's declared expectations (for the demos index)."""
    labels = ["all on matra"] if check.get("all_on_matra") else []
    labels += [f"none in {label}" for label in check.get("no_onsets_in", ())]
    return labels


# ---------------------------------------------------------------- compile and validate
def build_ir(demo: Demo) -> Any:
    """The demo's Music IR (`musicascript.ir.models.MusicIR`)."""
    from musicascript.lang.compiler import compile_source

    src = demo.source_path
    if src.suffix == ".msc":
        ir, diags = compile_source(src.read_text(encoding="utf-8"))
        errors = [d for d in diags if d.severity == "error"]
        if errors:
            raise RuntimeError(f"{demo.id}: {errors}")
        return ir
    if src.suffix == ".py":
        spec = importlib.util.spec_from_file_location(f"demo_{demo.number:02d}", src)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.build_ir()
    raise ValueError(f"{demo.id}: unsupported source {src.name}")


def warnings_of(demo: Demo) -> list[str]:
    from musicascript.lang.compiler import compile_source

    if demo.source_path.suffix != ".msc":
        return []
    _, diags = compile_source(demo.source_path.read_text(encoding="utf-8"))
    return [f"{d.code}: {d.message}" for d in diags if d.severity != "error"]


def validation(demo: Demo, ir: Any) -> dict[str, Any]:
    from musicascript.theory import validate
    from musicascript.theory.posttonal import isorhythm_from_track

    rep: dict[str, Any] = {"demo": demo.id, "rulesets": {}, "isorhythm": {}}
    for name in demo.rulesets:
        rep["rulesets"][name] = validate(ir, name)
    for track in demo.isorhythm_tracks:
        rep["isorhythm"][track] = isorhythm_from_track(ir, track)
    passed = all(r["passed"] for r in rep["rulesets"].values()) and all(
        a["isorhythmic"] for a in rep["isorhythm"].values()
    )
    # Hindustani checks (keys only present when declared, so older reports are unchanged)
    if demo.raga_checks:
        from musicascript.theory.hindustani import raga_grammar_from_track

        rep["raga"] = {
            c["track"]: raga_grammar_from_track(ir, c["track"], c["raga"]) for c in demo.raga_checks
        }
        passed = passed and all(r["conforms"] and not r["off_grid"] for r in rep["raga"].values())
    if demo.tala_checks:
        from musicascript.theory.hindustani import tala_check_track

        rep["tala"] = {}
        for c in demo.tala_checks:
            t = tala_check_track(
                ir,
                c["track"],
                c["tala"],
                sam_beat=float(c["sam_beat"]),
                matra_beats=float(c.get("matra_beats", 1.0)),
            )
            # expectation keys only when declared, so reports without them are unchanged
            if "all_on_matra" in c or "no_onsets_in" in c:
                t["expectations"] = {k: c[k] for k in ("all_on_matra", "no_onsets_in") if k in c}
                t["expectation_failures"] = tala_expectation_failures(c, t)
            rep["tala"][c["track"]] = t
        passed = passed and all(
            not t["problems"] and not t.get("expectation_failures") for t in rep["tala"].values()
        )
    rep["passed"] = passed
    return rep


def sketch_output(demo: Demo) -> str | None:
    if demo.sketch is None:
        return None
    res = subprocess.run(
        [sys.executable, str(demo.path / demo.sketch)],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout


def dump(obj: Any) -> str:
    return json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True, default=float) + "\n"


# ---------------------------------------------------------------- render and measure
def measure(
    ir: Any,
    wav_dir: Path,
    sr: int = 48000,
    keep_wav: bool = False,
    min_free: int = MIN_FREE_BYTES,
) -> dict[str, Any]:
    """Render `ir` to a WAV in `wav_dir`, measure it like `musica analyze --v2`, delete it."""
    import soundfile as sf

    from musicascript.analysis.evaluate import evaluate
    from musicascript.runtime.standalone.renderer import export, render

    repo = DEMOS.parent.resolve()
    target = wav_dir.resolve()
    if target == repo or repo in target.parents:
        raise RuntimeError(f"--wav-dir {wav_dir} is inside the repository; use a scratch directory")
    wav_dir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(wav_dir).free
    if free < min_free:
        raise RuntimeError(
            f"only {free / 2**30:.2f} GiB free under {wav_dir}; refusing to render "
            f"(minimum {min_free / 2**30:.2f} GiB)"
        )
    wav = wav_dir / "demo-render.wav"
    t0 = time.perf_counter()
    res = render(ir, sr=sr, stems=False)
    render_s = time.perf_counter() - t0
    export(res, wav)
    try:
        x, file_sr = sf.read(wav, always_2d=True)
        ev = evaluate(x, file_sr)
        wav_bytes = wav.stat().st_size
    finally:
        if not keep_wav:
            wav.unlink(missing_ok=True)
    return {
        "sample_rate": file_sr,
        "wav_bytes": wav_bytes,
        "render_wall_s": round(render_s, 1),
        "render": res.report,
        "analysis": ev,
    }


def headline(a: dict[str, Any]) -> dict[str, Any]:
    """The numbers quoted in the READMEs (all from `analysis.json`)."""
    an = a["analysis"]
    return {
        "duration_s": an["duration_s"],
        "channels": an["channels"],
        "sample_rate": an["sample_rate"],
        "peak_dbfs": an["peak_dbfs"],
        "true_peak_dbfs": an["true_peak_dbfs"],
        "integrated_lufs": an.get("integrated_lufs"),
        "lra_lu": an.get("loudness_range_lu"),
        "onset_count": an["onset_count"],
        "spectral_centroid_hz": an["spectral_centroid_hz"],
        "silence_ratio": an["silence_ratio"],
        "boundaries_s": an.get("structure_boundaries_s"),
    }


def _fmt(v: Any, nd: int = 1) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def measured_block(a: dict[str, Any]) -> str:
    h = headline(a)
    bounds = h["boundaries_s"]
    rows = [
        ("duration", f"{_fmt(h['duration_s'], 2)} s"),
        ("channels / sample rate", f"{h['channels']} / {h['sample_rate']} Hz"),
        ("sample peak", f"{_fmt(h['peak_dbfs'], 2)} dBFS"),
        ("true peak (4x oversampled)", f"{_fmt(h['true_peak_dbfs'], 2)} dBFS"),
        ("integrated loudness (BS.1770)", f"{_fmt(h['integrated_lufs'], 1)} LUFS"),
        ("loudness range", f"{_fmt(h['lra_lu'], 1)} LU"),
        ("onsets detected", str(h["onset_count"])),
        ("spectral centroid", f"{_fmt(h['spectral_centroid_hz'], 0)} Hz"),
        ("silence ratio", _fmt(h["silence_ratio"], 3)),
        (
            "structure boundaries",
            "none" if not bounds else ", ".join(f"{b:.1f}" for b in bounds) + " s",
        ),
    ]
    lines = [MEASURED_BEGIN, "| measurement | value |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in rows]
    lines.append(MEASURED_END)
    return "\n".join(lines)


def replace_block(text: str, block: str) -> str:
    pat = re.compile(re.escape(MEASURED_BEGIN) + r".*?" + re.escape(MEASURED_END), re.S)
    if not pat.search(text):
        raise ValueError("README has no measured block markers")
    return pat.sub(lambda _: block, text)


def index_block(demos: list[Demo]) -> str:
    lines = [
        MEASURED_BEGIN,
        "| # | work | source | duration | ch | true peak | LUFS | onsets | checks |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for d in demos:
        ap = d.path / "analysis.json"
        vp = d.path / "validation.json"
        checks = ", ".join(
            [
                *d.rulesets,
                *(f"isorhythm({t})" for t in d.isorhythm_tracks),
                *(f"rag {c['raga']}({c['track']})" for c in d.raga_checks),
                *(
                    f"tal {c['tala']}({'; '.join([c['track'], *tala_expectation_labels(c)])})"
                    for c in d.tala_checks
                ),
            ]
        )
        if vp.exists() and checks:
            checks += " - " + ("passed" if json.loads(vp.read_text())["passed"] else "FAILED")
        if ap.exists():
            h = headline(json.loads(ap.read_text()))
            nums = (
                f"{h['duration_s']:.1f} s | {h['channels']} | {_fmt(h['true_peak_dbfs'], 2)} dBFS"
                f" | {_fmt(h['integrated_lufs'], 1)} | {h['onset_count']}"
            )
        else:
            nums = "not rendered | | | |"
        lines.append(
            f"| {d.number:02d} | [{d.title}]({d.id}/README.md) | `{d.source}` | {nums} | "
            f"{checks or '-'} |"
        )
    lines.append(MEASURED_END)
    return "\n".join(lines)


def check_claims(demo: Demo, ir: Any, a: dict[str, Any]) -> list[str]:
    """The measured claims every demo makes (README / issue #32); returns the failures."""
    h = headline(a)
    bad = []
    if not MIN_SECONDS <= h["duration_s"] <= MAX_SECONDS:
        bad.append(f"duration {h['duration_s']:.2f} s outside {MIN_SECONDS}-{MAX_SECONDS} s")
    if h["channels"] != ir.channels:
        bad.append(f"{h['channels']} channels, IR declares {ir.channels}")
    for k in ("peak_dbfs", "true_peak_dbfs"):
        if h[k] is None or h[k] > CEILING_DBFS + 1e-9:
            bad.append(f"{k} {h[k]} above {CEILING_DBFS} dBFS")
    if h["integrated_lufs"] is None:
        bad.append("no integrated loudness (signal below the absolute gate)")
    if h["onset_count"] < 1:
        bad.append("no onsets detected")
    if not a["analysis"].get("finite", False):
        bad.append("non-finite samples")
    silent = [i for i, v in enumerate(a["analysis"]["channel_rms_dbfs"]) if v is None or v < -60.0]
    if silent:
        bad.append(f"channels {silent} are silent (RMS below -60 dBFS)")
    return bad


# ---------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("demos", nargs="*", help="demo number prefixes, e.g. 01 03 (default: all)")
    ap.add_argument("--write", action="store_true", help="write ir.json and validation.json")
    ap.add_argument("--render", action="store_true", help="render, measure, write analysis.json")
    ap.add_argument("--wav-dir", type=Path, help="scratch directory for WAVs (required)")
    ap.add_argument("--keep-wav", action="store_true", help="keep the (last) WAV")
    ap.add_argument("--sr", type=int, default=48000)
    a = ap.parse_args(argv)
    demos = load_demos(a.demos or None)
    if a.render and a.wav_dir is None:
        ap.error("--render needs --wav-dir (WAVs are never written into the repository)")
    status = 0
    for d in demos:
        ir = build_ir(d)
        ir_js = ir.to_json()
        val = dump(validation(d, ir))
        sk = sketch_output(d)
        if sk is not None and sk != d.source_path.read_text(encoding="utf-8"):
            print(f"{d.id}: {d.sketch} does not reproduce {d.source}", file=sys.stderr)
            status = 1
        if a.write:
            (d.path / "ir.json").write_text(ir_js + "\n", encoding="utf-8")
            (d.path / "validation.json").write_text(val, encoding="utf-8")
        else:
            for fname, new in (("ir.json", ir_js + "\n"), ("validation.json", val)):
                p = d.path / fname
                if not p.exists() or p.read_text(encoding="utf-8") != new:
                    print(f"{d.id}: {fname} is stale (run --write)", file=sys.stderr)
                    status = 1
        vrep = json.loads(val)
        print(f"{d.id}: validation {'passed' if vrep['passed'] else 'FAILED'}")
        if not vrep["passed"]:
            status = 1
        if a.render:
            assert a.wav_dir is not None
            meas = measure(ir, a.wav_dir, a.sr, a.keep_wav)
            (d.path / "analysis.json").write_text(dump(meas), encoding="utf-8")
            readme = d.path / "README.md"
            if readme.exists():
                readme.write_text(
                    replace_block(readme.read_text(encoding="utf-8"), measured_block(meas)),
                    encoding="utf-8",
                )
            bad = check_claims(d, ir, meas)
            print(f"{d.id}: {json.dumps(headline(meas))}")
            for b in bad:
                print(f"{d.id}: CLAIM FAILED: {b}", file=sys.stderr)
            status = status or (1 if bad else 0)
    if a.render:
        idx = DEMOS / "README.md"
        if idx.exists():
            idx.write_text(
                replace_block(idx.read_text(encoding="utf-8"), index_block(load_demos())),
                encoding="utf-8",
            )
    return status


if __name__ == "__main__":
    raise SystemExit(main())

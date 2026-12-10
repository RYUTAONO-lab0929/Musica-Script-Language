"""Knowledge profile format, loader and provenance (MS-034, issue #16).

All profiles and sources used here are synthetic (`type: synthetic-test`); no musical claim is
attributed to a real composer or publication.
"""

from __future__ import annotations

import ast
import importlib.metadata
import json
import shutil
import sys
from pathlib import Path

import pytest

from musicascript.cli import main
from musicascript.knowledge import (
    DIMENSIONS,
    Catalog,
    Profile,
    bindings,
    load_catalog,
    loader,
    read_yaml,
    register_algorithm,
    validate_path,
)
from musicascript.knowledge.loader import (
    RECORD_ONLY_ESTABLISHED_WARNING,
    KnowledgeError,
    builtin_pack_dir,
)
from musicascript.knowledge.schema import schema_files

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "knowledge"
TONAL = FIX / "profiles" / "synthetic-tonal.yaml"


def make_pack(tmp_path: Path, profile_text: str | None = None, name: str = "p.yaml") -> Path:
    """Copy the fixture pack; optionally replace the tonal profile with `profile_text`."""
    pack = tmp_path / "pack"
    shutil.copytree(FIX, pack)
    if profile_text is not None:
        (pack / "profiles" / "synthetic-tonal.yaml").unlink()
        (pack / "profiles" / name).write_text(profile_text, encoding="utf-8")
    return pack


def profile_yaml(
    *,
    tunings: str = "[edo12]",
    styles: str = "[tonal]",
    source: str = "TEST-0001",
    rule: str = "common_practice.basic.parallel_fifths",
    kind: str = "hard",
    extra: str = "",
) -> str:
    return f"""format_version: "0.1.0"
id: test.tmp
kind: culture
name: Temporary synthetic profile
scope: {{tunings: {tunings}, styles: {styles}}}
dimensions:
  harmony:
    - id: c1
      statement: Fictional statement.
      sources: [{{id: {source}}}]
      status: hypothesis
      confidence: low
      rules: [{{rule: {rule}, kind: {kind}}}]
{extra}limitations: [synthetic]
"""


def errors(cat: Catalog) -> list[str]:
    return [i.message for i in cat.errors]


def run_pack(tmp_path: Path, text: str) -> Catalog:
    return load_catalog(builtin=True, plugins=False, paths=[make_pack(tmp_path, text)])


# ------------------------------------------------------------------ happy path
def test_fixture_pack_is_valid() -> None:
    cat = load_catalog(builtin=False, plugins=False, paths=[FIX])
    assert cat.ok, [i.format() for i in cat.issues]
    assert set(cat.profiles) == {"test.synthetic-tonal", "test.synthetic-parent"}
    assert set(cat.sources) == {"TEST-0001", "TEST-0002"}
    prof = cat.profiles["test.synthetic-tonal"].profile
    kinds = {b.kind for _, c in prof.claims() for b in c.rules}
    assert kinds == {"hard", "soft", "intentional-exception"}
    (warn,) = [i for i in cat.issues if i.level == "warning"]
    assert "planned" in warn.message


def test_all_spec_dimensions_are_modelled() -> None:
    assert set(DIMENSIONS) == set(Profile.model_fields["dimensions"].annotation.model_fields)  # type: ignore[union-attr]
    assert len(DIMENSIONS) == 19


# ------------------------------------------------------- semantic validation
def test_unknown_source_id_fails(tmp_path: Path) -> None:
    cat = run_pack(tmp_path, profile_yaml(source="SRC-9999"))
    assert any("unknown source id 'SRC-9999'" in m for m in errors(cat))


def test_unknown_rule_id_fails(tmp_path: Path) -> None:
    cat = run_pack(tmp_path, profile_yaml(rule="common_practice.basic.no_such_rule"))
    assert any("unknown theory rule id" in m for m in errors(cat))


def test_12edo_rule_under_non_12_tuning_fails(tmp_path: Path) -> None:
    for tunings in ("[edo19]", "[edo12, ratios7]", "[cents5]"):
        cat = run_pack(
            tmp_path / tunings.strip("[]").replace(", ", "_"), profile_yaml(tunings=tunings)
        )
        msgs = errors(cat)
        assert any("12-EDO-only rule" in m for m in msgs), (tunings, msgs)


def test_profile_style_tags_are_normalised_before_scope_checks(tmp_path: Path) -> None:
    text = profile_yaml(
        styles="[twelve-tone]", rule="serial.twelve_tone.row_adherence", kind="soft"
    )
    assert not [m for m in errors(run_pack(tmp_path / "a", text)) if "styles" in m]
    text = profile_yaml(styles="[common-practice]")
    assert not [m for m in errors(run_pack(tmp_path / "b", text)) if "styles" in m]
    text = profile_yaml(styles="[twelve-tone]")  # a common-practice rule: still refused
    assert any("scoped to styles" in m for m in errors(run_pack(tmp_path / "c", text)))  # issue #41


def test_tuning_scoped_rule_needs_declared_tuning(tmp_path: Path) -> None:
    cat = run_pack(tmp_path, profile_yaml(tunings="[]"))
    assert any("declare scope.tunings" in m for m in errors(cat))


def test_style_scope_is_enforced(tmp_path: Path) -> None:
    cat = run_pack(tmp_path / "a", profile_yaml(styles="[serial]"))
    assert any("scoped to styles" in m for m in errors(cat))
    cat = run_pack(tmp_path / "b", profile_yaml(styles="[]"))
    assert any("declare scope.styles" in m for m in errors(cat))


def test_binding_kind_must_match_engine_or_be_exception(tmp_path: Path) -> None:
    cat = run_pack(tmp_path / "a", profile_yaml(kind="soft"))
    assert any("defines it as 'hard'" in m for m in errors(cat))
    assert run_pack(tmp_path / "b", profile_yaml(kind="intentional-exception")).ok


def test_any_tuning_rule_ok_with_microtonal_scope(tmp_path: Path) -> None:
    text = profile_yaml(tunings="[edo19, ratios7]", styles="[]", rule="generic.ranges.out_of_range")
    assert run_pack(tmp_path, text).ok


def test_algorithm_bindings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    extra = "      algorithms: [{id: test.fake_algo, status: implemented}]\n"
    text = profile_yaml().replace("      rules:", extra + "      rules:")
    cat = run_pack(tmp_path / "a", text)
    assert any("not registered" in m for m in errors(cat))
    monkeypatch.setattr(bindings, "_ALGORITHMS", set())
    register_algorithm("test.fake_algo")
    assert run_pack(tmp_path / "b", text).ok


def test_unknown_parent_fails(tmp_path: Path) -> None:
    cat = run_pack(
        tmp_path, profile_yaml().replace("kind: culture", "kind: culture\nparent: test.nope")
    )
    assert any("unknown parent profile" in m for m in errors(cat))


# ----------------------------------------------------- structural validation
@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda t: t.replace("sources: [{id: TEST-0001}]", "sources: []"), "at least 1"),
        (lambda t: t.replace("      status: hypothesis\n", ""), "Field required"),
        (lambda t: t.replace("confidence: low", "confidence: certain"), "Input should be"),
        (lambda t: t.replace("  harmony:", "  vibes:"), "Extra inputs"),
        (lambda t: t + "author_opinion: yes\n", "Extra inputs"),
        (lambda t: t.replace("limitations: [synthetic]", "limitations: []"), "at least 1"),
        (lambda t: t.replace('"0.1.0"', '"9.9.9"'), "Input should be"),
        (lambda t: t.replace("[edo12]", "[12tet]"), "pattern"),
        (lambda t: t.replace("kind: hard", "kind: mandatory"), "Input should be"),
    ],
)
def test_structural_errors(tmp_path: Path, mutate: object, needle: str) -> None:
    text = mutate(profile_yaml())  # type: ignore[operator]
    cat = run_pack(tmp_path, text)
    assert not cat.ok
    assert any(needle in m for m in errors(cat)), errors(cat)


def test_duplicate_claim_ids_rejected(tmp_path: Path) -> None:
    text = profile_yaml()
    claim = text[text.index("    - id: c1") : text.index("limitations")]
    text = text.replace("limitations", "  melody:\n" + claim + "limitations")
    assert any("duplicate claim id c1" in m for m in errors(run_pack(tmp_path, text)))


def test_duplicate_profile_and_source_ids_across_packs(tmp_path: Path) -> None:
    a, b = make_pack(tmp_path / "a"), make_pack(tmp_path / "b")
    cat = load_catalog(plugins=False, paths=[a, b])
    msgs = errors(cat)
    assert any("profile id 'test.synthetic-tonal' already defined" in m for m in msgs)
    assert any("source id 'TEST-0001' already defined" in m for m in msgs)


def test_source_registry_rules(tmp_path: Path) -> None:
    pack = make_pack(tmp_path)
    reg = pack / "sources.yaml"
    base = 'format_version: "0.1.0"\nsources:\n'
    cases = {
        "give a publisher or a url": "  - {id: SRC-0001, type: book, title: X, license: x, retrieved: 2026-12-08}\n",
        "reserved for synthetic-test": "  - {id: TEST-9, type: web, title: X, url: 'https://example.org', license: x, retrieved: 2026-12-08}\n",
        "must start with 'TEST-'": "  - {id: SRC-1, type: synthetic-test, title: X, license: x, retrieved: 2026-12-08}\n",
        "duplicate source id": "  - {id: TEST-1, type: synthetic-test, title: X, license: x, retrieved: 2026-12-08}\n"
        * 2,
        "Field required": "  - {id: TEST-1, type: synthetic-test, title: X, license: x}\n",
    }
    for needle, body in cases.items():
        reg.write_text(base + body, encoding="utf-8")
        cat = validate_path(reg)
        assert any(needle in m for m in errors(cat)), (needle, errors(cat))


# ------------------------------------------------------------- YAML safety
def test_yaml_is_data_only(tmp_path: Path) -> None:
    f = tmp_path / "evil.yaml"
    marker = tmp_path / "pwned"
    f.write_text(f"!!python/object/apply:os.system ['touch {marker}']\n")
    with pytest.raises(KnowledgeError, match="invalid YAML"):
        read_yaml(f)
    assert not marker.exists()


def test_yaml_aliases_and_duplicate_keys_rejected(tmp_path: Path) -> None:
    f = tmp_path / "a.yaml"
    f.write_text("a: &x [1, 2]\nb: *x\n")
    with pytest.raises(KnowledgeError, match="aliases are not allowed"):
        read_yaml(f)
    f.write_text("a: 1\na: 2\n")
    with pytest.raises(KnowledgeError, match="duplicate key"):
        read_yaml(f)


def test_yaml_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loader, "MAX_FILE_BYTES", 10)
    f = tmp_path / "big.yaml"
    f.write_text("a: 12345678901234567890\n")
    with pytest.raises(KnowledgeError, match="limit"):
        read_yaml(f)


# ------------------------------------------------------------ plugins
def test_entry_point_plugin_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = tmp_path / "site" / "fake_msc_pack"
    shutil.copytree(FIX, pkg)
    (pkg / "__init__.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    eps = importlib.metadata.EntryPoints(
        [
            importlib.metadata.EntryPoint("fake", "fake_msc_pack", loader.ENTRY_POINT_GROUP),
            importlib.metadata.EntryPoint("bad", "no_such_pkg_xyz", loader.ENTRY_POINT_GROUP),
            importlib.metadata.EntryPoint("attr", "fake_msc_pack:x", loader.ENTRY_POINT_GROUP),
        ]
    )
    monkeypatch.setattr(loader.importlib.metadata, "entry_points", lambda group: eps)
    cat = load_catalog()
    assert cat.profiles["test.synthetic-tonal"].origin.kind == "plugin"
    assert cat.profiles["test.synthetic-tonal"].origin.name == "fake"
    msgs = errors(cat)
    assert any("cannot locate package" in m for m in msgs)
    assert any("no ':attr'" in m for m in msgs)
    assert len(msgs) == 2
    sys.modules.pop("fake_msc_pack", None)


# ------------------------------------------------------- built-in data
def test_builtin_pack_is_valid_and_has_no_test_sources() -> None:
    cat = load_catalog(plugins=False)
    assert cat.ok, [i.format() for i in cat.issues]
    assert all(s.type != "synthetic-test" for s in cat.sources.values())
    assert (builtin_pack_dir() / "sources.yaml").is_file()


def test_builtin_sources_are_listed_in_data_provenance() -> None:
    doc = (ROOT / "docs" / "DATA_PROVENANCE.md").read_text(encoding="utf-8")
    cat = load_catalog(plugins=False)
    for sid in cat.sources:
        assert f"| {sid} |" in doc, f"{sid} missing from docs/DATA_PROVENANCE.md"


# ------------------------------------------------------------- schema
def test_committed_schemas_match_generated() -> None:
    for name, text in schema_files().items():
        f = ROOT / "schemas" / name
        assert f.exists(), "run: uv run python -m musicascript.knowledge.schema schemas/"
        assert f.read_text(encoding="utf-8") == text, f"schema drift in {name}"


def test_schemas_are_annotated_and_strict() -> None:
    for text in schema_files().values():
        s = json.loads(text)
        assert s["$schema"].startswith("https://json-schema.org/")
        assert s["x-format-version"] == "0.1.0"
        assert s["additionalProperties"] is False
        for d in s.get("$defs", {}).values():
            if d.get("type") == "object":
                assert d.get("additionalProperties") is False, d.get("title")


# ------------------------------------------------------------- layering
def test_knowledge_does_not_import_lang_or_runtime() -> None:
    src = ROOT / "src" / "musicascript"
    files = list((src / "knowledge").rglob("*.py"))
    assert files
    for f in files:
        for node in ast.walk(ast.parse(f.read_text())):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"{f.name}: use absolute imports"
                mods = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            for m in mods:
                parts = m.split(".")
                if parts[0] == "musicascript" and len(parts) > 1:
                    assert parts[1] in {"ir", "tuning", "theory", "knowledge"}, f"{f.name}: {m}"


# ------------------------------------------------------------------ CLI
def test_cli_validate_fixture_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["profiles", "validate", str(FIX)]) == 0
    # the built-in pack (#17) is loaded too; besides the fixture's planned-algorithm warning
    # only the built-in pack's established-but-record-only warnings (#255) are reported
    out = capsys.readouterr()
    n_rec = out.err.count(RECORD_ONLY_ESTABLISHED_WARNING)
    assert n_rec > 0 and "planned only" in out.err
    assert "profiles: ok (" in out.out and f"0 errors, {n_rec + 1} warnings)" in out.out
    # single file: sources.yaml and sibling profiles (for `parent`) of its pack are discovered
    assert main(["profiles", "validate", str(TONAL)]) == 0
    out = capsys.readouterr()
    assert "unknown parent" not in out.err and "unknown source" not in out.err
    assert "0 errors" in out.out
    bad = make_pack(tmp_path, profile_yaml(tunings="[edo19]"))
    assert main(["profiles", "validate", str(bad), "--json"]) == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] is False and any("12-EDO-only" in i["msg"] for i in rep["issues"])


def test_cli_list_and_show(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["profiles", "list"]) == 0  # built-in profiles (#17)
    capsys.readouterr()
    real = loader.load_catalog

    def with_fixture(**kw: object) -> Catalog:
        return real(builtin=False, plugins=False, paths=[FIX])

    monkeypatch.setattr(loader, "load_catalog", with_fixture)
    assert main(["profiles", "list", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in rows] == ["test.synthetic-parent", "test.synthetic-tonal"]
    assert main(["profiles", "show", "test.synthetic-tonal"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert {s["id"] for s in shown["sources"]} == {"TEST-0001", "TEST-0002"}
    assert all(s["type"] == "synthetic-test" for s in shown["sources"])
    assert main(["profiles", "show", "test.missing"]) == 1


def test_cli_keeps_existing_subcommands() -> None:
    import argparse

    import musicascript.cli as cli_mod

    seen: list[str] = []
    orig = argparse._SubParsersAction.add_parser

    def spy(self: argparse._SubParsersAction, name: str, **kw: object):  # type: ignore[no-untyped-def,type-arg]
        seen.append(name)
        return orig(self, name, **kw)

    mp = pytest.MonkeyPatch()
    mp.setattr(argparse._SubParsersAction, "add_parser", spy)
    try:
        with pytest.raises(SystemExit):
            cli_mod.main(["--help"])
    finally:
        mp.undo()
    expected = {
        "check",
        "compile",
        "render",
        "validate",
        "analyze",
        "fmt",
        "schema",
        "compose",
        "assets",
        "profiles",
    }
    assert expected <= set(seen)


# ------------------------------------------------------- review fixes (PR #45)
@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("[" * 100_000 + "]" * 100_000, "nesting deeper"),
        ("a: " + "{a: " * 5000 + "1" + "}" * 5000, "nesting deeper"),
        ("? [a, b]\n: 1\n", "unhashable mapping key"),
        ("? {a: 1}\n: 1\n", "unhashable mapping key"),
        ("a: !!binary aGVsbG8=\n", "could not determine a constructor"),
        ("a: !!set {x, y}\n", "could not determine a constructor"),
        ("<<: {b: 2}\nc: 3\n", "could not determine a constructor"),
        ("1: a\n1.0: b\n", "duplicate key"),
    ],
)
def test_hostile_yaml_becomes_knowledge_error(tmp_path: Path, text: str, needle: str) -> None:
    f = tmp_path / "x.yaml"
    f.write_text(text)
    with pytest.raises(KnowledgeError, match=needle):
        read_yaml(f)


def test_basic_yaml_types_still_load(tmp_path: Path) -> None:
    f = tmp_path / "ok.yaml"
    f.write_text("a: [1, 2.5, true, null, text]\nd: 2026-12-08\nm: {k: v}\n")
    data = read_yaml(f)
    assert data["a"] == [1, 2.5, True, None, "text"] and str(data["d"]) == "2026-12-08"


def test_deep_yaml_in_pack_is_an_issue_not_a_crash(tmp_path: Path) -> None:
    pack = make_pack(tmp_path, "? [a, b]\n: 1\n")
    (pack / "profiles" / "deep.yaml").write_text("[" * 100_000 + "]" * 100_000)
    assert main(["profiles", "validate", str(pack)]) == 1
    cat = load_catalog(plugins=False, paths=[pack])
    assert sum("invalid YAML" in m for m in errors(cat)) == 2


def test_plugin_import_crash_is_an_issue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = tmp_path / "site" / "crashing_msc_pack"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("raise RuntimeError('boom')\n")
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    eps = importlib.metadata.EntryPoints(
        [importlib.metadata.EntryPoint("crash", "crashing_msc_pack", loader.ENTRY_POINT_GROUP)]
    )
    monkeypatch.setattr(loader.importlib.metadata, "entry_points", lambda group: eps)
    cat = load_catalog()
    (msg,) = errors(cat)
    assert "RuntimeError: boom" in msg
    assert main(["profiles", "list"]) == 1  # reported, but list still runs
    sys.modules.pop("crashing_msc_pack", None)


def _parent_profile(pid: str, parent: str) -> str:
    return f"""format_version: "0.1.0"
id: {pid}
kind: period
name: Synthetic {pid}
parent: {parent}
limitations: [synthetic]
"""


def test_parent_cycles_are_errors(tmp_path: Path) -> None:
    pack = make_pack(tmp_path)
    prof = pack / "profiles"
    (prof / "a.yaml").write_text(_parent_profile("test.a", "test.b"))
    (prof / "b.yaml").write_text(_parent_profile("test.b", "test.a"))
    (prof / "c.yaml").write_text(_parent_profile("test.c", "test.a"))  # hangs off the cycle
    cat = load_catalog(plugins=False, paths=[pack])
    cyc = [i for i in cat.errors if "parent cycle" in i.message]
    assert sorted(Path(i.file).name for i in cyc) == ["a.yaml", "b.yaml"]
    assert main(["profiles", "validate", str(pack)]) == 1
    assert main(["profiles", "validate", str(prof / "a.yaml")]) == 1  # single-file sees it too


def test_single_file_relative_paths_no_false_duplicates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(FIX)
    assert (
        main(["profiles", "validate", "profiles/synthetic-tonal.yaml", "--sources", "sources.yaml"])
        == 0
    )
    assert main(["profiles", "validate", "sources.yaml"]) == 0
    assert "already defined" not in capsys.readouterr().err


def test_synthetic_sources_do_not_leak_across_packs(tmp_path: Path) -> None:
    src_pack = tmp_path / "src_pack"
    shutil.copytree(FIX, src_pack)
    shutil.rmtree(src_pack / "profiles")
    other = tmp_path / "other"
    (other / "profiles").mkdir(parents=True)
    (other / "profiles" / "p.yaml").write_text(profile_yaml())
    cat = load_catalog(plugins=False, paths=[src_pack, other])
    assert any("from another pack" in m for m in errors(cat))


def test_builtin_profiles_cite_only_builtin_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_builtin = tmp_path / "builtin"
    (fake_builtin / "profiles").mkdir(parents=True)
    (fake_builtin / "sources.yaml").write_text('format_version: "0.1.0"\nsources: []\n')
    (fake_builtin / "profiles" / "p.yaml").write_text(
        profile_yaml(rule="generic.ranges.out_of_range", styles="[]")
    )
    monkeypatch.setattr(loader, "builtin_pack_dir", lambda: fake_builtin)
    cat = load_catalog(plugins=False, paths=[FIX])
    msgs = errors(cat)
    assert any("built-in profiles may cite only built-in sources" in m for m in msgs)
    # and the built-in registry itself rejects synthetic sources
    shutil.copy(FIX / "sources.yaml", fake_builtin / "sources.yaml")
    cat = load_catalog(plugins=False)
    assert any("synthetic-test sources are not allowed" in m for m in errors(cat))


def test_plugin_profile_citing_own_synthetic_source_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg = tmp_path / "site" / "synth_msc_pack"
    shutil.copytree(FIX, pkg)
    (pkg / "__init__.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    eps = importlib.metadata.EntryPoints(
        [importlib.metadata.EntryPoint("synth", "synth_msc_pack", loader.ENTRY_POINT_GROUP)]
    )
    monkeypatch.setattr(loader.importlib.metadata, "entry_points", lambda group: eps)
    cat = load_catalog()
    assert cat.ok
    assert any("synthetic sources are for tests only" in i.message for i in cat.issues)
    sys.modules.pop("synth_msc_pack", None)


def test_main_cli_does_not_import_knowledge_eagerly() -> None:
    import subprocess

    code = (
        "import sys, musicascript.cli; "
        "print(any(m.startswith('musicascript.knowledge') or m == 'yaml' for m in sys.modules))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"

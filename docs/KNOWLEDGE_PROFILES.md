# Knowledge profiles (MS-034)

`musicascript.knowledge` defines the **format** and the **loader** for composer, period,
work-group and culture profiles (PRODUCT_SPEC §A). Built-in profiles shipped so far (#17):
`composer.machaut` (+ work groups `.motets`, `.messe`) and `composer.bach` (+ `.chorales`
with measured corpus statistics, `.fugue`) and, from #19, the culture profile
`culture.hindustani` (+ rāg work groups `.raga.yaman`, `.raga.bhairav`, `.raga.bhimpalasi`)
and, from #18, `composer.stockhausen` (+ `.serial`, `.space-and-moment`), `composer.takemitsu`
and `composer.sakamoto` (late period); see [Built-in profiles](#built-in-profiles).
It depends only on `theory`, `ir` and `tuning`, never on `lang` or `runtime` (checked by a
test).

## Packs

A knowledge *pack* is a directory:

```
<pack>/sources.yaml        # source registry (optional in a pack)
<pack>/profiles/*.yaml     # profiles (*.yml also accepted)
```

Packs are found in three places:

| Origin | Where |
|---|---|
| built-in | `src/musicascript/knowledge/data/` (package data, shipped in the wheel) |
| plugin | installed distributions declaring an entry point in the group `musicascript.profiles` |
| path | `musica profiles validate <dir>` |

A third-party package declares its pack like this (the value is a **package name**; its
directory is the pack — `module:attr` values are rejected):

```toml
[project.entry-points."musicascript.profiles"]
my_pack = "my_package.knowledge"
```

All source registries are merged first, then every profile is checked against the merged
registry. Duplicate source ids or profile ids across packs are errors, not silent overrides.
Provenance boundaries:

- built-in profiles may cite only sources from the built-in registry, and the built-in
  registry rejects `synthetic-test` sources;
- a `synthetic-test` source may only be cited by profiles of the same pack; a plugin profile
  citing its own synthetic source gets a warning (synthetic sources are for tests).

### Safety

Profile and source files are **data only**. They are parsed with a restricted
`yaml.SafeLoader` subclass that constructs only null, bool, int, float, str, date/timestamp,
sequences and mappings. Every other tag (`!!python/...`, `!!binary`, `!!set`, `!!omap`,
merge keys `<<`, custom tags) is rejected, as are anchors/aliases (expansion bombs),
duplicate or unhashable keys, nesting deeper than 64 levels and files over 1 MB (read with a
bounded read). Any parser failure becomes a validation issue, never a crash. Documents are
then validated with Pydantic models (`extra="forbid"`). Nothing in a profile file is executed.

Locating a plugin pack **imports the plugin package** named by the entry point (to find its
directory). That import runs the package's code, so a profile plugin has the same trust level
as any other installed dependency. A plugin whose import fails is reported as an issue; the
other packs still load.

## Source registry (`sources.yaml`)

```yaml
format_version: "0.1.0"
sources:
  - id: SRC-0001              # stable id; TEST-* is reserved for type synthetic-test
    type: book                # book | article | thesis | score-edition | corpus | dataset |
                              # recording | lecture | composer-writing | web | synthetic-test
    title: ...
    author: [...]
    year: 1999
    publisher: ...            # publisher or url required (except synthetic-test)
    url: https://...
    license: "terms as stated by the provider"
    retrieved: 2026-12-08     # date the source was actually accessed
    stored_in_repo: "no"      # or derived-data-only
    consulted: partial        # full | partial | record-only | unknown (default)
    read_parts: ["§1", "§2"]  # only with partial: the sections that were read
    notes: ...
```

`consulted` (#251) says how much of the source was actually read:

- `full` — the text was read.
- `partial` — only some parts were read, named in `read_parts` as section numbers (`§1`
  covers `§1`, `§1.4`, ...; not `§10`). `partial` counts as consulted for a claim **only when
  that claim's locator points inside the part that was read**: every `§` section in the
  citation's `locator` must lie inside a `read_parts` entry. Where the locator cannot be
  checked against what was read — no `read_parts`, no locator, a section range (`§1–3`,
  `§1-3`, `§§1-3`), or a locator with any part that is not a single `§` section (`ch. 3,
  §1.2`, `p. 12`, `§1.4, Figs 1.4.1-1.4.2`) — `partial` is treated as `record-only` (#255,
  #259). Cite one or more single sections separated by commas, e.g. `§1.3, §2.4`.
- `record-only` — bibliographic record, contents list, abstract or publisher extract only.
- `unknown` — nothing recorded; the default, and treated like `record-only`.

Record what was actually done; never upgrade it without reading the text. In the built-in
registry every value was derived from the entry's `notes` and its DATA_PROVENANCE row (a test
checks the two agree). The same definition is used by validation, `profiles show`
(`record_only_claims`) and the code (`Source.consulted_for` in
`musicascript.knowledge.models`).

Every source in the built-in registry must also have a row in
[DATA_PROVENANCE.md](DATA_PROVENANCE.md) (a test checks this), and must not be
`synthetic-test`. Add a source only after it has actually been accessed.

## Profile

```yaml
format_version: "0.1.0"
id: composer.example          # lowercase, dot-namespaced
kind: composer                # composer | period | work-group | culture
name: ...
summary: ...
parent: period.example        # optional reference (e.g. work-group -> composer); no inheritance
scope:
  tunings: [edo12]            # tuning keys as in the theory engine: edo<n>, ratios<k>, cents<k>
  styles: [baroque]           # tags matched against a piece's meta.style
  period: {start: 1700, end: 1750, label: ...}
  cultures: [...]
dimensions:                   # any subset of the 19 §A dimensions, each a list of claims
  counterpoint:
    - id: some-claim
      statement: Our own summary, never copied text.
      sources: [{id: SRC-0001, locator: "ch. 3"}]   # at least one
      status: supported       # established | supported | contested | hypothesis
      confidence: medium      # high | medium | low
      rules:                  # optional theory bindings (§D classification)
        - {rule: common_practice.basic.parallel_fifths, kind: hard}
      algorithms:             # optional generator / analysis-tool bindings
        - {id: theory.posttonal.isorhythm_from_track, status: implemented}
        - {id: generators.canon, status: planned}   # implemented | planned
limitations: [...]            # required, at least one
```

Dimensions: `melody`, `harmony`, `counterpoint`, `voice_leading`, `rhythm`, `meter`, `form`,
`motif_development`, `tuning`, `orchestration`, `timbre`, `dynamics`, `articulation`,
`silence`, `resonance`, `spatial_composition`, `philosophy`, `historical_context`,
`period_traits`. Unknown keys anywhere are errors.

## Validation (errors)

- a claim cites a source id that is in no loaded registry;
- a rule binding names a rule id not registered in the theory engine;
- a binding's `kind` differs from the engine's kind for that rule (only the engine kind or
  `intentional-exception` is allowed — a profile cannot silently reclassify a rule);
- a bound rule's ruleset is tuning-scoped (e.g. 12-EDO-only `common_practice.basic`) and the
  profile declares no tunings or a tuning outside that scope (e.g. `edo19`, `ratios7`);
- a bound rule's ruleset is style-scoped and the profile's styles are missing or outside it;
- an algorithm marked `implemented` is neither a registered generator (`register_algorithm`)
  nor an analysis tool of `musicascript.knowledge.bindings.ANALYSIS_TOOLS`; `planned` ones
  are reported as warnings. No generator registers algorithms yet;
- a bound analysis tool is tuning- or style-scoped (e.g. `theory.harmony.analyze_harmony`:
  12-EDO, common-practice styles; `theory.posttonal.isorhythm_from_track`: medieval styles)
  and the profile's scope is missing or outside it — the same check as for rules;
- a claim has `confidence: high` but no cited source was consulted where the claim cites it
  (each is `record-only` / `unknown`, or `partial` with a locator outside `read_parts`); such
  claims are capped at `medium` (#251);
- an unknown `parent` or a parent cycle, duplicate claim ids, duplicate profile/source ids, bad YAML, structural
  errors (missing fields, unknown keys, bad patterns).

## Validation (warnings)

Warnings are printed by `profiles validate` (and `list`) but do not change the exit code.

- an algorithm binding is `planned` only;
- a claim has `status: established` but no cited source was consulted where the claim cites it
  (same test as the `confidence: high` error above). The claim may be right, but nobody here
  has read the text that establishes it (#255). Read a source, or lower the status.

## Migrating a plugin pack (since #251 / PR #252)

A plugin pack written before `consulted` existed has no `consulted` field on its sources, so
every source is `unknown` and treated as record-only. Any claim with `confidence: high` in
such a pack is now a validation **error**, and the whole pack fails `musica profiles validate`
and `musica profiles list` (exit code 1). To fix it, for each source add the `consulted` level
that matches what was actually read (`full`, `partial` with `read_parts`, or `record-only`).
Where no cited source was really read, lower the claim to `confidence: medium` or `low`. Do
not mark a source `full` to silence the error. Check the result with
`musica profiles validate path/to/pack`.

A pack with a source marked `consulted: partial` but no `read_parts` now fails validation for
every `confidence: high` claim that cites no other consulted source, because such a source
counts as record-only for every claim (#255, #259). Locators that are not `§` sections (pages,
chapters, figures, tables, or ranges such as `§1–3`) can never count as consulted under
`partial`, so give such citations a `full` source or a lower confidence.

## CLI

```bash
uv run musica profiles list [--json]             # built-in + plugin profiles
uv run musica profiles show <id>                 # profile + resolved sources (JSON);
                                                 # each source shows `consulted`, and
                                                 # `record_only_claims` lists claims whose
                                                 # sources were all seen as records only
uv run musica profiles validate                  # all built-in + plugin packs
uv run musica profiles validate path/to/pack     # a pack directory
uv run musica profiles validate p.yaml [--sources s.yaml]   # one profile (its pack's
                                                 # sources.yaml and sibling profiles are used
                                                 # for reference; only p.yaml is reported)
uv run musica profiles validate path/to/sources.yaml        # one registry
```

Exit codes: `0` valid (warnings allowed), `1` errors or unknown profile id.

## JSON Schema

`schemas/knowledge-profile-0.1.0.json` and `schemas/knowledge-sources-0.1.0.json` are
generated from the models; a test fails on drift. Regenerate with

```bash
uv run python -m musicascript.knowledge.schema schemas/
```

## Analysis tools bindable as `algorithms`

`ANALYSIS_TOOLS` (in `musicascript.knowledge.bindings`) names existing public functions of
`musicascript.theory`, each with a scope:

| id | scope |
|---|---|
| `theory.posttonal.isorhythm_from_track` | any tuning; styles `MEDIEVAL_STYLES` |
| `theory.rhythm.detect_isorhythm`, `theory.rhythm.augment`, `theory.rhythm.diminish` | any |
| `theory.modes.diatonic_mode`, `theory.modes.diatonic_mode_name`, `theory.modes.scale_from_ratios` | any |
| `theory.harmony.analyze_harmony`, `theory.harmony.identify_chord`, `theory.harmony.roman_numeral` | `edo12`; `COMMON_PRACTICE_STYLES` |
| `theory.hindustani.check_raga_sequence`, `theory.hindustani.validate_tala_rhythm`, `theory.hindustani.tala_check_track` | any tuning; `HINDUSTANI_STYLES` |
| `theory.pcset.prime_form`, `theory.pcset.normal_form`, `theory.pcset.interval_class_vector`, `theory.pcset.forte_number` | any (integer pitch classes, explicit modulus) |
| `theory.posttonal.pitch_classes` | `edo12`; any style |
| `theory.modes.scale_edo` | any |
| `theory.serial.row_forms`, `theory.serial.row_matrix`, `theory.serial.identify_row_form` | any tuning; `SERIAL_STYLES` |
| `theory.hindustani.raga_grammar_from_track` | `edo12`, `ratios12`, `cents12`; `HINDUSTANI_STYLES` |

## Built-in profiles

| id | kind | basis | bindings |
|---|---|---|---|
| `composer.machaut` | composer | literature | isorhythm, modes, ratio scales |
| `composer.machaut.motets` | work-group | literature | isorhythm, diminution |
| `composer.machaut.messe` | work-group | literature | isorhythm |
| `composer.bach` | composer | literature | — |
| `composer.bach.chorales` | work-group | literature + measured statistics | `common_practice.chorale.*`, `common_practice.basic` parallels, harmony analysis |
| `composer.bach.fugue` | work-group | literature | augmentation / diminution |
| `culture.hindustani` | culture | literature | rāg grammar, tāl checker, JI ratio scale |
| `culture.hindustani.raga.yaman` | work-group | literature | rāg grammar |
| `culture.hindustani.raga.bhairav` | work-group | literature | rāg grammar |
| `culture.hindustani.raga.bhimpalasi` | work-group | literature | rāg grammar |
| `composer.stockhausen` | composer | literature + composer's catalogue | — |
| `composer.stockhausen.serial` | work-group | literature | row forms / matrix, pitch-class sets |
| `composer.stockhausen.space-and-moment` | work-group | literature | — (no spatial analysis tool) |
| `composer.takemitsu` | composer | literature | octatonic / whole-tone EDO scales, pitch-class sets |
| `composer.sakamoto` | composer (late period) | composer's statements + press | — (no noise/resonance tool) |

Machaut profiles declare only medieval style tags (`ars_nova`, `medieval`, `isorhythmic`), so
binding any common-practice rule or tonal-harmony tool to them is a validation error, and the
theory engine refuses those rulesets for pieces declaring these styles (tests in
`tests/test_composer_profiles.py`).

Hindustani profiles declare `scope.tunings: [ratios12, edo12]` and the styles `hindustani`,
`hindustani_classical`, `khayal` (all in `HINDUSTANI_STYLES`, disjoint from
`COMMON_PRACTICE_STYLES` and `MEDIEVAL_STYLES`). Binding a common-practice rule or
tonal-harmony tool to them is a validation error (12-EDO and style scope), and binding a rāg
or tāl tool to a common-practice profile (e.g. `composer.bach.chorales`) is an error too; the
tools themselves refuse pieces that declare another `meta.style`. The rāg and tāl data and
checkers live in `musicascript.theory.hindustani` (svara notation, 5-limit JI svara model,
grammar rules and their limits are documented in its module docstring); the example
`examples/raga_yaman.msc` renders in that JI model (measured results in
[docs/evidence/19-hindustani-raga.md](evidence/19-hindustani-raga.md)). Tests:
`tests/test_hindustani.py`.

Twentieth/twenty-first-century profiles (#18) declare only post-war / post-tonal style tags.
`composer.stockhausen.serial` declares `[serial, integral_serialism]` (inside `SERIAL_STYLES`)
and `edo12`, so it may bind the serial row tools; every other profile is refused them, and a
common-practice profile binding them is an error. `composer.takemitsu` declares
`[post_tonal, modernist, japanese_contemporary]` and `edo12` (set-class and EDO-scale tools,
no tonal or serial tools). `composer.stockhausen.space-and-moment` and `composer.sakamoto`
declare no tuning and bind no tools: the theory engine has no analysis of spatial
trajectories, moment segmentation, noise or resonance, and these claims are descriptive.
Examples written from these principles (not imitations of any work) are
`examples/stockhausen_principles.msc`, `examples/takemitsu_principles.msc` and
`examples/sakamoto_principles.msc` (render metrics in
[docs/evidence/18-20c-profiles.md](evidence/18-20c-profiles.md)). Tests:
`tests/test_20c_profiles.py`.

The chorale statistics are produced by `scripts/knowledge/derive_bach_chorale_stats.py` from
the music21 corpus (optional extra `corpus`, ADR-0007) and committed only as aggregates in
`src/musicascript/knowledge/data/derived/bach-chorales-music21.json`:

```bash
uv sync --extra corpus
uv run --extra corpus python scripts/knowledge/derive_bach_chorale_stats.py \
    --out src/musicascript/knowledge/data/derived/bach-chorales-music21.json   # regenerate
uv run --extra corpus python scripts/knowledge/derive_bach_chorale_stats.py \
    --out src/musicascript/knowledge/data/derived/bach-chorales-music21.json --check
```

The computation itself (`musicascript.knowledge.chorale_stats`) uses the project's own theory
tools and is tested on a synthetic fixture without music21. A test checks that the numbers
quoted in the chorale claims equal those in the derived file.

## Limitations

- Built-in profiles exist for Machaut and Bach (#17), the Hindustani rāg/tāl system (#19) and
  Stockhausen, Takemitsu and late Sakamoto (#18).
- Rule bindings are validated for existence, kind and scope, but the loader does not yet
  *select* rulesets for a piece from a profile; that wiring belongs to the agent/theory work.
- There is no generator algorithm registry populated yet; `implemented` bindings resolve only
  to the fixed analysis-tool table.
- `parent` is a reference only; claims are not inherited.
- The loader checks that every cited id exists in a registry; it cannot check that a source
  actually supports a claim. That remains a human review step for each profile PR.

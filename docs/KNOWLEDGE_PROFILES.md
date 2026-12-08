# Knowledge profiles (MS-034)

`musicascript.knowledge` defines the **format** and the **loader** for composer, period,
work-group and culture profiles (PRODUCT_SPEC §A). It ships no real profile yet: the
composer and culture profiles are issues #17–#19. It depends only on `theory`, `ir` and
`tuning`, never on `lang` or `runtime` (checked by a test).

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
    notes: ...
```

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
      algorithms:             # optional generator bindings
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
- an algorithm marked `implemented` is not registered (`register_algorithm`); `planned` ones
  are reported as warnings. No generator registers algorithms yet, so only `planned` validates
  today;
- an unknown `parent` or a parent cycle, duplicate claim ids, duplicate profile/source ids, bad YAML, structural
  errors (missing fields, unknown keys, bad patterns).

## CLI

```bash
uv run musica profiles list [--json]             # built-in + plugin profiles
uv run musica profiles show <id>                 # profile + resolved sources (JSON)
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

## Limitations

- Format and loader only; no built-in profile exists yet (#17–#19).
- Rule bindings are validated for existence, kind and scope, but the loader does not yet
  *select* rulesets for a piece from a profile; that wiring belongs to the agent/theory work.
- There is no generator algorithm registry populated yet; `implemented` bindings cannot pass.
- `parent` is a reference only; claims are not inherited.
- The loader checks that every cited id exists in a registry; it cannot check that a source
  actually supports a claim. That remains a human review step for each profile PR.

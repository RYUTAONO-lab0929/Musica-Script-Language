# Evidence: DoD 27 docs review

The number in the file name is the Definition of Done row, not an issue number.

Date: 2026-12-09, against `main` at `191a5a1`. Checked: README, docs/ARCHITECTURE.md, docs/LANGUAGE_SPEC.md,
docs/MUSIC_IR_SPEC.md, `musica --help` and `musica COMMAND --help`, and `schemas/openapi.json`.

## What was checked

| Check | Result |
|---|---|
| README install steps | ran on a fresh clone, all pass ([26-reproducible-install.md](26-reproducible-install.md)) |
| README CLI table vs `musica --help` (17 subcommands) | 8 listed before; `validate`, `schema`, `compose-team`, `assets`, `plugins`, `serve`, `profiles`, `corpus` and `ref` were missing. **Fixed**: all 17 listed, options checked against each command's `--help` |
| README status line | said "v0.1 vertical slice"; theory engine, profiles, plugin runtime and UI "in progress". **Fixed**: pre-release, with the parts that are not verified named (commercial plugins on a real machine, Ableton Live) |
| README UI start | not in the README (only in `ui/README.md`). **Fixed**: added, with the Node.js 22+ requirement from `ui/package.json` |
| ARCHITECTURE API table vs `schemas/openapi.json` (22 paths) | every path is documented. Two request fields were missing. **Fixed**: `plugin_fallback` on `POST /render` and `dossier` on `POST /compose` (`ComposeBody`, `RenderBody` in `api/models.py`) |
| MUSIC_IR_SPEC version | schema 0.6.0, same as `SCHEMA_VERSION` in `ir/models.py` and `schemas/music-ir-0.6.0.json` |
| LANGUAGE_SPEC version and grammar | v0.2, emits IR 0.6.0, normative grammar `grammar.lark`; the statements in the grammar (meta, tempo, meter, tuning, length, channels, speakers, let, instrument, bus, part, def, section, form, repeat, at) are all described. §7 Tooling listed 6 commands. **Fixed**: names the main ones and points to the README and `musica --help` |
| CLI help strings | no typos found; no change to `src/` |

## Gaps filed as issues

- #235: a task-oriented user guide. PRODUCT_SPEC §15 asks for user documentation, and today there are only the
  README, `ui/README.md` and developer-facing specs.
- #236: `GET /evidence` reads the leading number of DoD-row reports (`10-`, `24-` to `28-`) as an issue number.

## Assessment

The README and specs match the current code after these fixes. DoD 27 stays **partial** until the user guide
(#235) exists.

Update 2026-12-10: resolved. The user guide ([USER_GUIDE.md](../USER_GUIDE.md)) was added by PR #241
(closes #235), merged 2026-12-09, and DoD 27 is done.

# ADR-0008: Reference dossiers instead of model training

Date: 2026-12-09 · Status: accepted

## Context

The user agreed on 2026-12-09 (#154) that MusicaScript should not train or fine-tune a model
on music corpora. Instead, every composition request gets a **reference dossier**: a saved,
reusable collection of references that the agent roles read and cite. A dossier combines
four kinds of material:

1. pieces and statistics from a local corpus index over external-SSD datasets (#155),
2. cited facts from web research, cached so they are fetched once (#156),
3. files the user supplies (#156),
4. the provenance that a composition records about what it used (#157).

The user described the store as a database that keeps growing bit by bit. So it is a
library that accumulates over time, not a set of throwaway files per run.

The datasets on the SSD are mostly under CC BY-NC* licences (issue #154). Only derived
numbers, short excerpts and citations may enter the repository or a prompt. References
inform principles; they are not copied note for note.

## Decision

**No training.** Grounding happens at request time, from a dossier the user can read, edit
and reuse. The reasons:

- **Cost.** Training or fine-tuning would need paid compute, which `docs/SECURITY.md` rules
  out ("No new paid services"). A dossier needs only local files and the user's existing LLM
  access.
- **Provenance.** Every statement the agent uses can be traced to one item with its source,
  licence, retrieval time and hash. Model weights cannot attribute their output to sources.
- **Reproducibility.** A dossier has a content hash over its request and items. Recording
  that hash with a composition (#157) pins exactly which references were available. Weights
  would change with each training run.
- **Licences.** Non-commercial and share-alike terms stay attached to each item, and they
  carry over to any composition that uses it. This cannot be done for knowledge spread
  through weights. It also keeps NC material out of anything we distribute.

**Format** (`schemas/reference-dossier-0.1.0.json`, generated from the Pydantic models in
`musicascript.references.models`, with a drift test):

- A request descriptor (`target`, `composer`, `period`, `form`). The dossier id is
  `dos-` followed by the first 16 hex digits of the SHA-256 of the normalised descriptor
  (NFC, collapsed whitespace, case-folded). The same request therefore reuses the same dossier.
- Items, each of one kind: `corpus_piece`, `corpus_stat`, `web_fact` or `user_file`. Each
  item has:
  - a source: a dataset id plus a path relative to that dataset's root, a URL, or a bare
    file name for user files;
  - a licence with explicit `non_commercial` and `share_alike` flags (plus `no_derivatives`
    and `attribution_required`);
  - `retrieved_at` as an aware timestamp, and `sha256` where applicable;
  - a short excerpt or derived features;
  - a confidence.
- `corpus_piece` is defined generically, as a dataset id, a relative path and a features
  dict. That way the corpus index (#155, `musicascript.corpus`) can fill it without either
  package importing the other.
- **Stable item key.** An item's id is `ref-` followed by 24 hex digits of the SHA-256 over
  (kind, canonical source, content hash). The content hash is the item's `sha256` (of the
  file or page) when one is given. Otherwise it is a hash of the item's excerpt and features.
  The same reference gets the same id everywhere, and that is how deduplication works.
- `content_hash` is computed over the format version, the normalised request and the items
  sorted by id. Timestamps are excluded, so rebuilding the same dossier reproduces the hash.
- `licence_summary` is the union of the flags of all items, and it records which items set
  each flag. `composition_licence(dossier, used_ids)` returns the flags a composition
  inherits. #157 must store that result with the composition.
- The loader recomputes and checks every derived value: item ids, the dossier id,
  `content_hash` and `licence_summary`. A hand edit that makes them inconsistent is
  reported. These are integrity checks, not authenticity checks. Licence flags are
  user-editable data, and a consistent edit that loosens a flag in an item file is
  accepted. The store limits the damage: a dossier's own copy never loses a flag when
  the item is appended again, and saving merges in the pool's stricter flags.

**Storage: JSON files, not SQLite.** The root is configurable. It is resolved in this order:
an explicit `--root`, then `$MUSICASCRIPT_REFERENCES`, then `<MUSICASCRIPT_HOME>/references`.
The default is `~/.musicascript/references/`, and a path on the SSD is allowed. Inside the
root:

```
dossiers/<dossier-id>.json   one self-contained dossier per request
items/<item-id>.json         shared item pool, content-addressed
```

JSON files were chosen over a small SQLite database for these reasons:

- **The user reviews and edits dossiers** before composing (#156). A sorted, indented JSON
  file can be read, diffed and edited directly. Edits are validated on the next load.
- **Self-contained dossiers.** One file can be copied next to a composition, attached to a
  report or archived. It still validates on its own, and its hash means the same thing on
  another machine.
- **Deduplication needs no index.** Both ids are derived from content, so "do we already
  have this?" is a file-existence check.
- **No migrations, standard library only.** `format_version` lives in each file. A new
  version can be read next to old files without a schema migration.
- Queries over many pieces are the corpus index's job. That index is stored in SQLite (#155).
  The dossier library holds at most a few thousand curated items per request (`MAX_ITEMS`),
  so scanning directories is cheap.

Items are stored twice: inside each dossier, and once in the pool. This keeps every dossier
self-contained, and the pool lets other dossiers reuse an item without fetching it again.
Writers take an exclusive `flock` on `<root>/.lock`, and every write is atomic (a temporary
file, then `os.replace`). Licence restrictions only ever accumulate: if the same item is
stated again with a stricter licence, the stricter flags are merged in, and a looser
statement never removes a flag.

**No absolute local paths.** Dataset paths must be relative and normalised (no `..`, no
leading `/` or `~`, no drive letters or backslashes). User files are named by file name
only. Every string in an item or request is checked for absolute-path patterns
by shape rather than by a list of known directories: any `/`-rooted token with two or
more segments outside a URL, `~/…`, `$HOME/…`, `%VAR%\…`, `C:\…`, UNC paths and
`file:` URLs. The check is pattern-based and errs on the side of rejecting. The store
refuses `dossiers/`, `items/` and `.lock` when they are symlinks, and it refuses a
root inside a MusicaScript checkout, so dossiers and dataset content cannot end up in git.

## Consequences

- REF-2, REF-3 and REF-4 (#155–#157) build on this format: the corpus index fills
  `corpus_piece` and `corpus_stat` items, the builder adds `web_fact` and `user_file` items
  and reuses the dossier for a repeated request, and the agent cites item ids and records
  `id`, `content_hash` and `composition_licence(...)` with each composition.
- **Obsidian view (planned, #158).** The user wants to browse the library as an Obsidian
  vault. That will be a separate, read-only export over this store; it never writes back
  into `dossiers/` or `items/`. The format already supports it:
  - every dossier and item has a stable, filesystem-safe name (`slug`, which is its id);
  - every dossier and item has a readable `display_title`;
  - composers (`request.composer`, item `composer`) and datasets (`source.dataset`) are
    plain fields that can become `[[wikilinks]]`, and `safe_slug()` turns such names into
    link-safe note names;
  - each item has a `generated` flag that tells machine-written items (from the builder or
    indexer) from items a person added. The export can mark its own notes in the same way
    to keep them apart from the user's notes.
- `musica ref list | show | new | add-item` covers inspection and manual additions. The
  builder (`musica ref build`) belongs to #156.
- A web quote is limited to 15 words (from #156) and 120 characters. Words are runs of
  letters and digits, so hyphens and invisible characters separate words, and Han,
  kana and hangul count one word per two characters. Any excerpt is limited to 400
  characters.
  Features are limited to 16 KiB of JSON per item, which keeps note-level content out.
- Because item ids depend on the content hash, an item whose file changes gets a new id.
  The old item is not deleted, since the library only accumulates. Pruning is not part of
  0.1.0.
- The stable id does not cover metadata such as confidence or features when a file hash is
  given. Re-adding an item with different metadata keeps the existing values, and the
  difference is reported. To revise an item, edit its file.
- Locking uses `fcntl`, so it works on macOS and Linux, the platforms the project supports
  and runs CI on.

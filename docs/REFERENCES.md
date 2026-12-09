# Reference dossiers

MusicaScript does not train a model on music corpora. For each composition request it keeps
a **reference dossier**: a saved, reusable set of references, each with its own provenance
and licence. Dossiers live in a library that grows over time. A request that was seen before
reuses its dossier, and an item that is already stored is never fetched again. The decision
and its reasons are in [ADR-0008](adr/0008-reference-dossiers-instead-of-training.md). The
format is `schemas/reference-dossier-0.1.0.json`, and the code is `musicascript.references`.

Related issues: #154 (this format and the store), #155 (corpus index), #156 (dossier builder
with web research and user files), #157 (agent integration and provenance), and #158
(Obsidian vault view, planned).

## Where the library lives

The root is resolved in this order:

1. `musica ref --root DIR ...`, or `ReferenceStore(root)` in Python;
2. `$MUSICASCRIPT_REFERENCES`, for example a folder on an external SSD;
3. `<MUSICASCRIPT_HOME>/references`, which defaults to `~/.musicascript/references/`.

```
<root>/dossiers/<dossier-id>.json   one self-contained dossier per request
<root>/items/<item-id>.json         shared item pool (one file per reference)
<root>/.lock                        writers hold an exclusive lock while writing
```

The store refuses a root inside a MusicaScript checkout, so dossiers and dataset content
never end up in git. Files are sorted, indented JSON that you can read and edit. Every load
re-validates the file, so an edit that breaks an id, hash or licence summary is reported
as an error.

## Dossier

| Field | Meaning |
|---|---|
| `format_version` | `"0.1.0"` |
| `id` | `dos-` + 16 hex digits of SHA-256 over the normalised request (NFC, collapsed whitespace, case-folded). Same request → same dossier |
| `request` | `target` (piece or style), `composer`, `period`, `form`. At least one is required |
| `created_at`, `updated_at` | Timezone-aware timestamps (not part of the hash) |
| `items` | References, unique and sorted by id (at most 5000) |
| `content_hash` | SHA-256 over format version, normalised request and items. Equal hash = same references |
| `licence_summary` | Union of the licence flags of all items, plus `restricted_by`: which items set each flag |

## Items

| Field | Meaning |
|---|---|
| `id` | `ref-` + 24 hex digits of SHA-256 over (kind, source, content hash). The content hash is `sha256` when given, otherwise a hash of `excerpt` and `features` |
| `kind` | `corpus_piece`, `corpus_stat`, `web_fact`, `user_file` |
| `source` | `{"type": "dataset", "dataset": ID, "path": REL}`, `{"type": "url", "url": ...}` or `{"type": "user", "filename": NAME}` |
| `license` | `id` as the provider states it, and explicit `non_commercial` and `share_alike` flags. Optional: `no_derivatives` (default false), `attribution_required` (default true), `notes` |
| `retrieved_at` | When the source was actually accessed (timezone-aware) |
| `sha256` | Hash of the underlying file or page, where applicable (required for `user_file`) |
| `excerpt` | A short excerpt, at most 400 characters. A `web_fact` quote is at most 15 words |
| `features` | Derived numbers or labels, at most 16 KiB of JSON and 8 levels deep. No note-level content |
| `confidence` | `high`, `medium`, `low` |
| `title`, `composer` | Optional plain display fields |
| `generated` | `true` if a machine (builder or indexer) wrote the item, `false` (the default) if a person did |

Rules by kind:

- `corpus_piece` needs a dataset source with a `path`.
- `corpus_stat` needs a dataset source; `path` is optional and is left out for whole-dataset
  statistics.
- `web_fact` needs a URL and a quote.
- `user_file` needs a bare file name and the file's `sha256`.
- Every item needs an excerpt or features.

`corpus_piece` is deliberately generic (a dataset id, a relative path and features). The
corpus index (#155) fills it without this package depending on that one.

### No absolute local paths

- A dataset path is relative to the dataset root. It uses POSIX separators and has no `..`,
  `.` or empty segments, no leading `/` or `~`, no drive letter and no backslash.
- A user file is recorded by file name only.
- Every string in an item or request, including feature keys and values, is checked for
  absolute-path patterns (`/Users/…`, `/Volumes/…`, `/home/…`, `~/…`, `C:\…`, UNC
  paths, `file:` URLs). A match is rejected.

## Deduplication and appending

- Adding an item whose id already exists is a **duplicate**: nothing is rewritten.
- If the new statement of the same item has **stricter licence flags**, they are merged in
  (**merged**). Licence restrictions only ever accumulate; a looser statement never clears
  a flag.
- Other differences (excerpt, features, confidence, title, composer, `generated`,
  `retrieved_at`) keep the existing values, and the difference is reported in the note.
  To revise an item, edit its file.
- Appending to a dossier also stores the items in the pool. Another dossier can then reuse a
  pooled item (`store.load_item(id)`) without fetching it again.

```python
from musicascript.references import ReferenceItem, ReferenceStore, RequestDescriptor

store = ReferenceStore()  # resolves the root as above
dossier, created = store.open_dossier(RequestDescriptor(composer="...", form="..."))
item = ReferenceItem.create(kind="corpus_stat", source={"type": "dataset", "dataset": "..."},
                            license={...}, retrieved_at="...", features={...},
                            confidence="medium", generated=True)
dossier, report = store.append(dossier.id, [item])
```

## Licence propagation

`licence_summary(items)` sets a flag if any item sets it, and records which items set it.
A composition must record `composition_licence(dossier, used_item_ids)`, which gives the
flags of exactly the items it used. An unknown id raises an error, so nothing is cited with
an unknown licence. Wiring this into the composition record belongs to #157. The flags
are engineering metadata taken from each provider's stated terms, not legal advice.

## CLI

```bash
musica ref new --composer "..." --form "..."        # open or reuse the dossier; prints id
musica ref add-item items.json --dossier dos-...    # JSON object or array; '-' = stdin
musica ref add-item items.json                      # shared pool only
musica ref list [--json] [--items]
musica ref show dos-... | ref-...                   # validated JSON
```

Items in `add-item` input may leave out `id`; it is derived. If an `id` is given, it is
checked. The output names ids only, never the library's location. Exit codes: 0 = ok,
1 = not found or invalid, 2 = usage error.

## Browsing as notes (#158, planned)

A read-only Obsidian export over this store is planned for #158 and is not part of this
format version. The format is ready for it:

- `slug` (the id) is a stable, filesystem-safe note name;
- `display_title` gives a readable heading;
- `request.composer`, item `composer` and `source.dataset` are plain fields that can become
  `[[wikilinks]]`, and `safe_slug()` makes such names link-safe;
- `generated` separates machine-written items from the user's own.

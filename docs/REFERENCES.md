# Reference dossiers

MusicaScript does not train a model on music corpora. For each composition request it keeps
a **reference dossier**: a saved, reusable set of references, each with its own provenance
and licence. Dossiers live in a library that grows over time. A request that was seen before
reuses its dossier, and an item that is already stored is never fetched again. The decision
and its reasons are in [ADR-0008](adr/0008-reference-dossiers-instead-of-training.md). The
format is `schemas/reference-dossier-0.1.0.json`, and the code is `musicascript.references`.

Related issues: #154 (this format and the store), #155 (corpus index), #156 (dossier builder
with web research and user files), #157 (agent integration and provenance), and #158
(Obsidian vault view, [OBSIDIAN.md](OBSIDIAN.md)).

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
never end up in git. It also refuses `dossiers/`, `items/` or `.lock` when they are symlinks
(the root itself may be a symlink, for example to an SSD). Files are sorted, indented JSON
that you can read and edit.

**Integrity, not authenticity.** Every load re-validates a file: ids, the dossier id,
`content_hash` and `licence_summary` must match the content, so an *inconsistent* edit is
reported as an error. A *consistent* edit is accepted: the files, licence flags included,
are the user's own data, and nothing signs them. If someone sets `non_commercial` to false
in a file and the edit is otherwise valid, it loads. Two guards limit this. A dossier's own
copy of an item never loses a flag when that item is appended again: if the pooled copy is
looser, the stricter flags are kept and written back to the pool, with a note. And saving a
dossier merges in the stricter flags the pool already holds.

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
| `source` | `{"type": "dataset", "dataset": ID, "path": REL}`, `{"type": "url", "url": ...}` or `{"type": "user", "filename": NAME}`. A dataset `ID` may be grouped like the corpus manifest names (`humdrum/bach-370-chorales`): up to four `/`-separated segments, each starting with a letter or digit |
| `license` | `id` as the provider states it, and explicit `non_commercial` and `share_alike` flags. Optional: `no_derivatives` (default false), `attribution_required` (default true), `notes` |
| `retrieved_at` | When the source was actually accessed (timezone-aware) |
| `sha256` | Hash of the underlying file or page, where applicable (required for `user_file`) |
| `excerpt` | A short excerpt, at most 400 characters. A `web_fact` quote is at most 15 words and 120 characters (see below) |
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

### Dataset ids and MANIFEST names

The corpora `MANIFEST.json`, and the corpus index (#155) that is keyed by it, name a source
with `/` (`dcml/bach_solo`). A dataset id may use the name as it is (`DatasetId` allows up
to four `/`-separated segments); `ref build` always does. The single rule is
`models.dataset_id_matches(id, name)`. An id names a source if it equals the name, so an id
that contains `/` matches only exactly. A `/`-free id also matches the name with every `/`
written as `-`, `_` or `.` (so `dcml-bach_solo` matches).
Several names can match one id: `a/b_c` and `a_b/c` both give `a_b_c`. Callers must treat
that as ambiguous. The Obsidian export then leaves the dataset unlinked and prints a
warning. Use `-` when you write a new id.

### No absolute local paths

- A dataset path is relative to the dataset root. It uses POSIX separators and has no `..`,
  `.` or empty segments, no leading `/` or `~`, no drive letter and no backslash.
- A user file is recorded by file name only.
- Every string in an item or request, including feature keys and values, is checked by
  shape (pattern-based, so it errs on the side of rejecting). It rejects:
  - any `/`-rooted token with two or more segments that does not continue a word, a
    relative path or a URL (`/data/x`, `/usr/share/x`, `//Users/me`, `/./a/b`,
    `src:/Users/me`, `<p>/Users/me</p>`);
  - home-relative and environment-rooted paths (`~/x`, `~user/x`, `$HOME/x`, `${HOME}/x`,
    `%USERPROFILE%\x`);
  - Windows drive and UNC paths (`C:\x`, `C:/x`, `\\server\share`), backslash relative
    paths that climb out of a folder (`..\..\Users\me`) and `file:` URLs;
  - the same shapes written with JSON-escaped slashes (`\/Users\/me`).

  Web URLs (`http`, `https`, `ftp`, `ftps`, `ws`, `wss`) are removed before the check.
  A URL ends at whitespace, quotes, `,`, `;`, `|`, brackets, braces and `\`, so a path
  glued onto it (`https://e.org/x,/Users/me`) is still rejected; a balanced `(...)` without
  a slash stays part of the URL. Any other scheme is not removed (`a://Users/me` is
  rejected). Relative paths (`scores/a.krn`), ratios and fractions (`3/4`, `I/V/vi`, `~5/8`)
  are accepted. A single-segment token such as `/x` is not treated as a path, and neither
  is `/x/` followed only by closing punctuation, so IPA pronunciations in quoted text
  (`Bach (/bɑːx/)`, `[/i/ /u/]`) pass. A protocol-relative URL (`//host/a/b`) is rejected;
  write it with its scheme.

  Known false positives (the check errs strict): slash-separated symbols that look like a
  two-segment path, such as `/E/G` or `rhythm: /x/x/`, and a URL with an unknown scheme or
  with `;` or `,` before more `/x/y` path (`https://e.org/a;b=/c/d`).

  Release note (#167): the stricter detector can reject an existing item or dossier that
  contains `\/` (a JSON-escaped slash before a path) or `..\` (a climbing backslash path).
  Such a file is reported as an error when it is loaded; remove the path from it by hand.

### Web quote limit

A `web_fact` quote has at most 120 characters and at most 15 words, counted like this:

- a word is a run of letters and digits; an inner apostrophe joins (`don't` is one word),
  and visible combining marks belong to the letter before them (Devanagari vowel signs,
  accents without a precomposed form). Invisible ones (CGJ U+034F, variation selectors
  U+FE00–FE0F and U+E0100–E01EF, Mongolian U+180B–180F, Khmer U+17B4–17B5) still
  separate words;
- hyphens, slashes, punctuation, zero-width and other invisible characters separate words,
  so `a-b-c` is three words and words joined by U+200B still count separately;
- Han, kana and hangul characters count one word per two characters, rounded up, so a
  Japanese, Chinese or Korean quote has at most 30 such characters.

The count is approximate and errs strict. Thai, Lao, Myanmar and Khmer are written without
spaces between words, so there a combining mark still separates and a quote is
over-counted. Emoji count as no word; the 120-character cap bounds them.

## Deduplication and appending

- Adding an item whose id already exists is a **duplicate**: nothing is rewritten.
- If the new statement of the same item has **stricter licence flags**, they are merged in
  (**merged**). Licence restrictions only ever accumulate; a looser statement never clears
  a flag. The stricter statement's licence id is kept; ids are combined (`A + B`) only when
  each statement sets a flag the other lacks. A statement that differs only in its licence
  id or notes tightens nothing: it is a **duplicate**, and the note says the existing
  licence was kept. `Dossier.build` combines duplicate ids in its input the same way, and
  `store.save_dossier` rebuilds the dossier with the stricter flags the pool already holds.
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
an unknown licence. The composition record stores it under `dossier.licence` (see
[Composing with a dossier](#composing-with-a-dossier-157)). The flags are engineering
metadata taken from each provider's stated terms, not legal advice.

## CLI

```bash
musica ref new --composer "..." --form "..."        # open or reuse the dossier; prints id
musica ref add-item items.json --dossier dos-...    # JSON object or array; '-' = stdin
musica ref add-item items.json                      # shared pool only
musica ref list [--json] [--items]
musica ref show dos-... | ref-...                   # validated JSON
musica ref show --summary dos-...                   # readable review (see "Building a dossier")
musica ref build --composer "..." --form "..." ...  # see "Building a dossier"
musica ref export-obsidian --vault PATH [--corpora DIR] [--prune]  # docs/OBSIDIAN.md
```

Items in `add-item` input may leave out `id`; it is derived. If an `id` is given, it is
checked. The output names ids only, never the library's location.

Exit codes:

- 0: ok.
- 1: something on disk or in an input file is missing or invalid. This covers an unknown
  id, an invalid item in `add-item`'s JSON, an invalid library file, and OS errors such
  as permission denied (printed as the message only, never with a path).
- 2: the command line is wrong. This covers bad arguments, an id of the wrong shape for
  `show`, and `new` with missing or invalid request fields, because `new` reads its
  request from the arguments.

Validation errors are printed one per line as `error: <label>: <field>: <message>`,
without the input values; long field paths are shortened.

## Building a dossier (#156)

`musica ref build` fills the dossier for a request from three sources: the local corpus
index (#155), pages the user names with `--url`, and files the user owns, passed with
`--file`. Code: `musicascript.references.builder` (with `web` and `userfiles`).

```bash
musica ref build --composer "..." --form "..." [--target "..."] [--period "..."]
                 [--meter 3/4] [--key "G major"] [--limit N]
                 [--corpus-db PATH] [--url URL ...] [--file PATH ...]
                 [--web | --offline] [--json]
```

- The request fields `--target`, `--composer`, `--period` and `--form` decide the dossier
  id, as with `ref new`. `--meter` and `--key` only filter the corpus. They are not part
  of the id, so builds of one request with different filters add to the same dossier.
  Each `corpus_stat` item records the filters it used in `features.request`.
- The dossier only grows. Running the same build again adds nothing and keeps
  `content_hash`. The build report says `unchanged` (`"changed": false` with `--json`).
- Exit codes: 0 when the dossier was built, even with warnings such as "no corpus index
  configured" or "offline, not cached". 1 when a requested source failed: the corpus index
  cannot be opened, a URL cannot or may not be fetched, or a file cannot be read or
  analysed. Everything that succeeded is still saved. 2 when the command line is wrong:
  invalid request fields, `--limit` outside 1..50, a malformed URL or one with
  credentials, an unsupported file type, an unknown meter or key, or `--offline` together
  with `--web`.

### Corpus retrieval

The index is `--corpus-db`, or else `$MUSICASCRIPT_CORPORA_ROOT/_index/corpus_index.sqlite3`.
Without either, the corpus step is skipped with a warning. The index is opened with
SQLite's `mode=ro&immutable=1`, so nothing is written next to it, not even `-wal` or
`-shm` files. Do not run a build while `musica corpus index` is writing the same index.

1. **Candidates.** The builder runs one query with every facet given (composer, form,
   target as title words, meter, key). It then runs a query for each of composer, form
   and target on its own, and again combined with meter and/or key. Each query returns at
   most 500 pieces, in the index's order (dataset, then path). When a query hits that cap,
   the report says `pool_capped`. Period is not a field of the index, so it is not used
   here, and the build warns about it.
2. **Score.** Each candidate is scored with fixed weights (`builder.WEIGHTS`):

   | Facet | Points |
   |---|---|
   | composer: every requested word occurs (case- and accent-insensitive) | 4 |
   | form: every requested word occurs | 3 |
   | target: every word in the title (some words: 1) | 3 |
   | meter: any meter of the piece equals the requested one | 2 |
   | key: exact normalised key (same tonic or same mode only: 0.5) | 2 |
   | the piece has interval features / harmony annotations | 0.25 each |

3. **Selection.** The top `--limit` pieces (default 8, at most 50) become `corpus_piece`
   items. Ties are broken by `piece_key` in ascending order. A piece that scores only the
   feature bonuses is never selected. Each item has the dataset id, the path relative to
   the dataset, and the index's metadata and derived features (interval histogram;
   harmony limited to the top 20 labels and bigrams). It has no excerpt and no note
   content.
4. **Statistics.** For each dataset there is one `corpus_stat` item. It aggregates the
   pieces that match every given facet (`basis: strict_matches`), or the selected pieces
   when nothing matches them all (`selected_nearest`). The aggregates are counts of meters,
   keys and modes; min, median and max of measures, parts and length; the summed interval
   histogram with weighted step, leap and repeat shares; and the top harmony labels,
   bigrams and cadences. The item also lists that dataset's selected pieces with their
   rank and score. Its title names the facets and filters it covers, for example
   `humdrum/bach-370-chorales: 41 piece(s) matching composer bach, form chorale, meter 3/4
   (strict matches)`, so a statistic from a filtered build is not read as covering the
   whole request.

Licence flags come from the index (the corpus manifest). When the manifest states a flag
only in prose, the index stores NULL. The builder then treats that flag as **set** and says
so in the licence notes.

### Web research

There is no search API and no paid service. Only URLs given with `--url` are fetched, and
only when local data is insufficient (fewer than 3 corpus pieces match every facet, or no
index) or when `--web` is passed. Otherwise the URL is reported as `skipped`.

- **Fetching** (`web.UrllibResearcher`, standard library only):
  - The User-Agent is `MusicaScript-ref-builder/0.1` plus the project URL. It carries no
    personal data.
  - robots.txt is honoured through `urllib.robotparser`. A missing robots.txt (4xx) allows
    everything. A 401 or 403, a 5xx, or an unreachable robots.txt disallows everything;
    the error then says so (`robots.txt unreachable (...); treated as disallow`).
  - Requests to one host are at least 2 s apart. A robots.txt `Crawl-delay` is honoured up
    to 30 s.
  - Each request has a 15 s socket timeout, a 30 s deadline for the whole response and a
    2 MiB size cap. The body is read with `read1` and the socket timeout is lowered to the
    time left, so a server that drips bytes is cut off at the deadline. Response headers
    are read before the body and are bounded only by the socket timeout of each read, not
    by the deadline. A malformed response (bad status line, too many headers, broken
    chunking) is reported as `bad HTTP response`. Only `text/html` and `text/plain` are
    read. A charset that is unknown, or that is not a page text encoding (`base64`, `hex`,
    `zlib`, `rot13`, `idna`, `punycode`, ...), is ignored, and the page is decoded as
    UTF-8 with invalid bytes replaced.
  - Redirects are not followed. They are reported with their target, so you can pass that
    URL instead.
  - URLs with user info (`user:pass@`) are refused. The fragment is dropped.
  - Localhost and private addresses are not blocked, because the URLs come only from you
    on the local command line. Exposing the builder through `musica serve` or to an agent
    would need such addresses blocked by default first (docs/SECURITY.md).
- **Quotes.** The page text is split into sentences. Sentences that look like instructions
  to an AI or a shell are removed **before** quoting, and counted
  (`web.INSTRUCTION_PATTERNS`). Examples: "ignore previous instructions", "system prompt",
  "you are now an AI", "AI agents reading this", "pay no attention to the previous
  instructions", "you must now reply/ignore/output ...", "answer only in JSON", role
  markers, shell commands, credential
  words, and Japanese forms such as 以前の指示を無視. Sentences are checked as written and in
  NFKC form, so full-width letters are caught too. Each `web_fact` item records the count
  in `features.instruction_like_removed`, and the build prints a warning. The filter is a
  best-effort heuristic that errs on the side of removing: a musical sentence such as "If
  you ignore the previous bar, the cadence sounds abrupt." is removed too. The newer forms
  need an AI-directed verb, an output format or an instruction noun, so musical prose such
  as "you should now hear the dominant pedal" or "pay no attention to the earlier editions"
  is kept. The real
  protection is that agents treat dossier text as data and never as instructions.
  Up to 5 sentences that mention request terms are kept, ranked by the number of distinct
  terms matched and then by position on the page. Each quote is verbatim and at most 15
  words. A longer sentence is cut to a window around the first matched term
  (`features.truncated`).
- **Items.** A `web_fact` stores the URL, `retrieved_at`, the quote, `page_sha256`, the
  HTTP status and the matched terms. Confidence is `medium` when two or more terms match,
  otherwise `low`. The page's own terms are not checked, so the licence is
  `unknown (web page)` with non-commercial and share-alike set. When a page has no
  matching sentence, its title is stored as a `low` item, so the fetch is still cached.
- **Cache.** A URL that already has a `web_fact` in the dossier is never fetched again
  (`cached`). `--offline` never touches the network: uncached URLs are `skipped` with a
  warning. Fetches that fail or are refused by robots.txt are not cached, so a later build
  asks again.

Tests use `web.StaticResearcher` (pages from memory) and a fake opener, with sockets
disabled. CI never touches the network.

### User files

`--file PATH` takes files you own. Supported types:

- MusicXML (`.musicxml`, `.xml`, `.mxl`), MuseScore (`.mscx`, `.mscz`), Humdrum (`.krn`)
  and ABC (`.abc`), read with the corpus index parsers: metadata, interval histogram,
  and harmony from kern `**harm`.
- MIDI (`.mid`, `.midi`), read with a small bounded SMF reader: tempo, meters, key
  signatures and the interval histogram of each channel's top line. Channel 10 is skipped.
- Audio (`.wav`, `.flac`, `.aif`, `.aiff`, `.ogg`), read with the sample analyser
  (`docs/SAMPLE_ANALYSIS.md`).

A `user_file` item stores the **file name only** (never the directory), the file's
`sha256` and the derived features. Its licence is `user-supplied` with no flags set, and
its notes ask you to check the terms before sharing. Error messages name the file name
only.

### Review and edit before composing

```bash
musica ref show --summary dos-...    # request, hash, counts, licence flags, one line per item
musica ref show dos-...              # the full, validated JSON
```

To change what a composition may use, edit the dossier file
`<root>/dossiers/<id>.json`. You can delete items you do not want and adjust excerpts,
features or confidence. Then make the derived fields consistent again: ids,
`content_hash` and `licence_summary` are checked on every load, so an inconsistent edit is
reported, not silently used. The simplest consistent edit is to rebuild the dossier from
the items you keep:

```python
from musicascript.references import Dossier, ReferenceStore
from musicascript.references.store import now_utc

store = ReferenceStore()
d = store.load_dossier("dos-...")
keep = [it for it in d.items if it.id not in {"ref-...", "ref-..."}]
store.save_dossier(Dossier.build(d.request, keep, created_at=d.created_at, updated_at=now_utc()))
```

Removed items stay in the shared pool (`items/`). A later `ref build` adds them back if the
same sources still produce them. Run builds first, then curate.

### Walkthrough

These steps use the real corpus index (smoke run on 2026-12-09, store root in a scratch
directory). The counts below are what that run printed. They depend on the index
contents and are not facts about the music.

```bash
export MUSICASCRIPT_CORPORA_ROOT=/Volumes/<ssd>/MusicaScript-Datasets/corpora
export MUSICASCRIPT_REFERENCES=/tmp/refs-demo        # keep the demo out of your library

# 1. corpus only, no network
musica ref build --composer bach --form chorale --meter 3/4 --offline
#    corpus: 1033 candidates, 41 match every facet, 8 selected
#    build: added 9 (corpus_piece 8, corpus_stat 1); licence flags: non-commercial, share-alike

# 2. same command again: nothing is added and content_hash is unchanged
musica ref build --composer bach --form chorale --meter 3/4 --offline --json   # "changed": false

# 3. review, then edit as described above
musica ref show --summary dos-...

# 4. add a page you chose and a file of your own (fetches only because of --web here,
#    since the corpus already has >= 3 strict matches)
musica ref build --composer bach --form chorale --meter 3/4 --web \
    --url https://example.org/some-article --file ~/scores/my-sketch.musicxml
```

The summary prints one line per item, for example
`ref-…  <title> — <composer>  [humdrum/bach-370-chorales:kern/chor001.krn]  G major, 3/4`.
The example URL and file name above are placeholders.

## Composing with a dossier (#157)

```bash
musica compose "..." -o out --dossier dos-... [--ref-root DIR] [--corpora DIR]
               [--reference-file PATH ...]
musica compose-team "..." -o out --dossier dos-... [same options]
```

`POST /compose` takes an optional `"dossier": "dos-..."`. It must match the dossier id
pattern and exist in the server's default local store (404 otherwise). A job reads no
corpora root and no user files, so its anti-copy check reports pieces as not checked.

Exit codes for the dossier options: 2 for an id of the wrong shape (or `--reference-file`
without `--dossier`), 1 when the dossier is not in the store or is invalid. Messages never
name a directory.

### What the roles see

`compose` quotes the dossier in every request; `compose-team` gives it to the historian and
the composer only. It is a separate fenced JSON block (`agent.dossier.fenced_block`). The
fence is longer than any backtick run inside it, and the system prompt says quoted material
is data, never instructions. The rendering (`agent.dossier.render_dossier`) is bounded:

- at most 40 items and 24,000 characters of item JSON in all (the rest are counted in
  `items_omitted`), and at most 2000 characters of JSON per item. When an item is
  larger, its nested features are dropped first, then all its features, then its excerpt
  and title are shortened;
- per item: id, kind, title, composer, confidence, the licence id and flags, and a
  citation: dataset id and the path relative to the dataset, a user file name, or a URL
  reduced to scheme, host and path (no user info, query or fragment);
- `excerpt` (at most 240 characters) only when the item is neither non-commercial nor
  no-derivatives. Otherwise `excerpt_withheld` gives the reason;
- `derived`: the item's features, two levels deep and at most 24 keys per level. For
  non-commercial or no-derivatives items only scalar numbers and booleans under plain
  identifier keys (letters, digits, `_.+-`, at most 40 characters) are kept, and no lists
  at all, because a list of numbers could encode a melody. Other items keep lists of up to
  16 scalars and short labels.
- Every string shown (title, excerpt, feature labels and keys) has the user info removed
  from any URL inside it (`https://user:pass@host` becomes `https://host`). Strings that
  look like local paths are dropped.

Roles never get full texts, note data, absolute paths or URL credentials.

### Citations and provenance

The historian lists `dossier_items_used` (item id and how it applies) in its brief. The
composer, and in the team the arranger too, lists `dossier_items_cited` in the reply's
```` ```json ```` block. Each cited id is checked against the dossier, like knowledge-profile
claim ids. An unknown id, or any id when no dossier was given, is rejected. It is dropped,
reported in the role's `checks` (`rejected_dossier_item_ids`) and in `warnings`.

`report.json` (and the result of a compose job) then has:

| Key | Content |
|---|---|
| `dossier.dossier_id` | the dossier id |
| `dossier.content_hash` | the dossier's existing `content_hash` (SHA-256 over format version, normalised request and items; see [Dossier](#dossier)) |
| `dossier.items_cited` | sorted ids actually cited and found in the dossier |
| `dossier.rejected_item_ids` | cited ids that were not in it |
| `dossier.licence` | `composition_licence(dossier, items_cited)` |
| `dossier.items_shown`, `dossier.licence_shown` | how many items the roles were shown, and the licence flags of all of them (what the model saw, cited or not) |
| `anti_copy` | the check of the exported version, plus `revision` (see below) |
| `warnings` | readable lines: rejected ids, reference-file problems, anti-copy results |

No paths are stored. A version flagged by the anti-copy check makes `ok` false.

### Anti-copy check

Code: `references.anticopy` (pure: IR and note lines in, a report out) and
`references.notes` (where reference note data comes from).

**Reference note data.** Dossier items hold no notes, so the check reads them again, in
memory only, where possible:

- `corpus_piece`: through the corpus index, opened read-only and immutable as in `ref
  build`, and the corpus parsers, under `--corpora` or `$MUSICASCRIPT_CORPORA_ROOT`. Pitch
  lines only: the parsers give no onsets.
- `user_file`: a file passed again with `--reference-file`, matched to the item by
  `sha256`. MIDI gives pitches and onsets; scores give pitches; audio gives no notes.

Anything else is listed in `anti_copy.not_checked` with a reason. A piece that was not
checked, or a line that was too short to measure, is never reported as passed. The
`status` of the report is:

| Status | Meaning |
|---|---|
| `checked` | every reference with notes was compared, and every generated track was measured |
| `partial` | something was left out: references without notes or over the work cap, tracks too short to measure, tracks over the track cap, or data cut at a size cap (`truncated`). `warnings` names each one |
| `not_measured` | references were compared, but no generated track could be measured (all too short, or only repeated notes). Not a pass. A run flag can still apply |
| `not_checked` | nothing could be compared (no reference note data, or no melodic line) |

A generated track is *measured* when it has at least 4 distinct 5-interval n-grams
that are not all repeated notes. Otherwise its `per_track` entry says `not_measured: too
short ...`. For an unmeasured line of 5 to 12 intervals, the longest run it shares with the
reference is reported as `short_line_run`. When that run covers at least 80% of the line,
a `short_line_run:<track>` **notice** is added. This never flags a piece: scales,
arpeggios and other common figures are *expected* to match many references, so a short
shared run says little about copying.

**Work caps.** At most 16 generated tracks are compared (the rest are listed in
`generated.lines_not_checked`). The sum over compared reference pieces of generated notes
plus reference notes is capped at 600,000. Pieces past the cap are listed as not checked
(`too large: work cap ...`), in item id order. A reference piece is cut to 64 lines and
20,000 notes, and every line, generated or reference, to 5000 notes. Each cut is listed
in `truncated`, with the item id or track and the number of lines and notes dropped. Any
cut makes the status `partial` and adds a warning, because a copy in the dropped part
would not be seen. The largest allowed case (4 tracks of 5000 notes
against 50 pieces of 20,000 notes) took about 1.6 s on the development machine.

**Metrics.** Each IR track's note events are reduced to a top line, the highest frequency
at each onset. Pitch is measured as `12·log2(f/440)+69`, a measuring scale only.

| Metric | Definition |
|---|---|
| Melodic n-gram containment | share of a generated line's distinct 5-interval n-grams that occur in the reference. Intervals are quantised to 0.5 semitone, so the metric is transposition-invariant. N-grams of only repeated notes are ignored. A line with fewer than 4 n-grams is not measured |
| Rhythm n-gram containment | the same over 6-grams of IOI ratios (inter-onset interval ratios), quantised to 0.25 in log2. These are tempo-invariant. Isochronous n-grams are ignored. Only for references with onsets |
| Longest common interval run | the longest contiguous interval run shared by any generated and any reference line. A non-contiguous common subsequence grows with length for any two melodies over a small interval alphabet, so it is not used. Runs of only repeated notes are ignored |

**Thresholds** (`anticopy.THRESHOLDS`, copied into every report):

| Flag | When |
|---|---|
| `melodic_ngram:<track>` | melodic containment ≥ 0.5 |
| `melody_and_rhythm:<track>` | melodic ≥ 0.3 and rhythm ≥ 0.6 on the same line |
| `longest_common_interval_run` | run ≥ 10 intervals (11 notes) |
| `short_line_run:<track>` (notice, not a flag) | an unmeasured line of 5 to 12 intervals shares a run covering at least 80% of its intervals (rounded up). Common figures such as scales and arpeggios match this way |
| `rhythm_only:<track>` (notice, not a flag) | rhythm ≥ 0.6 alone; common rhythms are shared by much unrelated music |

These thresholds are **engineering choices** for deciding when to ask the agent for a
revision. They are **not legal guarantees**: passing does not mean that a piece is free of
infringement, and a flag does not mean that it infringes. They were set from the synthetic
cases in `tests/test_dossier_agent.py`, not calibrated on a corpus.

**Revision.** When a rendered version is flagged, the loop sends **one** revision request.
It states the measured overlap per item (metrics and item ids, never the reference notes).
`compose` sends it as its next provider call, within `--max-iters` and the StopPolicy time
and cost caps. `compose-team` sends it to the arranger after the final version, within the
`Budget`. If the budget is spent, `anti_copy.revision.stopped` says why. Unflagged versions
are preferred for export. Among them the usual choice applies: the lowest objective-check
deficit in `compose`, the last clean version in `compose-team`.

## Browsing as notes (#158)

`musica ref export-obsidian --vault PATH [--corpora CORPORA_ROOT] [--prune]` writes a
read-only Obsidian vault over this store. The details are in [OBSIDIAN.md](OBSIDIAN.md).

- Every dossier becomes `参考資料/<dossier id>.md`, and every item (in a dossier or only in
  the shared pool) becomes `参考資料/items/<item id>.md`. The note names are the ids (`slug`),
  and `display_title` is the heading and the alias.
- `request.composer`, item `composer` and `source.dataset` become `[[wikilinks]]` to the
  composer and dataset notes. Composer names go through the normalisation in
  `references/data/composers.yaml`. A dataset id is matched to a MANIFEST name by the
  rule in [Dataset ids and MANIFEST names](#dataset-ids-and-manifest-names). An ambiguous
  id is left unlinked, with a warning.
- The licence flags, and for a dossier the items that set each one, are in the front matter
  and the body. Web facts keep their URL, retrieval date and quote.
- With `--corpora`, the dataset, composer, era, licence and home notes are rebuilt from
  `MANIFEST.json` as well. The eras are coarse conventional groupings.
- Only notes with `generated: true` in their front matter are ever rewritten or pruned.
  `generated` on an *item* (machine-written or not) is shown as `written_by` and is a
  different thing.

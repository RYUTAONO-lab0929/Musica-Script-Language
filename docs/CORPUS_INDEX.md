# Corpus index (REF-2, #155)

`musicascript.corpus` builds a local SQLite index over the symbolic-music corpora on external
storage. It is the first part of the reference-dossier design (#154–#156): the dossier builder
(REF-3) queries it for comparable pieces and derived statistics. The index grows bit by bit.
Each run only reads what is new or changed, a dataset added to the manifest is picked up on the
next run, and an interrupted run continues where it stopped.

## Where things live

| What | Where | In git? |
|---|---|---|
| Corpora (read-only) | `<root>/<dataset local_path>/...` | no |
| Manifest | `<root>/MANIFEST.json` (written by the dataset collector) | no |
| Index | `<root>/_index/corpus_index.sqlite3` (or `--db`) | no |
| Code | `src/musicascript/corpus/` | yes |

`<root>` comes from `--root` or `MUSICASCRIPT_CORPORA_ROOT`. Corpus files are only opened for
reading; the index database is the only file written. Every path in the database is relative
to its dataset directory, and error messages have the root removed. A test checks that a dump
of the database contains no absolute path.

## Commands

```bash
export MUSICASCRIPT_CORPORA_ROOT=/Volumes/<ssd>/MusicaScript-Datasets/corpora

musica corpus index                              # pass 1: metadata, all manifest sources
musica corpus index --source dcml --limit 500    # only dcml/*, parse at most 500 pieces
musica corpus index --features --limit 2000      # pass 2: derived features, bounded
musica corpus query --composer bach --meter 3/4 --key "G major"
musica corpus query --form chorale --format kern --json --features
musica corpus show "humdrum/bach-370-chorales:kern/chor001.krn"
musica corpus stats
```

- `--source` takes an exact dataset name, a prefix (`dcml` matches `dcml/...`) or a glob, and
  can be repeated.
- `--limit N` caps how many new or changed candidates are parsed in one run. Unchanged ones
  are not counted. `--limit` with `--features` caps how many pieces get features.
- Exit codes: 0 = ok; 1 = nothing found, unknown piece, or a dataset could not be scanned
  (the other datasets are still indexed); 2 = usage or setup error, including a `--source`
  that matches no manifest entry and an unreadable index database; 130 = interrupted
  (committed work is kept).
- `query`, `show` and `stats` open the index read-only (`mode=ro&immutable=1`, #192 L5), so
  they never create `-wal`/`-shm` files next to it. Do not run them while `corpus index` is
  writing the same index: an immutable reader takes no locks and does not see the WAL.

## How incremental indexing works

1. The manifest is read. Only `status: "done"` sources are used. `local_path` must be
   relative, must not contain `..`, and must stay inside the root.
2. Each dataset directory is scanned for **candidates** (`discover.py`). Hidden directories
   are skipped. No symlink is followed in either layout: the generic walk ignores symlinked
   files and directories, and every DCML path (`metadata.tsv`, each `rel_path`, each companion
   TSV) is checked with `safe_file`. That check requires a regular file inside the dataset,
   with no `..` and no symlinked component on the way to it. A DCML `piece` value is rejected
   if it contains `/` or a backslash, or is `.` or `..`. A title ending in `...` is accepted. The features pass checks the stored paths again before
   reading them. If a dataset cannot be scanned at all (for example, a malformed
   `metadata.tsv`), it is reported as failed and the run continues with the next one.
   - **DCML layout** (`metadata.tsv` with `piece` and `rel_path`): one candidate per row. The
     score is `MS3/<piece>.mscx`, with companions `harmonies/<piece>.harmonies.tsv` and
     `notes/<piece>.notes.tsv`. Metadata is read from the TSV row, so the score itself is not
     parsed. A row whose score file does not exist is not dropped: it is stored with status
     `skipped`, the error text `score file not found`, no files, and its path relative to the
     dataset (never an absolute path). It is not listed by `query`, and it shows up in the
     `skipped` count of `corpus stats`. Once the file appears, the fingerprint changes and the
     row is parsed on the next run. A row whose `rel_path` is unsafe (`..`, absolute, a symlink,
     or not a regular file) is still dropped and nothing about it is stored.
   - **Generic layout**: score files are grouped by directory and stem. `x.mscx`, `x.mxl` and
     `x.mscz` become one piece with several `formats`, and the primary format is the first
     in `mscx > musicxml > mxl > mscz > kern > abc`. A RomanText file (`*.rntxt`, or When in
     Rome's `analysis*.txt`) or a Humdrum `*.hrm` is attached to the score with the same stem,
     or to the only score in its directory. Otherwise it is indexed on its own.
3. For each file, `size` and `mtime_ns` are compared with the `files` table. If they are
   unchanged, the stored sha256 is reused. Otherwise the file is hashed. The candidate
   fingerprint is a hash of the file hashes, the DCML metadata row and the parser version.
   If the fingerprint is unchanged, the candidate is skipped without being parsed.
4. A changed or new candidate is parsed, and its rows in `pieces` are replaced. Work is
   committed every 25 candidates and at the end of each dataset. On Ctrl-C, the uncommitted
   tail is rolled back, so no half-written candidate is ever stored. The next run redoes only
   the candidates that were not committed.
5. After a complete scan of a dataset (no `--limit` stop), pieces whose files have disappeared
   are deleted, along with their `files` rows.

A file that fails to parse is stored with `status = 'error'` and a one-line message, with no
traceback. A file that is valid but holds no score (an XML file that is not MusicXML, a Humdrum
file with no `**kern` spine, a `.txt` that is not RomanText) is stored as `skipped`. Neither is
retried until the file changes or `PARSER_VERSION` is raised. Queries return only `ok` pieces.

## What is indexed per piece

`piece_key` (`"<dataset>:<relpath>"`, plus `#<n>` for one tune in a multi-tune ABC file),
composer, title, form or genre, primary format and available formats, key, key signature
(fifths), meters, number of parts and their instrument names, measures, length in quarter
notes, note count, whether harmony annotations exist, plus licence name, URL,
`non_commercial`, `share_alike` and a licence note copied from the manifest.

Only what the source states is stored:

- **Key** is stored only when the mode is given: DCML `annotated_key`, kern `*G:` / `*a:dor`,
  MusicXML `<mode>`, ABC `K:`, a RomanText key, or a companion RomanText analysis (then
  `key_source = "rntxt-companion"`; OpenScore Lieder analyses are automatic, by AugmentedNet).
  A bare key signature is stored only as `key_signature`. Major/minor is not assumed for
  chant, makam or modal repertories.
- **Form** comes from kern `!!!AGN`, ABC `R:` or SymbTr's `Form:` direction text. It is never
  guessed from titles.
- **Composer** falls back to the manifest when the dataset lists exactly one composer, or to a
  manifest composer named by a directory in the path (e.g. ASAP's `Beethoven/...`). The
  fallback is recorded in `extra.composer_from`.
- **Not parsed**: MIDI, Sibelius, PDF, audio, CSV-only annotation sets (Cantus, the Hindustani
  annotation sets) and MEI. These datasets index 0 pieces. Their licence rows are still kept.

## Derived features (pass 2)

Stored as JSON in `features`, tied to the piece fingerprint. They contain numbers and labels
only, never note sequences:

- `intervals`: histogram of melodic intervals in semitones per voice. DCML uses the notes
  TSV. MuseScore, MusicXML and kern files are parsed directly. Chords are reduced to the top
  note (MuseScore, DCML) or the first note (MusicXML, kern), and tied continuations are
  skipped. Values are 12-EDO steps for MIDI-numbered sources. Fractional MusicXML alters
  (quarter tones) are rounded to the nearest half step. Values are clipped at ±24, and the
  record includes the shares of repeated notes, steps and leaps.
- `harmony`: label counts, label-bigram counts (top 40), cadence counts (DCML only) and the
  number of key areas. Sources are DCML harmony TSVs, RomanText or kern `**harm`. Labels are
  relative to the local key.

If a file changes between the two passes, it is not read again. Its features are marked
`stale` until `corpus index` runs. Raising `features.FEATURES_VERSION` makes the next
`--features` run recompute every piece.

## Trust model and known limits

- **The corpus root is trusted.** It is expected to be owner-only (no other user can write to
  it) and read-only while indexing. The checks in `safe_file` and the generic walk protect
  against a dataset that ships symlinks or `..` paths. They do not defend against someone who
  can change the corpus root while a run is in progress.
- **Hard links cannot be told apart from regular files.** `safe_file` rejects symlinks, but a
  hard link is an ordinary directory entry for the same inode, so a hard link to a file outside
  the dataset would be read. This is another reason the root must be owner-only.
- **TOCTOU (a file swapped between the check and the read) is only mitigated.** The features
  pass checks the stored paths again before reading, and the stale detection marks features
  `stale` when a file changed since indexing. This narrows the window but does not close it.

## Python API

```python
from musicascript.corpus import connect, default_db_path, query, get_piece, stats

con = connect(default_db_path(root), create=False)
rows = query(con, composer="bach", key="G", meter="3/4", fmt="kern", limit=20, with_features=True)
```

## Resource limits

Files over 64 MiB are recorded as errors and are not read. A zip member (`.mxl`, `.mscz`)
is not inflated beyond 64 MiB, and an `.mxl` `META-INF/container.xml` beyond 1 MiB. The zip
cap was 128 MiB until #192 (L4). It now equals the plain-file cap, so a compressed score can
hand ElementTree no more XML than an uncompressed `.mscx`/`.musicxml` file can. The cap
applies to the member's declared size, and `zipfile` never returns more than that size. The
real largest member size on the SSD was not measured for this change because the SSD was not
mounted. To measure it, list the largest `.mscx`/`.musicxml`/`.xml` files and the largest
declared `file_size` inside `.mxl`/`.mscz`, without writing to the volume.

XML is parsed by `xml.etree`, which does not fetch external entities or DTDs. A document that
declares an entity (billion laughs, external entities) or has an internal DTD subset
(`<!DOCTYPE x [...]>`) is rejected before parsing, as `datasets/imslp/verify.py` does
(`musicascript.safexml`, #192 L3). A plain external DOCTYPE line, as MusicXML files carry,
is accepted. UTF-16 text files (BOM) are decoded. Other text is decoded as UTF-8, with Latin-1 as the fallback.

## Dependencies and licences

Only the standard library is used: `sqlite3`, `xml.etree`, `zipfile` and `csv`. music21 stays
an opt-in extra for `scripts/knowledge/` and is not imported from `src/` (ADR-0007). Most
corpora are CC BY-NC(-SA). The index stores metadata and derived numbers, never score content.
Anything taken from it into the repo or into prompts must carry the licence flags returned
with each piece (see #154 and docs/DATA_PROVENANCE.md).

## Smoke test on the real corpora (2026-12-09)

See the PR for #155. One full metadata pass over all 47 sources took about 3 minutes on the
external SSD. A re-run with nothing changed took about 2 seconds. The real-SSD test
(`test_real_corpora_smoke`) is `local_only` and needs `MUSICASCRIPT_CORPORA_ROOT`.

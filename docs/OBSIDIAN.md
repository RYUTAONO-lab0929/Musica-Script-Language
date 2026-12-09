# Obsidian vault view of the reference library

`musica ref export-obsidian` writes the reference library (#154, [REFERENCES.md](REFERENCES.md))
and, optionally, the corpora `MANIFEST.json` as an [Obsidian](https://obsidian.md) vault: plain
Markdown notes joined by `[[wikilinks]]`. The vault is a read-only *view*. The library and the
MANIFEST stay the source of truth, and nothing in the vault is read back into them. Issue: #158.

```bash
musica ref export-obsidian --vault PATH [--root REFROOT] [--corpora CORPORA_ROOT] [--prune]
```

- `--vault`: the vault folder. It is created if it does not exist. It must not be inside a
  MusicaScript checkout.
- `--root`: the library root (same as `musica ref --root`; default `$MUSICASCRIPT_REFERENCES`
  or `~/.musicascript/references`).
- `--corpora`: a corpora root that contains `MANIFEST.json`. With it, the dataset, composer,
  era, licence and home notes are rebuilt too, so one command rebuilds everything.
- `--prune`: delete generated notes that are no longer produced (see below).

The command prints a JSON summary (`created`, `updated`, `unchanged`, `kept`, `stale`,
`pruned`, `errors`) with vault-relative paths only. The exit code is 1 if anything could not
be read or written, otherwise 0.

## Layout

```
ホーム.md                              entry page                    (--corpora)
データ集/<category>/<dataset>.md         one note per MANIFEST source  (--corpora)
データ集/<category>/<category>.md        category index                (--corpora)
作曲家/<era>/<composer>.md              one note per composer         (--corpora)
時代/<era>.md                          composers of an era           (--corpora)
ライセンス/<licence>.md                 datasets under a licence      (--corpora)
参考資料/<dossier id>.md                one note per dossier          (always)
参考資料/items/<item id>.md             one note per item             (always)
参考資料/参考資料一覧.md                  dossiers, and items only in the shared pool
メモ/                                   your own notes; never touched
```

This is the layout of the first vault, which a one-off script built on 2026-12-09. The
dataset, composer, era and licence notes keep that script's note names, so existing links
keep working.

- **Dossier notes** show the request, the content hash, the licence flags (and which items
  set each flag), and the items grouped by kind. Composers and datasets are wikilinks.
- **Item notes** show the source: the dataset plus a path relative to the dataset root (and
  relative to the corpora root, when the MANIFEST gives it), the URL, or a bare file name.
  They also show the retrieval date, `sha256`, the licence flags, the excerpt or quote, the
  derived features, and the dossiers that use the item. Web facts always keep their URL,
  retrieval date and short quote.
- Both have front matter with `id`, `title`, `aliases`, the licence flags (`non_commercial`,
  `share_alike`, `no_derivatives`, `attribution_required`) and timestamps. Obsidian's
  properties and search can use these.
- An item that appears in several places (pool and dossiers) is shown once, with the
  strictest licence flags of all its copies.

Without `--corpora`, composer and dataset links point at the notes a previous `--corpora`
run left in the vault. A name with no such note is written as plain text, so a link never
points at a note that does not exist.

## Composer names and eras are data

Composer-name normalisation (aliases such as `Bach` → `J.S. Bach`, names to drop such as
`et al.`) and the era of each composer are in
`src/musicascript/references/data/composers.yaml`. Category labels (`dcml` →
`DCML（和声分析つき楽譜）`) and the listed file types are in `data/vault.yaml`. Edit those
files, not the code.

**The eras are coarse conventional groupings**: textbook style periods (中世, ルネサンス,
バロック, 古典派, ロマン派, 20世紀) and one tradition group (民謡・非西洋). They help you
browse. They are not a scholarly periodisation, and a composer who spans two periods is
listed in one of them. Composers that are in no era go to `その他`.

## Re-running is safe

- A note is written only if it does not exist yet, or its front matter contains the line
  `generated: true`. The front matter opens with a first line that is exactly `---` and
  closes at the next line that is exactly `---` (trailing spaces allowed; `----` does not
  close it). Anything else is yours and is never changed or deleted. That covers
  `メモ/`, notes without front matter, notes without the line, and notes with
  `generated: false`. To keep a generated note as your own, change the line to
  `generated: false`. The note is then left alone, and links to its name still reach it.
- A note whose content would not change is not rewritten. Running the command twice gives
  byte-identical files and unchanged modification times. The home page shows the
  MANIFEST's `updated_at`, not the time of the run.
- A new dossier, item or dataset only adds notes. The home page and the index notes that
  list it are updated.
- Stale generated notes (for example, an item that was removed from the library) are
  **not** deleted by default. They are reported as `stale`. `--prune` deletes them, but only
  inside the folders this run produces: `参考資料/` always, and `ホーム.md`, `データ集/`,
  `作曲家/`, `時代/` and `ライセンス/` only with `--corpora`. It never deletes in `メモ/`,
  in hidden folders such as `.obsidian` or `.trash`, or anywhere else. If a library file
  cannot be read, `参考資料/` is not pruned, so a broken file never removes a note.
- The starter notes `参考資料/はじめに.md` and `メモ/はじめに.md` are created only when
  their folder does not exist yet.
- The writer refuses any path in `メモ/` (except the starter note) or in a hidden
  top-level folder (`.obsidian`, `.trash`, ...). It refuses `.`/`..` segments and any
  symlink on the way. Writes are atomic.
- Case and Unicode normalisation: on a case-insensitive file system (macOS APFS, Windows),
  a generated note that exists in another case (`foo.md` for `Foo.md`) is the same file.
  It is rewritten and renamed to the new case, and `--prune` keeps it, because it checks
  whether the two names are the same file. On a case-sensitive file system they are two
  files, and the old one is stale.
- A dataset id that matches several MANIFEST sources (see REFERENCES.md, "Dataset ids and
  MANIFEST names") is left unlinked and reported under `warnings`. Warnings do not change
  the exit code.

## What goes into a note

- Metadata, citations and short excerpts only: never a score, a recording or a full text.
  Item excerpts are already capped by the library format (400 characters, and web quotes at
  15 words).
- No absolute local paths. Paths are relative to the corpora root or a dataset root. A
  MANIFEST string that looks like an absolute path is replaced by a placeholder. Library
  fields are already checked when the library is loaded. As a last guard, the text of every
  note, with the escapes below undone, is checked with the library's path detector before
  it is written, so an escape such as `\~` can never look like a path. A note that fails
  the check is not written and is reported.
- Text from the library and from the MANIFEST (titles, quotes, request fields, paths, file
  names, dataset notes, licence names) is put on one line per line of input and escaped:
  - a backslash goes before `` \ [ ] < > | ` * _ # = ``, so the text cannot make a link,
    tag, code span, table cell, HTML tag, emphasis or highlight;
  - `%`, `$` and `~` become `&#37;`, `&#36;` and `&#126;`. Obsidian finds `%%` comments
    and `$` formulas before backslash escapes apply, and an unclosed `%%` would hide the
    rest of the note. `~` becomes a reference because a `\~` next to another escape
    reads as `~\`, which looks like a home path;
  - `&` becomes `&amp;`, so a character reference in the text is shown as written. Without
    it, `&sol;Users&sol;me` would pass the path check but show as `/Users/me`;
  - paths and file names are written as escaped text, not as code spans. A backslash
    does not escape anything inside a code span, so `` a`[[x]]`b `` could otherwise leave
    a live link.
- URLs are written as `<...>` autolinks only if they start with `http://` or `https://`.
  Every character outside URL syntax (`<`, `>`, spaces, `[`, `]`, `|`, `` ` ``, `$`,
  non-ASCII) and every `%` that does not start an escape is percent-encoded, so the
  autolink cannot end early and cannot contain `%%`. Any other value is escaped text.
- Link aliases cannot hold escapes. In them, `[`, `]` and `|` become spaces, and `%`, `$`,
  `~` and `&` become the full-width `％`, `＄`, `～` and `＆`.
- Front-matter strings are JSON-quoted. `[[` and `]]` from the library or the MANIFEST are
  split to `[ [` and `] ]`, so a property never becomes a link.

## File names

- Dossier and item notes are named by their id (`dos-…`, `ref-…`, passed through
  `safe_slug`). Ids are stable and unique, and `aliases` carries the readable title for
  search and link completion.
- Other notes keep readable names. Characters that break file names or links
  (`\ / : * ? " < > | # ^ [ ] % $`, control characters) become `-`. Leading dots and trailing
  dots or spaces are removed, and names are capped at 200 bytes. Windows device names get
  a `_` (`CON` → `CON_`, `nul.txt` → `nul_.txt`).
- Obsidian resolves `[[name]]` across the whole vault, and macOS and Windows ignore case, so
  names are unique vault-wide, ignoring case. If two names collide (`A/B` and `A:B` both
  become `A-B`), the later one gets ` (2)`.

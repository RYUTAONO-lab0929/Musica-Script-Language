# IMSLP metadata collector

`musicascript.datasets.imslp` collects **metadata** about composers, works, scores and
recordings on IMSLP (Petrucci Music Library) for MusicaScript's composer research
(PRODUCT_SPEC §A). Data is written to an external storage root, never to this repository.

## Access policy (checked 2026-12-09)

| Source | Finding | Consequence |
|---|---|---|
| `https://imslp.org/robots.txt` | `User-agent: *` disallows `/index.php`, `/wiki/Special:` (incl. `Special:ImagefromIndex`, the download/disclaimer handler), `/images/`, `/imglnks/`, `/wiki/File:` and others; `Crawl-delay: 2`. `/api.php` is not disallowed. | Metadata via `/api.php` only, at most one request every 2 s. **No automated download of score or recording files.** |
| `IMSLP:API` project page | Documents `imslpscripts/API.ISCR.php` lists of people/works (paged). | Not needed for the per-composer flow; MediaWiki `api.php` is used instead. |
| `IMSLP:General disclaimer` | Items are public domain or under the licence shown per file; copyright is reviewed for Canada, US, EU and Taiwan only; other countries' laws are the user's responsibility; some items are hosted by IMSLP-EU, PML Canada, PML-Asia. | Per-file licence (`Copyright=` field) is stored; nothing is assumed about other jurisdictions; mirror hosts are never contacted. |
| Bulk download permission | None found. | Scope is limited to metadata. |

No region restrictions, rate limits or access controls are circumvented. The client:

- fetches robots.txt first and **fails closed**: if it cannot be parsed, no longer disallows
  `/images/`, or uses `*` / `$` patterns in any `Allow`/`Disallow` line (Python's
  `urllib.robotparser` does not implement them, so such a rule might not block what it should),
  collection stops; hosts other than `imslp.org` over https are never allowed. Note that a
  single `*`/`$` rule anywhere in robots.txt stops **all** collection until the code is
  updated (as of 2026-12-09 the live robots.txt has 17 `Disallow` lines and none uses `*`/`$`);
- **never follows redirects** (3xx is an error, not retried), so a redirect cannot lead to a
  disallowed path or another host without the robots/host check;
- waits `max(2 s, Crawl-delay)` between requests, honours `Retry-After` (seconds or HTTP date,
  capped at 1 h) and otherwise backs off exponentially with jitter (cap 300 s, 5 attempts);
  waits are slept in 1 s slices so SIGINT/SIGTERM stops promptly even during a long wait;
- **circuit breaker**: HTTP 401/403, 429 still returned after all retries, or 3 consecutive
  failed API calls (5xx after retries, network errors, non-JSON bodies such as an HTML
  maintenance page, API errors, responses missing expected keys) stop the run safely; with
  `--allow-downloads`, 3 download failures in a row from 5xx/network errors stop it too;
  file-metadata batches are split into smaller batches only for 5xx/network errors and 414;
- refuses response bodies over 20 MB, before and after gzip/deflate decoding (incremental
  decompression, so a small compressed body cannot expand without bound);
- identifies itself with a descriptive User-Agent;
- caches every valid API response (gzip) under the storage root so reruns resume without
  refetching; invalid responses are never cached.

### Incident during development (2026-12-09)

IMSLP serves `robots.txt` gzip-compressed even when `Accept-Encoding: identity` is sent. The
first version did not decompress it, parsed no rules and so treated file URLs as allowed:
during one small test run it requested 74 file URLs under `/images/` (one request each,
2 s apart). IMSLP returned non-file pages (two distinct bodies for all 74); nothing was kept.
The client now decompresses, sanity-checks robots.txt and fails closed (regression tests
`test_gzipped_robots_still_disallow_files`, `test_unparseable_robots_fails_closed`). The affected
rows are recorded as `blocked_robots` with an explanatory note in the state database.

## Storage

The storage root must be on a mounted external volume (`/Volumes/<name>/...`, different device
from `/`). The root is resolved with `realpath` first (so `/Volumes/<boot volume>`, which is a
symlink to `/`, or any other symlink, is judged by where it really points), and on macOS
`diskutil info -plist` must report the volume as not `Internal`; if diskutil cannot confirm
that (not mounted, diskutil missing or failing), the collector refuses to start on macOS (on
other systems the remaining checks apply). Limitation: a disk image (DMG / sparsebundle) stored
on the internal disk and mounted under `/Volumes` looks like a separate, non-internal volume and
passes these checks; do not point the root at one. The probe runs once at start, not at each
checkpoint (each checkpoint re-checks mount point, device and `realpath`). Before each step the collector checks the volume is still
mounted, the root still resolves to the same place, and free space stays above
`max(50 GB, 10 % of the volume)`; otherwise it stops safely (also on SIGINT/SIGTERM). The
SQLite database is closed on every exit path.

```
<root>/
  imslp_state.sqlite3   # WAL, synchronous=FULL; composers, works, files, events
  cache/api/            # gzip API responses (resume without refetch)
  files/<sha256[:2]>/<sha256>.<ext>   # content-addressed files (manual imports only)
  incoming/             # temporary
  quarantine/           # bad unreferenced blobs moved aside (never deleted)
  store.lock            # flock()ed while a blob is published or quarantined
  logs/collector-YYYYMMDD.log
```

Existing files are never overwritten. A new blob is first copied to a temporary
`<blob>.part-<pid>` in the same directory and flushed (`F_FULLFSYNC` on macOS, else `fsync`),
then published without overwriting: an atomic `renamex_np(RENAME_EXCL)` on macOS, else
`os.link` (fails if the target exists), else — on volumes with neither, e.g. some exFAT/FAT
setups — a copy into a file created with `O_CREAT|O_EXCL`. Only that last path can leave a
partial blob after a crash or power loss. The directory is fsynced after publishing. If another
writer created the same blob meanwhile, it is re-verified and treated as a duplicate. If the new
blob fails verification, only that just-created blob is removed.

A pre-existing blob with wrong content is never deleted: if a file row references it, it is
reported and left untouched; if nothing references it (e.g. a partial copy left by a crash),
it is moved to `<root>/quarantine/` and the good copy is stored. Checking, quarantining,
publishing and re-verifying a blob all happen while holding an exclusive lock on the storage
root, so a concurrent `collect` or `import-file` never mistakes another writer's in-progress
copy (the `O_EXCL`-copy path) for a bad blob, and never moves aside a good blob published after
it looked. The lock is `flock()` on `<root>/store.lock` (released by the kernel if the process
dies); on a volume without `flock()` an `O_CREAT|O_EXCL` marker `<root>/store.lock.excl` is used
instead. A writer waits up to 10 minutes for the lock and then stops safely. A crash can leave
the marker behind; the error then names it, and it must be removed by hand once no other
collector or import is running. Quarantine targets are reserved without overwriting
(`RENAME_EXCL`, else an `O_EXCL` placeholder that the rename replaces). `verify` re-hashes every
referenced blob and also reports orphans (anything under `files/` no row references, including
leftover `.part-*` files) and blobs whose content hash does not match their name.

Existing state databases are upgraded in place on open (`ALTER TABLE ... ADD COLUMN`, e.g. the
`parser_version` columns); no rows are rewritten or dropped. Stored wikitext is re-parsed offline
only for rows whose `parser_version` differs from the current parser.

## Stored metadata

- composers: name, birth/death date and year, period, nationality, source URL, raw wikitext
- works: title, opus/catalogue number, composition year, instrumentation, genre/tags, piece
  style, key, language, source URL, revision id, status (`listed` / `parsed` / `redirect` /
  `missing` — only pages the API flags `missing`/`invalid`), parser version. Pages returned
  without content because the API response size limit was hit, and requested pages absent from
  the response altogether, stay `listed`: they are asked for again in smaller requests in the
  same run, and such incomplete responses are never cached, so a later run retries them
- files: kind (`score` / `recording` / `midi` / `other`), file name, section, description,
  edition (publisher information), editor, arranger, image type, performers, recording year
  (only when a recording/year field exists), licence, notes, format, MIME, size, IMSLP SHA-1,
  file page URL, status (`metadata` / `imported` / `downloaded` / `blocked_robots` / `failed` /
  `skipped_space`), SHA-256 and retrieval time (when a file is stored), metadata time

## Usage

```bash
python -m musicascript.datasets.imslp --root /Volumes/<SSD>/MusicaScript-Datasets/IMSLP \
  collect --composer "Bach, Johann Sebastian" --composer "Machaut, Guillaume de" --max-works 10
# downloads are off by default; --allow-downloads only *tries* (each URL is checked against
# robots.txt, which currently disallows every IMSLP file path, so rows become blocked_robots).
# --no-downloads is still accepted and does nothing.
python -m musicascript.datasets.imslp --root ... status
python -m musicascript.datasets.imslp --root ... verify
# a file a person downloaded from IMSLP in a browser (after accepting the disclaimer):
python -m musicascript.datasets.imslp --root ... import-file ~/Downloads/X.pdf --file-name X.pdf
```

If the storage root is rejected (not under `/Volumes/<volume>`, an internal disk, diskutil
cannot confirm the volume is external) or unavailable (not mounted, root missing, free space
below the reserve), every command prints a one-line `error: storage root ... is not usable: ...`
to stderr and exits with status 3, without a traceback. `import-file` does the same if storage
becomes unusable while it runs, if the store lock stays busy, or if it is stopped by SIGINT/SIGTERM
(it stops at the next checkpoint and releases the lock); a file that fails verification is
`rejected: ...` with status 1.

`import-file` rejects the file unless its size and SHA-1 match IMSLP's metadata and it passes a
format check (PDF header and `%%EOF`, MIDI `MThd`, audio decodable to the last block via
libsndfile, MP3 frame sync/ID3, MusicXML/MEI well-formed XML without entity declarations,
MXL/ZIP CRC test). Score and recording files must never be committed to this repository.

## Limits

- No file bodies are fetched automatically, so `files/` is empty until files are imported.
  With `--allow-downloads`, a file larger than the space left above the reserve is skipped
  (`skipped_space`) rather than stopping the run; the run still stops once the reserve itself is
  breached.
- Recording year is filled only when IMSLP's template has a recording/year field.
- Composer pages that use other templates may leave life dates empty.
- Work pages that are redirects (works reattributed to other composers) are kept with status
  `redirect` and excluded from work counts.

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
  collection stops; hosts other than `imslp.org` over https are never allowed;
- **never follows redirects** (3xx is an error, not retried), so a redirect cannot lead to a
  disallowed path or another host without the robots/host check;
- waits `max(2 s, Crawl-delay)` between requests, honours `Retry-After` (seconds or HTTP date,
  capped at 1 h) and otherwise backs off exponentially with jitter (cap 300 s, 5 attempts);
  waits are slept in 1 s slices so SIGINT/SIGTERM stops promptly even during a long wait;
- **circuit breaker**: HTTP 401/403, 429 still returned after all retries, or 3 consecutive
  failed API calls (5xx after retries, network errors, non-JSON bodies such as an HTML
  maintenance page, API errors, responses missing expected keys) stop the run safely;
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
`diskutil info -plist` must not report the volume as `Internal` (if `diskutil` is unavailable
the other checks still apply). Before each step the collector checks the volume is still
mounted, the root still resolves to the same place, and free space stays above
`max(50 GB, 10 % of the volume)`; otherwise it stops safely (also on SIGINT/SIGTERM). The
SQLite database is closed on every exit path.

```
<root>/
  imslp_state.sqlite3   # WAL, synchronous=FULL; composers, works, files, events
  cache/api/            # gzip API responses (resume without refetch)
  files/<sha256[:2]>/<sha256>.<ext>   # content-addressed files (manual imports only)
  incoming/             # temporary
  logs/collector-YYYYMMDD.log
```

Existing files are never overwritten: new blobs are written to a temporary name, flushed
(`F_FULLFSYNC` on macOS, else `fsync`) and linked into place with `os.link`, which fails if the
target exists. On volumes without hard links (exFAT/FAT) the blob is instead copied into a file
created with `O_CREAT|O_EXCL`. If another writer created the same blob meanwhile, it is
re-verified and treated as a duplicate. The directory is fsynced after the new entry appears.
If the new blob fails verification after copying, only that just-created blob is removed;
pre-existing files are never removed (a pre-existing blob with wrong content is reported and
left untouched). An existing blob with the same hash is re-verified and reused (deduplication by
SHA-256).

Existing state databases are upgraded in place on open (`ALTER TABLE ... ADD COLUMN`, e.g. the
`parser_version` columns); no rows are rewritten or dropped. Stored wikitext is re-parsed offline
only for rows whose `parser_version` differs from the current parser.

## Stored metadata

- composers: name, birth/death date and year, period, nationality, source URL, raw wikitext
- works: title, opus/catalogue number, composition year, instrumentation, genre/tags, piece
  style, key, language, source URL, revision id, status (`listed` / `parsed` / `redirect` /
  `missing` — deleted pages or pages without a readable revision), parser version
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

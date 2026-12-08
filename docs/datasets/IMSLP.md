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

- fetches robots.txt first and **fails closed**: if it cannot be parsed, or no longer disallows
  `/images/`, collection stops; hosts other than `imslp.org` over https are never allowed;
- waits `max(2 s, Crawl-delay)` between requests, honours `Retry-After` (seconds or HTTP date,
  capped at 1 h) and otherwise backs off exponentially with jitter (cap 300 s, 5 attempts);
- identifies itself with a descriptive User-Agent;
- caches every API response (gzip) under the storage root so reruns resume without refetching.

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
from `/`). Before each step the collector checks the volume is still mounted and that free space
stays above `max(50 GB, 10 % of the volume)`; otherwise it stops safely (also on SIGINT/SIGTERM).

```
<root>/
  imslp_state.sqlite3   # WAL, synchronous=FULL; composers, works, files, events
  cache/api/            # gzip API responses (resume without refetch)
  files/<sha256[:2]>/<sha256>.<ext>   # content-addressed files (manual imports only)
  incoming/             # temporary
  logs/collector-YYYYMMDD.log
```

Existing files are never overwritten: new blobs are written to a temporary name and linked into
place with `os.link`, which fails if the target exists; an existing blob with the same hash is
re-verified and reused (deduplication by SHA-256).

## Stored metadata

- composers: name, birth/death date and year, period, nationality, source URL, raw wikitext
- works: title, opus/catalogue number, composition year, instrumentation, genre/tags, piece
  style, key, language, source URL, revision id, status (`parsed` / `redirect`)
- files: kind (`score` / `recording` / `midi` / `other`), file name, section, description,
  edition (publisher information), editor, arranger, image type, performers, recording year
  (only when a recording/year field exists), licence, notes, format, MIME, size, IMSLP SHA-1,
  file page URL, status, SHA-256 and retrieval time (when a file is stored), metadata time

## Usage

```bash
python -m musicascript.datasets.imslp --root /Volumes/<SSD>/MusicaScript-Datasets/IMSLP \
  collect --composer "Bach, Johann Sebastian" --composer "Machaut, Guillaume de" --max-works 10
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
- Recording year is filled only when IMSLP's template has a recording/year field.
- Composer pages that use other templates may leave life dates empty.
- Work pages that are redirects (works reattributed to other composers) are kept with status
  `redirect` and excluded from work counts.

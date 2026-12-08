# Data provenance

Every external source used for knowledge profiles, analysis or demos gets one row. Rows are added
only after the source has actually been accessed. Copyrighted scores/recordings are never committed;
only derived statistics and our own written summaries with citations.

| ID | Source | Used for | License / terms | Accessed | Stored in repo? |
|---|---|---|---|---|---|
| SRC-IMSLP-META | IMSLP / Petrucci Music Library, https://imslp.org — MediaWiki API (`/api.php`) metadata for composers, works and files | Composer research dataset (§A); collector in `musicascript.datasets.imslp` | Per-file licence as stated on IMSLP (public domain or CC licence); robots.txt allows `/api.php`, disallows file paths; see docs/datasets/IMSLP.md | 2026-12-09 | no — metadata only, kept on external storage |

Fields: stable ID (`SRC-0001`), full citation or URL, what it supports (profile + feature), license or
terms as stated by the provider, access date (YYYY-MM-DD), and whether any file is stored (normally "no — derived data only").

## Knowledge profile sources

Sources cited by knowledge profiles are also kept machine-readably in a source registry
(`src/musicascript/knowledge/data/sources.yaml` for built-in profiles; format in
[KNOWLEDGE_PROFILES.md](KNOWLEDGE_PROFILES.md)). Rules:

- Each registry entry records id, type, title, author, year, publisher and/or URL,
  license / usage terms and retrieval date.
- Every id in the built-in registry must have a row in the table above with the same id; a
  test (`tests/test_knowledge_profiles.py`) fails otherwise.
- `musica profiles validate` fails if any claim cites an id missing from the loaded registries.
- `type: synthetic-test` (ids `TEST-*`) is reserved for test fixtures under `tests/fixtures/`
  and is rejected in the built-in registry. Those fixtures describe no real person or work.
- Profiles contain our own summaries with citations only — never copied text, scores or
  recordings.

As of this change the built-in registry is empty: no external source has been accessed yet.

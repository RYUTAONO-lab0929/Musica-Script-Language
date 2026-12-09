# MEI 5.0 RelaxNG schema (vendored, test-only)

`mei-all.rng` is the official MEI 5.0 RelaxNG schema ("mei-all" customisation), used only by
`tests/test_mei_schema.py` to validate MusicaScript's MEI export (#107). It is not imported or
shipped by the `musicascript` package. The file is unmodified.

| | |
|---|---|
| Publisher | Music Encoding Initiative (MEI) Board |
| Release | `v5.0` (published 2023-09-05; tag commit `6f8c1d236542733adef54e587b822795081f5e32`) |
| Release page | https://github.com/music-encoding/music-encoding/releases/tag/v5.0 |
| Downloaded asset | https://github.com/music-encoding/music-encoding/releases/download/v5.0/MEI_Schemata_v5.0.zip |
| Asset SHA-256 | `fe5f21dc86f7733642d3689c52b5f3cb7771bad3f705d423478cde1504221687` |
| File taken from the zip | `mei-all.rng` (1,426,614 bytes) |
| `mei-all.rng` SHA-256 | `9497f41345a36e846370c9697be44d405a6587130669672e99909c9578bd3b70` |
| Licence | Educational Community License 2.0 (ECL-2.0), stated in the schema's header comment |
| Accessed | 2026-12-09 |

The test checks the SHA-256 above, so a changed copy fails loudly.

## Licence

- `NOTICE` is the `LICENSE` file of the music-encoding repository at tag `v5.0`, unchanged
  (copyright notice of the MEI Board, ECL-2.0 grant, and the note on the earlier schema by
  Perry Roland and the University of Virginia, ECL-1.0).
- `LICENSE-ECL-2.0.txt` is the full ECL-2.0 text, from the SPDX licence list
  (https://raw.githubusercontent.com/spdx/license-list-data/main/text/ECL-2.0.txt).

## Using another copy

Set `MUSICASCRIPT_MEI_RNG=/path/to/mei-all.rng` to validate against a different local copy (for
example a newer MEI release); the SHA-256 check is then skipped.

## Refreshing

Download the release asset above, check its SHA-256, extract `mei-all.rng`, replace the file
here and update both hashes in this README and in `tests/test_mei_schema.py`.

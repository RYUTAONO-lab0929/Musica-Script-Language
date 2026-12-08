---
name: msc-render
description: Compile, render and analyze a MusicaScript file with the standalone runtime and report measured audio metrics.
---

1. `uv run musica check <file> --json` — fix every error before continuing.
2. `uv run musica render <file> -o out/<name>.wav --stems out/<name>_stems --ir-out out/<name>.ir.json --report out/<name>.report.json`
3. Read the report: `analysis.rms_dbfs` (> -40 expected for normal pieces), `true_peak_dbfs` (≤ -1), `silence_ratio`, `dominant_frequencies_hz`.
4. Report the numbers, not impressions. Rendered audio stays in `out/` (git-ignored).

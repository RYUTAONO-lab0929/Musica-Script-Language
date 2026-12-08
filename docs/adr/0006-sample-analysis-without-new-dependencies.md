# ADR-0006: Sample analysis with numpy/scipy only; CLAP deferred

Date: 2026-12-09 · Status: accepted

## Context

MS-041 (#21) needs per-sample descriptors (duration, sample rate, pitch, BPM, transients,
spectral statistics, harmonicity, dynamics, envelope) and natural-language search.
PRODUCT_SPEC §4 "System Architecture", component E "Audio Asset Registry" (the line "librosa、Essentia、CLAPなどの利用可能性を検討する。") asks to consider librosa, Essentia and CLAP. The project already pins numpy,
scipy and soundfile; it is MIT-licensed and must not pull in GPL code into core modules.

## Options considered

- **librosa** (ISC licence): would provide YIN/pYIN, onset strength and tempo. It adds
  numba/llvmlite, audioread, joblib, scikit-learn, pooch, lazy_loader, etc. to every install,
  for functions whose core we need in < 300 lines. Not added.
- **Essentia**: AGPL-3.0. Not compatible with keeping core modules non-copyleft. Not added.
- **CLAP** (learned audio-text embeddings): would enable open-vocabulary queries, but needs
  PyTorch, model weights of several hundred MB with their own licence terms, and a download
  step. Out of scope; needs a separate licence review (code and weights) before use.

## Decision

Implement the descriptors with numpy/scipy in `musicascript.assets.analysis` (published
algorithms: YIN for periodicity/f0; energy-rise onsets; autocorrelation tempo; standard
spectral moments, rolloff and Wiener-entropy flatness) and search with an explicit,
documented vocabulary of descriptor ranges (`musicascript.assets.search`,
`docs/SAMPLE_ANALYSIS.md`). No new dependency.

## Consequences

- Every ranking is explainable from measured numbers; no model downloads, works offline.
- Vocabulary is closed: words outside the table are reported as unknown, not guessed.
- Accuracy on real libraries is not yet measured; thresholds come from synthetic signals.
- Follow-up: optional CLAP (or similar) embeddings as an opt-in extra after licence review.

# ADR-0002: The mandatory standalone runtime is own numpy/scipy DSP

Date: 2026-12-08 · Status: accepted

## Context
A runtime that works without commercial plugins is required (§4H) and must run in GitHub Actions. Candidates: SuperCollider, Csound, JUCE host, Pedalboard, own DSP. On the development machine SuperCollider and Csound are not installed (measured 2026-12-08).

## Decision
Implement the standard runtime in Python with numpy/scipy: additive, subtractive (PolyBLEP + resonant low-pass), FM, noise (white/pink/brown), granular, Karplus–Strong, sampler; effects reverb (Schroeder/Freeverb topology), delay, gain, filters, saturation; equal-power stereo and N-channel ring panning; offline rendering with a −1 dBFS safety ceiling. Recursive filters use O(n) block recursion instead of long-coefficient IIR filtering (measured: 12 s piece rendered in 0.15 s vs 17.7 s).

## Consequences
- Zero native dependencies beyond libsndfile; deterministic per seed; testable in CI.
- Sound quality is "clean reference" rather than flagship; commercial instruments/effects arrive through the plugin runtime (Pedalboard candidate) and Ableton adapter.
- SuperCollider/Csound can be added later as optional runtimes behind the same IR.

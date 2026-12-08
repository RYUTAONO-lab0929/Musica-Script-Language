# ADR-0001: Language, Music IR and runtimes are separate layers

Date: 2026-12-08 · Status: accepted

## Context
PRODUCT_SPEC §3 requires that MIDI is not central, that the composition language is separate from sound engines, and that Ableton is only one runtime.

## Decision
- `musicascript.lang` (parser, checker, compiler) produces `musicascript.ir.MusicIR` and never imports a runtime.
- Runtimes consume only the IR. MIDI appears only inside adapters that need it (plugin instruments, Ableton clips, MIDI export).
- IR time is absolute seconds and pitch is Hz, so non-metric music and arbitrary tunings need no special cases downstream.

## Consequences
- Adding a runtime does not touch the language. The stdlib device table is the cross-layer contract, enforced by a test that renders every stdlib device in the standalone runtime.
- Adapters needing beats (MIDI/MusicXML/Ableton) use the IR tempo map to convert back.

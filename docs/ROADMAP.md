# Roadmap

GitHub Issues are the source of truth; this file gives the order and dependency graph.
Task IDs `MS-xxx` appear in each Issue title.

## Milestones

| Milestone | Issues |
|---|---|
| M0 Foundation and research | MS-001 (#1) |
| M1 Language and Music IR | MS-010 (#2), MS-011 (#3), MS-012 (#4), MS-013 (#5), MS-014 (#6), MS-015 (#7) |
| M2 First end-to-end composition and audio | MS-020 (#8), MS-021 (#9), MS-022 (#10), MS-023 (#11) |
| M3 Music theory and composer knowledge | MS-030 (#12) … MS-037 (#19) |
| M4 Audio assets and advanced runtime | MS-040 (#20), MS-041 (#21), MS-042 (#22) |
| M5 Ableton and commercial plugins | MS-050 (#23), MS-051 (#24), MS-052 (#25) |
| M6 AI composition and evaluation | MS-060 (#26), MS-061 (#27) |
| M7 UI and full integration | MS-070 (#28), MS-071 (#29), MS-072 (#30), MS-073 (#31) |
| M8 Release v1.0.0 | MS-080 (#32), MS-081 (#33) |

## Dependency DAG

```mermaid
graph LR
  MS001-->MS010-->MS011
  MS001-->MS012-->MS011
  MS010-->MS013
  MS011-->MS014
  MS011-->MS015
  MS012-->MS020-->MS021
  MS020-->MS022
  MS020-->MS023
  MS012-->MS030-->MS031
  MS030-->MS032
  MS031-->MS033
  MS015-->MS033
  MS030-->MS034
  MS034-->MS035
  MS032-->MS035
  MS031-->MS035
  MS034-->MS036
  MS032-->MS036
  MS034-->MS037
  MS032-->MS037
  MS012-->MS040-->MS041
  MS040-->MS042
  MS020-->MS042
  MS040-->MS050
  MS001-->MS051-->MS052
  MS040-->MS052
  MS021-->MS060
  MS034-->MS060
  MS031-->MS060
  MS021-->MS061
  MS021-->MS070-->MS071-->MS072
  MS012-->MS073
  MS033-->MS080
  MS035-->MS080
  MS036-->MS080
  MS037-->MS080
  MS023-->MS080
  MS042-->MS080
  MS060-->MS080
  MS080-->MS081
  MS050-->MS081
  MS052-->MS081
  MS072-->MS081
  MS073-->MS081
  MS061-->MS081
```

## Order of work

1. Vertical slice (done in PR for MS-001/010/011/020): text → AST → IR → WAV, with tests.
2. Unblocked parallel tracks next: MS-012 (IR tooling), MS-030 (theory core), MS-040 (asset registry), MS-051 (Ableton research), MS-022/023 (runtime).
3. Then knowledge profiles (MS-034→035/036/037), plugin runtime (MS-050), backend/UI, exports.
4. Demos and release.

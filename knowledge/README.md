# knowledge/

Built-in knowledge data is shipped as package data in
[`src/musicascript/knowledge/data/`](../src/musicascript/knowledge/data/) so that it is part
of the installed wheel:

- `sources.yaml` — source registry (every id also listed in `docs/DATA_PROVENANCE.md`)
- `profiles/*.yaml` — composer / period / work-group / culture profiles

Format, validation rules and plugin packs: [docs/KNOWLEDGE_PROFILES.md](../docs/KNOWLEDGE_PROFILES.md).

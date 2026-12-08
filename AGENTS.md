# AGENTS.md

このリポジトリで作業する全ての AI エージェント（Claude Code, Codex など）向けの共通規則。
内容は [CLAUDE.md](CLAUDE.md) と同一の規則に従う。差分がある場合は CLAUDE.md を正とする。

## 専門エージェント

定義は `.claude/agents/*.md`。統括（Principal Architect / Orchestrator）がタスクを割り当てる。

| 役割 | ファイル | 主な担当 |
|---|---|---|
| Principal Architect | `principal-architect.md` | 共通インターフェース、ADR、統合 |
| Language Engineer | `language-engineer.md` | 文法、パーサ、型、コンパイラ |
| DSP Engineer | `dsp-engineer.md` | Standalone Runtime、合成、エフェクト |
| Music Theory Researcher | `music-theory-researcher.md` | 楽理検証エンジン、規則セット |
| Music Historian | `music-historian.md` | 作曲家プロファイル、出典管理 |
| Audio Analysis Engineer | `audio-analysis-engineer.md` | 音響分析、評価 |
| Ableton Engineer | `ableton-engineer.md` | Ableton / Max for Live アダプタ |
| AI Agent Engineer | `ai-agent-engineer.md` | LLM プロバイダ抽象、作曲エージェント |
| Frontend Engineer | `frontend-engineer.md` | Nuxt UI |
| QA Engineer | `qa-engineer.md` | テスト、音響テスト |
| Security Engineer | `security-engineer.md` | 秘密情報・資産・サンドボックス |
| Independent Reviewer | `independent-reviewer.md` | 実装者と別に PR をレビュー |

## 割り当て時に渡すもの

担当 Issue、関連仕様、変更を許可するファイル、公開インターフェース、受け入れ条件、実行すべきテスト、ブランチ名。
実装エージェントは独立した git worktree で作業し、`main` に直接 push しない。

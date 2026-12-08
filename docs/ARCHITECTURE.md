# Architecture

## 全体像

```
 自然言語の指示 ─▶ [I] AI Composition Agent ──(MusicaScript ソース)──┐
                     ▲   │ provider 抽象 (claude-code / anthropic / openai / rule-based)
                     │   ▼                                            ▼
 [A] Composer Knowledge ─▶ プロファイル/規則          [B] MusicaScript Language
                                                       lexer/parser → AST → 型検査 → compiler
                                                                    │
                                                                    ▼
                                              [C] Music IR (JSON, versioned, schema)
                                                │            │             │
                         [D] Theory Engine ◀────┘            │             │
                         (規則セット切替・違反の返却)            ▼             ▼
                                          [H] Standalone Runtime   [G] Ableton Adapter
                                          numpy DSP / pedalboard   (MCP / M4L / OSC)
                                                │
                                          WAV / stems ─▶ [J] Analysis ─▶ Agent (Revise)
                                                                    [E] Asset Registry (local only)
                                                                    [K] UI (Nuxt) ─▶ [backend API]
```

依存の向きは一方向：`agent → lang → ir ← runtime`、`theory → ir`、`knowledge → theory`、`analysis → (wav)`。
`lang` は `runtime` を import しない。`runtime` は `lang` を import しない。

## Python パッケージ構成（`src/musicascript/`）

| モジュール | 役割 |
|---|---|
| `lang/` | `grammar.lark`、`parser.py`（Lark LALR）、`ast.py`（frozen dataclass）、`types.py`、`checker.py`（意味検証）、`compiler.py`（AST→IR）、`formatter.py`、`diagnostics.py` |
| `ir/` | Pydantic v2 モデル、`SCHEMA_VERSION`、JSON シリアライズ、JSON Schema 出力、互換性移行 |
| `tuning/` | 音律（EDO、純正比、cents 表）。ピッチ名→周波数は必ずここを通す |
| `runtime/standalone/` | 依存最小の numpy DSP（加算/減算/FM/ノイズ/グラニュラー/共鳴器/サンプル再生）、エフェクト、ミックス、WAV/ステム書き出し |
| `runtime/plugin/` | VST3/AU ホスト（ADR-0005）。AU は AVAudioEngine＋PyObjC（MIT, extra `au`）、VST3 は pedalboard（GPL-3.0, extra `plugins`、ワーカープロセス内でのみ import）。プラグインはタイムアウト付き別プロセスで実行。MIDI は楽器への内部伝送のみ。実機テストは `local_only` |
| `runtime/ableton/` | Ableton アダプタ |
| `theory/` | 規則エンジン（hard/soft/statistical/aesthetic/exception）と規則セット |
| `knowledge/` | 作曲家・文化プロファイル（YAML + 出典）。形式とローダは docs/KNOWLEDGE_PROFILES.md |
| `assets/` | ローカル資産レジストリ（`~/.musicascript/registry.sqlite`） |
| `analysis/` | 音響特徴量と評価レポート |
| `agent/` | LLM プロバイダ抽象、役割別プロンプト、Compose→Compile→Validate→Render→Analyze→Revise ループ |
| `export/` | MIDI / MusicXML / MEI / ステム / レポート |
| `cli.py` | `musica` コマンド |
| `server/` | FastAPI（UI 用） |

UI は `ui/`（Nuxt 3 + TypeScript）。

## 時間モデル

IR 内の全イベント時刻は **秒（絶対時間）** で保持し、元の記述（拍・秒・自由時間）を `source_time` に残す。
拍→秒の変換はテンポマップ（区分的一定 / 線形変化）で決定論的に行う。

## 安全性

- パーサ・コンパイラは純粋関数。ファイル・ネットワークへアクセスしない。
- 言語には外部 I/O 構文がない。サンプル参照は資産 ID のみで、パス解決はランタイム側で許可リスト内に限定。
- コンパイル時の上限：イベント数、展開後の再帰深さ、作品長（既定 20 分）、チャンネル数（最大 16）。
- レンダリング時の上限：サンプルレート、実行時間、メモリ、出力ピーク（リミッタ -1 dBFS）。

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

依存の向きは一方向：`agent → lang → ir ← runtime`、`theory → ir`、`analysis → (wav)`。
`lang` は `runtime` を import しない。`runtime` は `lang` を import しない。

## Python パッケージ構成（`src/musicascript/`）

| モジュール | 役割 |
|---|---|
| `lang/` | `grammar.lark`、`parser.py`（Lark LALR）、`ast.py`（frozen dataclass）、`types.py`、`checker.py`（意味検証）、`compiler.py`（AST→IR）、`formatter.py`、`diagnostics.py` |
| `ir/` | Pydantic v2 モデル、`SCHEMA_VERSION`、JSON シリアライズ、JSON Schema 出力、互換性移行 |
| `tuning/` | 音律（EDO、純正比、cents 表）。ピッチ名→周波数は必ずここを通す |
| `runtime/standalone/` | 依存最小の numpy DSP（加算/減算/FM/ノイズ/グラニュラー/共鳴器/サンプル再生）、エフェクト、ミックス、WAV/ステム書き出し |
| `runtime/plugin/` | pedalboard による VST3/AU ホスト（ローカル専用、CI ではスキップ） |
| `runtime/ableton/` | Ableton アダプタ |
| `theory/` | 規則エンジン（hard/soft/statistical/aesthetic/exception）と規則セット |
| `knowledge/` | 作曲家・文化プロファイル（YAML + 出典） |
| `assets/` | ローカル資産レジストリ（`~/.musicascript/registry.sqlite`） |
| `analysis/` | 音響特徴量と評価レポート |
| `agent/` | LLM プロバイダ抽象、役割別プロンプト、Compose→Compile→Validate→Render→Analyze→Revise ループ |
| `export/` | MIDI / MusicXML / MEI / ステム / レポート |
| `cli.py` | `musica` コマンド |
| `api/` | ローカル専用 HTTP API（FastAPI、UI 用）。下記「Backend API」参照 |

UI は `ui/`（Nuxt 3 + TypeScript）。

## 時間モデル

IR 内の全イベント時刻は **秒（絶対時間）** で保持し、元の記述（拍・秒・自由時間）を `source_time` に残す。
拍→秒の変換はテンポマップ（区分的一定 / 線形変化）で決定論的に行う。

## 安全性

- パーサ・コンパイラは純粋関数。ファイル・ネットワークへアクセスしない。
- 言語には外部 I/O 構文がない。サンプル参照は資産 ID のみで、パス解決はランタイム側で許可リスト内に限定。
- コンパイル時の上限：イベント数、展開後の再帰深さ、作品長（既定 20 分）、チャンネル数（最大 16）。
- レンダリング時の上限：サンプルレート、実行時間、メモリ、出力ピーク（リミッタ -1 dBFS）。

## Backend API（`musicascript.api`, #28）

UI（Nuxt, #29/#30）が呼ぶローカル専用 HTTP API。既存関数（`lang` / `ir` / `runtime.standalone` /
`analysis` / `agent` / `assets`）を呼ぶ薄い層で、音楽ロジックは持たない。

```bash
uv run musica serve                 # http://127.0.0.1:8765（ループバック以外は拒否）
uv run python -m musicascript.api.openapi   # schemas/openapi.json を再生成（テストでドリフト検査）
```

| メソッド / パス | 内容 |
|---|---|
| `GET /health` | 死活確認 |
| `GET /diagnostics` | バージョン、プロバイダ/ランタイムの利用可否（真偽値のみ）、各種上限。環境変数の値・パスは返さない |
| `GET /schema` | Music IR JSON Schema（`schemas/music-ir-<ver>.json` と同一） |
| `POST /check` `{source}` | 診断（`ok`, `diagnostics`） |
| `POST /compile` `{source}` | Music IR と警告。エラー時は `ok:false` と診断 |
| `POST /format` `{source}` | 整形結果と `changed` |
| `POST /render` `{source}` または `{ir}`, `sample_rate` | 202 + ジョブ。完了後 `result.render` / `result.analysis` と `files.mix` / `files.stems` / `files.ir` の URL |
| `POST /compose` `{prompt, provider, max_iters, sample_rate}` | 202 + ジョブ（`agent.loop.compose`）。provider 既定は `rule-based`。`claude-code` / `anthropic` / `openai` は明示指定時のみ、`auto` は受け付けない。`max_iters` ≤ 6 |
| `GET /jobs/{id}` | 状態 `queued/running/completed/failed/cancelled/timed_out`、進捗（compose は反復回数）、結果、ファイル URL |
| `POST /jobs/{id}/cancel` | ワーカープロセス群を SIGTERM→SIGKILL で停止 |
| `GET /jobs/{id}/files/{path}` | ジョブディレクトリ内の `.wav` / `.msc` / `.json` のみ |
| `POST /analyze` `{job_id, file?, max_frames, n_bands}` | 完了ジョブの WAV の `analysis.analyze` と UI 用スペクトログラム（`analysis.spectrogram`: ≤1024 列 × ≤256 対数帯域, dB） |
| `GET /assets?q=&kind=&limit=` / `GET /assets/{id}` | ローカルレジストリ検索。`assets.to_public` の公開ビュー（安定 ID、パスなし） |

ジョブ: 各ジョブは `MUSICASCRIPT_HOME/api/jobs/<128bit hex id>/` を専有し、`spawn` した子プロセス
（`setsid` で独立プロセスグループ）で実行する。同時実行数（既定 2）と待ち行列込みの上限（既定 8、超過は 429）、
ジョブ全体の壁時計上限（render 660 s = レンダラ自身の 600 s + 起動/書き出し、compose 1800 s）を持ち、
超過・キャンセル時はプロセスグループごと停止する（プロバイダの `claude` 子プロセスも含む）。
ジョブ状態はメモリ上のみで、サーバ再起動後は過去のジョブ id は 404（ファイルはディスクに残る）。

安全策: 127.0.0.1 既定でループバック以外へのバインドを拒否、Host ヘッダ許可リスト（DNS rebinding 対策）、
CORS は `http://localhost|127.0.0.1|[::1]:<port>` のみ、リクエスト本文上限 `8 × MAX_SOURCE_BYTES`
（ストリーミング本文も計数）と `source` 単体の `MAX_SOURCE_BYTES` 上限（413）、未知フィールドは 422
（API キー等を受け取る欄は存在しない）、ファイル配信はジョブ id/ファイル名の正規表現・`..` 拒否・
シンボリックリンク拒否・解決後のディレクトリ包含検査、レスポンス中のローカル絶対パスはプレースホルダに置換。
リクエスト由来の値でシェルを実行しない。

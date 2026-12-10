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
                                          [H] Standalone Runtime   [G] Ableton Adapter（Live 12.4.16 で検証済み）
                                          numpy DSP / pedalboard   (自前 Remote Script + localhost。#25, ADR-0004)
                                                │
                                          WAV / stems ─▶ [J] Analysis ─▶ Agent (Revise)
                                                                    [E] Asset Registry (local only)
                                                                    [K] UI (Nuxt) ─▶ [backend API]
```

`[G] Ableton Adapter` は 2026-12-10 に Live 12.4.16 の専用テスト Set で検証済み（#25, ADR-0004 は accepted、
[証拠](evidence/15-ableton-live.md)）。CI では偽の Live（fake song / FakeBackend）でテストし、実機の確認は
`tests/test_ableton_local.py`（local_only）と `musica ableton check` で行う。

依存の向きは一方向：`agent → lang → ir ← runtime`、`theory → ir`、`knowledge → theory`、`analysis → (wav)`。
`lang` は `runtime` を import しない。`runtime` は `lang` を import しない。

## Python パッケージ構成（`src/musicascript/`）

| モジュール | 役割 |
|---|---|
| `lang/` | `grammar.lark`、`parser.py`（Lark LALR）、`ast.py`（frozen dataclass）、`stdlib.py`（組み込みデバイス・関数の型付きシグネチャ）、`compiler.py`（意味・型検査と AST→IR）、`formatter.py`、`diagnostics.py` |
| `ir/` | Pydantic v2 モデル、`SCHEMA_VERSION`、JSON シリアライズ、JSON Schema 出力、互換性移行 |
| `tuning/` | 音律（EDO、純正比、cents 表）。ピッチ名→周波数は必ずここを通す |
| `runtime/standalone/` | 依存最小の numpy DSP（加算/減算/FM/ノイズ/グラニュラー/共鳴器/サンプル再生）、音響素材処理（`material.py`: 区間・オンセット/等分/時刻スライス・逆再生・クロスフェードループ・フェーズボコーダによるタイムストレッチとピッチシフト, IR 0.4.0）、エフェクト、ミックス、空間化（スピーカーレイアウト上の 2-D VBAP・距離減衰, `spatial.py`）、多チャンネル WAV/ステム書き出し |
| `runtime/plugin/` | VST3/AU ホスト（ADR-0005）。AU は AVAudioEngine＋PyObjC（MIT, extra `au`）、VST3 は pedalboard（GPL-3.0, extra `plugins`、ワーカープロセス内でのみ import）。プラグインはタイムアウト付き別プロセスで実行。MIDI は楽器への内部伝送のみ。実機テストは `local_only` |
| `runtime/ableton/` | Ableton Live アダプタ（#25, ADR-0004）。Live 12.4.16 で検証済み（[証拠](evidence/15-ableton-live.md)）。`plan.py` は IR → `LivePlan` の純粋な写像（秒→拍は `export/timing.py` のテンポマップ、12 半音格子から ±1 cent 以内の音だけ MIDI ノート、それ以外は Degradation として記録し丸めない）、`backend.py` は `LiveBackend` Protocol・`BridgeBackend`（127.0.0.1 の自前 Remote Script へ改行区切り JSON、`<MUSICASCRIPT_HOME>/ableton/session-token` のトークン）・テスト用 `FakeBackend`、`runner.py` は書き込みバッチごとに `verify_test_set` してから適用し、操作・読み戻し・Degradation の報告を返す。Remote Script 本体はリポジトリの `integrations/ableton/MusicaScript/`（Live 内蔵 Python で動くので標準ライブラリだけ・保守的な構文。許可リストのコマンドだけ、トークンは定数時間比較、テスト Set ガードをサーバ側でも毎回確認）。`lang` は import しない（テストで検査）。CLI は `cli_ableton.py`（`musica ableton check / build / install-script`）。レンダリングと Set の保存は Live で手動 |
| `theory/` | 規則エンジン（hard/soft/statistical/aesthetic/exception）と規則セット |
| `knowledge/` | 作曲家・文化プロファイル（YAML + 出典）。形式とローダは docs/KNOWLEDGE_PROFILES.md |
| `references/` | 参照ドシエ（ADR-0008）。依頼ごとに保存・再利用する参照ライブラリ（既定 `~/.musicascript/references/`、リポジトリ外）。項目は出典＋内容ハッシュで重複排除し、ライセンスフラグ（NC/SA など）を作品へ伝播。`musica ref list\|show\|new\|add-item`。docs/REFERENCES.md |
| `corpus/` | 外部コーパス（`<root>/MANIFEST.json`）のローカル増分インデックス（SQLite、コーパス側に置く）。`musica corpus`。docs/CORPUS_INDEX.md |
| `datasets/` | 研究用データセットの収集。`datasets/imslp/` は IMSLP メタデータ収集（データはリポジトリ外の保存先だけに書く）。docs/datasets/IMSLP.md |
| `assets/` | ローカル資産レジストリ（`~/.musicascript/registry.sqlite`）。`analysis.py` がサンプル記述子を測定し同レジストリの `sample_analysis` に保存、`search.py` が明示的な語彙表で自然言語検索（docs/SAMPLE_ANALYSIS.md, ADR-0006） |
| `analysis/` | 音響特徴量と評価レポート。評価 v2（#27）: `loudness.py`（ITU-R BS.1770-5 統合ラウドネス、EBU Tech 3341 M/S 最大値、Tech 3342 LRA）、`structure.py`（自己類似行列・novelty による区間境界、フレーム数上限あり）、`image.py`（標準ライブラリだけのスペクトログラム PNG）、`timbre.py`（音色類似度フック。既定で無効、品質スコアではない）、`evaluate.py`（上記の統合と、改訂ループ停止判定用の objective-check deficit）。docs/evidence/27-eval-v2.md |
| `agent/` | LLM プロバイダ抽象、役割別プロンプト、Compose→Compile→Validate→Render→Analyze→Revise ループ。多役割エージェント（`team.py`, `roles.py`）は docs/AGENT_ROLES.md |
| `export/` | IR だけを入力に MIDI / MusicXML / MEI / PDF（インストール済みの彫版ソフトがあれば）/ 出典レポート。下記「Export」参照。WAV・ステムは runtime 側 |
| `cli.py` | `musica` コマンド |
| `echo.py`、`confine.py`、`safexml.py` | パッケージ内の他モジュールに依存しない末端モジュール。`echo.py` はメッセージに載せるユーザー文字列の短縮とエスケープ、`confine.py` はプラグインワーカーと PDF engraver の閉じ込め、`safexml.py` は DTD・エンティティを拒否する XML 読み込み |
| `api/` | ローカル専用 HTTP API（FastAPI、UI 用）。下記「Backend API」参照 |

UI は `ui/`（Nuxt 3 + Vue + TypeScript、`ssr: false` のクライアント描画、#29。[ui/README.md](../ui/README.md)）。
UI 自身はサーバ処理・プロキシを持たず、ブラウザが Backend API を直接呼ぶ（API のループバック / Host / Origin /
`Sec-Fetch-Site` 検査が唯一の関門のまま）。ページと API は同一サイト（`127.0.0.1` 同士か `localhost` 同士）に置く。
タイムラインは Music IR（`files.ir`）から時間軸で描き（音符はトラックごとの対数周波数、synth / audio は時間のみ、
制御カーブは standalone レンダラと同じ補間）、スペクトログラムは `POST /analyze` の結果を描くだけで、ブラウザでは音響解析しない。

## 時間モデル

IR 内の全イベント時刻は **秒（絶対時間）** で保持し、元の記述（拍・秒・自由時間）を `source_time` に残す。
拍→秒の変換はテンポマップ（区分的一定 / 線形変化）で決定論的に行う。

## Export（`musicascript.export`, #31）

```bash
uv run musica export examples/hello.msc --format midi,musicxml,mei,pdf,report -o out/hello
uv run musica export piece.ir.json -o out/piece          # 既定は全形式。IR は load_ir（移行込み）で読む
```

- 入力は Music IR だけ（`lang` / `runtime` を import しない。テストで検査）。唯一の例外として、標準ライブラリだけに
  依存する末端モジュール `musicascript.echo`（警告や理由に載せるユーザー文字列の短縮・制御文字のエスケープ）は
  import してよい。終了コード 0 = 各形式が書けたか意図的にスキップ、2 = 失敗または不正な指定。
- 形式ごとの失敗は他の形式を止めない（#129）: ある形式の生成中に想定外の例外（`Exception` のみ。`KeyboardInterrupt` /
  `SystemExit` はそのまま伝える）が起きたら、その形式を failed にし、理由に例外の型と短縮したメッセージを残して
  残りの形式を続ける。想定内の失敗（書き込み不可、MEI 自己検査の不合格など）の扱いは従来どおり。
  共有段階も同じく守る（#133）: 楽譜構造の構築（`build_score`）で想定外の例外が起きたら、それに依存する MusicXML・MEI・PDF
  だけを failed にし（理由は「unexpected error in the score builder: …」）、MIDI は続ける。レポート構築（`build_report`）の
  例外は report だけを failed にする。MusicXML の例外は結果ごと記憶し、PDF は MusicXML を作り直さず
  「no MusicXML to engrave (the MusicXML exporter failed)」で failed にする。report.json と report.md は両方の内容を
  作ってから書き、片方の書き込みに失敗したら書けた方を消す（消せなければ理由と `files` にそれを残す）ので、
  結果とディスク上のファイルが食い違わない。
- ユーザー文字列（タイトル、パート名など）の不正文字: MusicXML / MEI は XML 1.0 で許されない文字（TAB・LF・CR 以外の
  C0 制御文字、U+FFFE / U+FFFF、サロゲート）を U+FFFD に置き換えて警告する（#123, `export/xmltext.py`）。MIDI の
  テキストメタイベント（タイトル・トラック名、UTF-8）は UTF-8 で書けない孤立サロゲートだけを U+FFFD にして警告し
  （#129）、それ以外はそのまま書く。レポートの report.md は C0 制御文字と U+FFFE をそのまま残す（改行類は空白 1 個、
  孤立サロゲートは U+FFFD）。XML 形式とは扱いが違う点に注意。report.json は元の文字列を保つ（孤立サロゲートは
  `\uXXXX` エスケープ）。
- 楽曲に応じて出す: `note` イベントの無い電子音響作品（synth / audio イベントと制御曲線だけ）は MIDI・MusicXML・MEI・PDF を
  理由付きでスキップし、空や偽の楽譜を作らない。混在作品では note 以外（synth / audio イベント、制御曲線、note の無い
  トラック）を各形式の警告とレポートに「表現しなかったもの」として残す。
- 時間: 秒 → 拍を IR のテンポマップ（`export/timing.py`、コンパイラと同じ閉形式）で逆算。1 拍 = 4 分音符と仮定し、
  レポートに明記。テンポマップの読み方（重なるランプの扱いを含む）は MUSIC_IR_SPEC「Tempo map」が定義で、拍ベースの
  アダプタはすべて `export/timing.py` を通して読む。最初の区間より前は最初の区間の `bpm` で一定（ランプを逆向きに
  延ばさない。コンパイラが拍 0 より前を bpm0 で保つのと同じ）。`start_time` が `start_beat` 順に増えない地図と、拍 0 が
  0 秒に来ない地図は警告する。同じ `start_beat` の区間はリストの最後のものだけを使う。
- MIDI（SMF format 1, 480 tick/4 分）: テンポ一定区間は Set Tempo 1 個、線形ランプは 1/8 拍ごとの段階テンポ（各段の
  長さが真のランプと一致する値）。次の区間の開始より先まで定義されたランプは、その傾きのまま次の区間の開始で打ち切る
  （警告）。オンセット誤差の実測最大値をレポートに出し、1 ms を超えたら警告する（区間の `start_time` が bpm 曲線と
  食い違う IR など、MIDI で表せない場合）。微分音は「最寄りキー + ノートごとの
  14 bit ピッチベンド（RPN 0 で ±2 半音、1 段 ≈ 0.024 cent）」。ベンドはチャンネル単位なので、同時に鳴る異なる
  ベンドはトラックごとのチャンネルプール（必要数を実測して 15ch を配分、ch10 は打楽器用に避ける）へ振り分ける。
  プールが足りないときは最も近いベンドのチャンネルに置き、何 cent ずれたかを警告する（黙って丸めない）。
  プログラムチェンジは書かない（IR の楽器は GM 音色ではない）。
- MusicXML 4.0 partwise: 32 分音符グリッドに量子化（グリッド外のオンセット/長さは数と最大ずれを警告。連符は書かない）、
  同じ開始・終了の音は和音、重なる音は別 voice、小節線でタイ分割。拍子が無ければ 4/4 を記譜上の枠として使い報告。
  微分音は小数の `<alter>`（1 cent 単位、A4 = 440 Hz の 12 半音格子からの偏差）。ランプは開始テンポ + accel./rit.。
- MEI 5.0: 12 半音格子上（±0.5 cent 以内）の音だけの曲で出力し、微分音を含む曲は理由付きでスキップ（丸めない）。
  タイの続きの音は臨時記号を `accid.ges`（鳴り方のみ）で書く。書いた MEI は `mei.check_mei` で読み戻して自己検査する:
  整形式 XML、MEI 名前空間、`<mei>` → `<meiHead>` + `<music>`、staffDef と各小節の staff の番号の一致、小節番号の連番、
  `pname` / `oct` / `dur`（和音の中の音には無い）/ `dots` / `accid` / `accid.ges` / `tie` の値。不合格なら MEI を書かず failed
  にする（ライターのバグを外へ出さない）。`oct` はライターの範囲 0..9 に入っていることを見る（下記）。
  MEI 5.0 スキーマの `data.OCTAVE` も 0..9（nonNegativeInteger, maxInclusive 9。同梱の `mei-all.rng` で確認, #107）。
  エクスポート時の検証は自己検査まで。RelaxNG スキーマ検証はテストで行う（下記「MEI スキーマ検証」）。
- オクターブの範囲（#137）: 楽譜に書けるのは記譜オクターブ 0..9（C0 ≈ 16.35 Hz 〜 B9 ≈ 15804 Hz、4 = 中央 C から始まる
  オクターブ）の音だけ。根拠は MusicXML XSD の `octave` 型（xs:integer 0..9）。ローカルで確認できたのは music21 10.5.2 に
  同梱の `music21/musicxml/musicxml.xsd`（"Version 2.0 Strict Beta 1", 2008）で、ライターが宣言する MusicXML 4.0 の XSD は
  手元に無い **[verify]**。MEI も同じ範囲を使う（MEI 5.0 の `data.OCTAVE` は 0..9、上記）。範囲外の音は楽譜（共有レイアウト
  `score.py`）から外し（その時間は休符になる）、数と最初の 3 個（トラック・時刻・周波数・オクターブ）を MusicXML / MEI の
  警告に出し、`details.notes_out_of_octave_range` に数を残す（範囲外の音が無い曲のレポートは以前と同じ）。形式ごと
  スキップするより、書ける音を残して外した音を数えて示すほうが正直で役に立つ（MIDI がキー 0..127 の外の音を数えて
  書かないのと同じ方針）。全部の音が範囲外なら MusicXML・MEI・PDF は理由付きでスキップする（スキップした結果にも
  同じ警告と `details.notes_out_of_octave_range` を残す, #147）。PDF は音を外した MusicXML から彫版するので、書いた PDF
  にも外した音の警告と数を載せる（#147。外した音の無い曲の PDF の結果は以前と同じ）。IR が許す正の有限な `freq`
  ならどれでも（非正規化数、例えば 5e-324 Hz も）同じ扱いで、MIDI・MusicXML・MEI が「unexpected error」で失敗しない
  （#146。`freq / 440` が 0 にアンダーフローする場合だけ `pitch.midi_float` は `freq` 自体の対数を取る）。
- 拍子の大きさ（#147）: IR モデルは `meter` を制限しないので、手書き IR の meter (1000000, 4) は 1 小節が 100 万拍になり、
  全形式の前に走る楽譜構築が 20 秒以上かかった。楽譜側（`score._meter`）で拍子の分子を 1..255（言語の MS215、MIDI 拍子
  記号の 1 バイトと同じ）に制限し、範囲外は他の記譜できない拍子と同じく警告して 4/4 の枠を使う。IR モデルには入れない:
  0.6.0 で有効な文書を無効にせず、IR の版を変えなくて済むため。
- 音価の分割は拍子の拍に合わせる（`score.spell_span`）: 複合拍子（6/8・9/8・12/8・6/4 など）は付点音価が 1 拍、
  それ以外は分母の音価が 1 拍。拍の途中から始まる音価は次の拍でタイ分割し（6/8 で 2〜5 個目の 8 分は 4 分 + 8 分の
  タイ）、まるごとの拍はひとつの音価にまとめられるならまとめる。4 拍以上の小節では小節の中央をまたげるのは
  1 拍目から始まる音価だけ。不規則な拍のまとまり（5/8 = 2+3 など）は推定せず、分母の音価を 1 拍とする。
- PDF: PATH 上の MuseScore（`mscore` など）または LilyPond（`musicxml2ly` + `lilypond`）を、シェル無し・タイムアウト付き・
  一時ディレクトリで、独立したプロセスグループとして実行（タイムアウト時はグループごと SIGKILL）。無ければ理由付きで
  スキップ。ソフトのインストールは一切しない。macOS の MuseScore 4 は PDF を書いた後の終了処理でシグナルにより異常終了
  することがあり（実測）、シグナル終了（負の終了コードまたは 128 以上）で、かつ PDF が完全（`%PDF-`、`startxref`、
  `%%EOF`）な場合だけ PDF を保持して終了コードを警告に残す。通常のエラー終了は失敗。エラー出力中のホーム・一時
  ディレクトリ・絶対パス（空白を含むものも行末/区切り文字まで）は `<home>` / `<tmp>` / `<path>` に置換。
  テストは PATH 上の偽の engraver スクリプトだけを使う（実物は HOME 下に設定を書くため CI/テストでは起動しない）。
- PDF の閉じ込め（#189）: MusicXML の題名・パート名・歌詞は LLM や他人の IR から来ることがあり、LilyPond は入力中の
  Scheme を実行するので、engraver はプラグインワーカーと同じ部品（`musicascript.confine`）で閉じ込める。環境変数は
  許可リストだけ（PATH、LANG、LC_*）で、HOME・TMPDIR・XDG_* は一時作業ディレクトリ内の新しいディレクトリ（API キー等は
  渡さない。Linux では DISPLAY も渡さず `QT_QPA_PLATFORM=offscreen`）。macOS では各 engraver プロセスを `sandbox-exec`
  で実行し、読み取りは許可（engraver は自分のインストールを読む）、作業ディレクトリ外への書き込み・外向きネットワーク・
  設定デーモン（cfprefsd）を拒否する。最初の PDF の前にプローブで sandbox-exec が実際に外への書き込みを止めることを
  確かめ、使えなければ engraver を起動せず PDF だけを `failed`（理由 "engraver confinement unavailable"）にする
  （閉じ込め無しでは決して実行しない。他の形式はそのまま書く）。Linux は今のところ環境変数と一時 HOME だけ（書き込み・
  ネットワークの閉じ込めは未実装、docs/SECURITY.md）。LilyPond には `lilypond -dhelp`（同じ閉じ込め下で実行）が
  `safe` を挙げる版に限り `-dsafe` を付け、結果を `details.lilypond_safe_mode` に残す。新しい LilyPond には無いことが
  あり、`-dsafe` は追加の一層で、それだけには頼らない。結果の `details.confinement` に実際の閉じ込めを書く。
- 書き込み: 出力ディレクトリ内の一時ファイル + `os.replace`。既存のシンボリックリンクや通常ファイル以外は上書きせず、
  その形式を failed にする（リンク先を書き換えない）。`-o` が既存のファイル、または `-o` 自体がシンボリックリンクなら
  `ExportError`（CLI 終了コード 2。親ディレクトリ側のリンクは検査しない）。新しいファイルの権限は通常のファイル作成と
  同じく 0666 から umask を引いたもの、上書きしたファイルは元の権限ビット（`& 0o777`）だけを保つ（setuid / setgid /
  sticky は引き継がない）。一時ファイルは `KeyboardInterrupt` などの中断でも消してから、その例外をそのまま再送出する
  （`OSError` だけが `ExportError` になる）。umask を変えるテストはテストプロセスの umask を触らず、
  `subprocess.run(umask=...)` で起こした子プロセスの中でエクスポートする（並列実行でも他のテストに影響しない）。
- レポート（`<stem>.export-report.json` / `.md`）: ソース名（ベース名のみ）と sha256、IR 版、seed、コンパイラ、知識
  プロファイル・音声資産 id・プラグインデバイス、内容の集計（IR 0.4.0 の音声処理 slice / loop / reverse / stretch /
  pitch / rate を使うイベント数を含む。記号形式では表さないので「表現しなかったもの」に列挙）、仮定、形式ごとの written/skipped/failed・理由・警告・実測値。
  絶対パスは含めない。
- music21 は必須依存にしない。インストールされていれば MusicXML の music21 解析テストが走る（無ければ skip）。

### MEI スキーマ検証（#107）

MEI 出力は公式の MEI 5.0 RelaxNG スキーマ（`mei-all.rng`）に対してテストで検証する（`tests/test_mei_schema.py`）。

- スキーマ: music-encoding/music-encoding の GitHub リリース `v5.0` の `MEI_Schemata_v5.0.zip` から `mei-all.rng`
  （1.4 MB、無改変）を `third_party/mei-5.0/` に同梱。ライセンスは ECL-2.0（スキーマ冒頭の注記とリポジトリの LICENSE）。
  出所 URL・タグ・SHA-256・ライセンス文は同ディレクトリの README / NOTICE / LICENSE-ECL-2.0.txt、`docs/DATA_PROVENANCE.md`
  の SRC-MEI-5.0-RNG。テストは SHA-256 を照合する。`MUSICASCRIPT_MEI_RNG` で別のローカルコピーを指定できる。
- 検証器: `xmllint --relaxng`（libxml2）。Python の依存は増やさない（`lxml` は依存に無い）。`xmllint` が無ければ skip。
  CI（ubuntu）では `MUSICASCRIPT_REQUIRE_MEI_VALIDATION=1` で、無いときは skip ではなく失敗にする（緑 = 実際に検証した）。
  スキーマのコンパイルに約 0.5 秒かかるので、全文書を 1 回の `xmllint` にまとめる。
- 対象: MEI を書く全デモ IR（`demos/*/ir.json`）と `tests/fixtures/ir/`、および対象を絞った例（重嬰・重変記号、
  タイ（小節線越え・`accid.ges`）、付点、休符・小節休符、和音、複数 layer、複数 staff とヘ音記号、6/8、テンポランプの
  accel. 表示、オクターブ 0 と 9、XML に使えない文字を含む題名、連符（下記）。微分音の曲は MEI をスキップするので
  対象外（スキップ理由をテストで確かめる）。検証が生きていることは、壊した文書が不合格になるテストで確かめる。
- 最初の検証で見つかった不合格は 1 種類: `<pubStmt>` の中の `<annot>`（MEI 5.0 の pubStmt は annot を許さない）。
  出典の注記を `<fileDesc>` の `<notesStmt><annot>` へ移し、`<pubStmt/>` は空にした（必須要素で、空は有効）。
- 表せないもの: 連符は書かない（32 分音符グリッドへの量子化、上記 MusicXML と同じ）ので、連符のある曲の MEI は
  量子化後のリズムとして有効。MEI の `<tuplet>` を書く機能は無い。
- エクスポート時の検証はしない: 外部プロセスの起動とスキーマのコンパイルで 1 回 0.5 秒かかり、`xmllint` の有無で
  結果が変わるため。レポートの `validation` 欄はそのことを書く。

## 安全性

- パーサ・コンパイラは純粋関数。ファイル・ネットワークへアクセスしない。
- 言語には外部 I/O 構文がない。サンプル参照は資産 ID のみで、パス解決はランタイム側で許可リスト内に限定。
- コンパイル時の上限：イベント数、展開後の再帰深さ、作品長（既定 20 分）、チャンネル数（最大 16）。
- レンダリング時の上限：サンプルレート、実行時間、メモリ、出力ピーク（リミッタ -1 dBFS）。

## Backend API（`musicascript.api`, #28）

UI（Nuxt, #29/#30）が呼ぶローカル専用 HTTP API。既存関数（`lang` / `ir` / `runtime.standalone` /
`analysis` / `agent` / `assets`）を呼ぶ薄い層で、音楽ロジックは持たない。

```bash
uv run musica serve                 # http://127.0.0.1:8765（127.0.0.1 / localhost 以外は拒否。::1 も非対応）
uv run musica serve --allow-provider claude-code   # LLM プロバイダはサーバ側で明示的に有効化したものだけ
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
| `POST /render` `{source}` または `{ir}`, `sample_rate`, `plugin_fallback` | 202 + ジョブ。`plugin_fallback` は `plugin.*` を含む IR でプラグインが使えないときの扱いで、既定 `error`（ジョブ失敗）、`standalone` は `musica render --plugin-fallback standalone` と同じ置き換えを報告付きで行う（#48）。完了後 `result.render` / `result.analysis` / `result.warnings` と `files.mix` / `files.stems` / `files.ir` の URL。`result.warnings` はコンパイラの診断（`{source}` のとき）に続けてレンダラの警告（`result.render.warnings` の各文字列を `code: "render"`, `severity: "warning"` の診断形にしたもの, #147）。Studio の JobPanel は `result.render.warnings` を表示する（#149） |
| `POST /compose` `{prompt, provider, max_iters, sample_rate, dossier}` | 202 + ジョブ（`agent.loop.compose`）。`dossier` は任意で、ローカル参照ストアにあるドシエの id（`dos-` + 16 桁 hex、パスは不可, #157）。provider 既定は `rule-based`。`claude-code` / `anthropic` / `openai` はサーバ起動時に `--allow-provider` で有効化されたものだけ（リクエストだけでは有料 API を起動できない。未有効化は 403）。`auto` は受け付けない。`max_iters` ≤ 6。結果の `render` は書き出した版のレンダラ報告（render ジョブと同じ形。`render.warnings` もここ, #161） |
| `GET /jobs?status=&kind=&created_after=&created_before=&limit=&offset=` | 履歴一覧（以前のサーバ実行分も含む、新しい順）。`status` / `kind` は繰り返し指定可、時刻は Unix 秒（after は含む・before は含まない）、`limit` ≤ 100（既定 20）。各要素は id・種別・状態・時刻・`source_hash`・provider・反復回数・解析サマリ・ファイル名（ジョブ相対）・バイト数・エラー要約。結果本体は `GET /jobs/{id}` |
| `GET /jobs/{id}` | 状態 `queued/running/completed/failed/cancelled/timed_out/interrupted/expired`、進捗（compose は反復回数）、結果、ファイル URL、履歴項目（`source_hash` など）。再起動後の過去 id も可 |
| `POST /jobs/{id}/cancel` | ワーカープロセス群を SIGTERM→SIGKILL で停止 |
| `GET /jobs/{id}/files/{path}` | 許可リストのみ: `mix.wav` `piece.wav` `stems/*.wav` `piece.msc` `iterN.msc` `piece.ir.json`（JSON はパス伏せ字処理して返す）。`result.json` 等の内部ファイルは配信しない |
| `POST /analyze` `{job_id, file?, max_frames, n_bands}` | UI 用スペクトログラム（`analysis.spectrogram_file`: 必要な窓だけ読むのでファイル長に依らず追加メモリ約 12 MB、≤1024 列 × ≤256 対数帯域, dB）と解析値。mix の解析値はジョブ自身が計算したものを再利用。stem などは 2^21 サンプル以下のときだけサーバ内で `analyze`（それ以上は `analysis: null` と理由）。同時実行 1。別ジョブへの新しい要求が来ると、待機中・実行中の古い要求は 409（superseded）で打ち切る（#161, `api/analyze_gate.py`）。同じジョブへの要求は従来どおり最大 30 秒待ち、空かなければ 429 |
| `GET /assets?q=&kind=&limit=` / `GET /assets/{id}` | ローカルレジストリ検索。`assets.to_public` の公開ビュー（安定 ID、パスなし） |
| `GET /diagnostics/system` | 実際に検出したもの: 依存パッケージ（core / optional extra）の版、プラグインホスト（pedalboard / AVFoundation）、外部ツール（`claude`、PDF 用 engraver の種類）、資産レジストリの種類別件数、知識プロファイルの検証結果、ジョブ保存量と空きディスク。名前・件数・バイト数のみ（パス・環境変数値なし） |
| `GET /profiles?q=&kind=` / `GET /profiles/{id}` | 知識プロファイル（`api/library.py`、`knowledge.load_catalog` をサーバ実行中キャッシュ）。詳細は主張・引用された出典（ソースレジストリの項目そのもの: 題名・ライセンス・取得日など、架空の出典は作らない）・主張が `derived/<file>.json: <key>` で引用した実測データ（同じパック内のみ、4 MiB 上限、シンボリックリンク不可）・検証 issue。パックは `builtin:musicascript` のような名前、ファイルはパック内相対パスで示す |
| `GET /evidence` / `GET /evidence/{id}` | `docs/evidence/*.md`（ソースチェックアウトから起動したときのみ。`Settings.evidence_dir`）。id は `<番号>-<slug>`（番号は Issue のことも DoD 行のこともある）。`issue` / `dod_row` はファイル名ではなく本文 1 行目の見出しから読む（`DoD <n>` → `dod_row`、それ以外の `#<n>` → `issue`、どちらも無ければ null。#236）。256 KiB 上限、シンボリックリンク不可。本文はプレーンテキストとして返し、言及しているプロファイル id を付ける |
| `GET /dossiers` / `GET /dossiers/{id}` | ローカル参照ストアのドシエ（#196, `api/dossiers.py`、読み取り専用）。id は `dos-` + 16 桁 hex のみ（パスは受け付けず返さない）。一覧は要求・項目数・更新日時・content_hash・ライセンスフラグ（非営利・継承・改変禁止。壊れたファイルはエラー文付き、ストアのパスは伏せる）。一覧は上限付き（#230）: id 順に最大 200 件、1 回の読み込みは合計 32 MiB まで。各ファイルは最上位の項目だけ検証し、項目は数えるだけ（ライセンスフラグは保存済み要約と各項目の OR で、少なく報告しない）。`total` はドシエファイル数、`truncated` は一部しか返していないとき true。シンボリックリンクのドシエファイル（と `dossiers` ディレクトリ）は一覧にも詳細にも使わず、`O_NOFOLLOW` で開くのでリンク先は読まない。詳細は各項目の id・種別・題名/作曲者・出典（データセット+相対パス / 資格情報とクエリを除いた URL / ユーザーファイル名）・ライセンスフラグだけで、抜粋・派生特徴量・音符データは返さない。文字列は資格情報を除去し、パスらしい題名は捨てる。Studio は compose ジョブの `result.dossier.items_cited` をこれで題名・出典に解決する |

ジョブ: 各ジョブは `MUSICASCRIPT_HOME/api/jobs/<128bit hex id>/` を専有し、`spawn` した子プロセス
（`setsid` で独立プロセスグループ）で実行する。同時実行数（既定 2）と待ち行列込みの上限（既定 8、超過は 429）、
ジョブ全体の壁時計上限（render 660 s = レンダラ自身の 600 s + 起動/書き出し、compose 1800 s）を持ち、
超過・キャンセル時はプロセスグループごと停止する（プロバイダの `claude` 子プロセスも含む）。
ワーカーは監視スレッドで親（サーバ）の消滅とジョブ期限を監視し、どちらかでプロセスグループごと SIGKILL する
（サーバが SIGKILL されても孤児ワーカーが残らない）。さらに `signal.alarm` を最終防衛線にする。
履歴（#44）: ジョブの状態遷移（投入・開始・終了・期限切れ）はすべて `MUSICASCRIPT_HOME/api/history.sqlite`
（WAL、本体と `-wal` / `-shm` は 0600、`schema_version` 表による前進のみのマイグレーション。新しい版が書いた DB は
開かない）に保存する。1 つのホームを使えるサーバは 1 プロセスだけ: 起動時に `api/server.lock` を `flock` で
排他ロックし、取れなければ起動を拒否する（`musica serve` は終了コード 2。2 台目が 1 台目の実行中ジョブを
`interrupted` にしたり消したりしないため）。ロックはプロセス終了で解放され、ジョブのワーカーには継承されない。
メモリに持つのは待機中・実行中のジョブと、終了時の DB 書き込みに失敗したジョブ（以後の投入・一覧・各ジョブ終了時に
再試行し、それまではメモリの状態を返す。削除対象にもしない）だけで、終了済みジョブは DB から読む。そのため
再起動後も過去の id で状態・結果・ファイル取得・`/analyze` が使える（ファイルは従来どおりそのジョブのディレクトリ内に
限定し、DB から読んだジョブのディレクトリがジョブルート直下の実ディレクトリでなければ配信しない）。
後始末（ファイル一覧・サイズ・解析サマリ）や結果の読み込みが失敗しても、ジョブは必ず終了状態になり完了通知される。
起動時に `queued` / `running` のまま残っていた行は `interrupted` にする（`completed` 扱いにはしない）。
保存するのはパス伏せ字処理済み（辞書キー・`file://` URL・`~user/…` も対象）の結果・エラーと、ジョブ相対の
ファイル名だけで、絶対パスは保存しない。
`source_hash` は render では入力ソース（または IR JSON）、compose では最終 `piece.msc` の SHA-256。
保持: 起動時・投入時・各ジョブ終了後に、終了済みジョブのディレクトリを古い順に選び、その行を `expired`
（ファイル一覧は空、結果本体は NULL、解析サマリなどは残す）にする（件数 50 / 合計 4 GiB / 7 日。
`musica serve --max-jobs-gib` `--job-ttl-days` で変更でき、0 で無制限。NaN / 無限大 / 負数は拒否。年齢は終了時刻、
行の無い古いディレクトリは mtime）。対象はジョブルート直下の、id 形式の名前を持つシンボリックリンクでない
ディレクトリだけ。選んだディレクトリはロック内で `jobs/.trash/` へ rename し、ロック外で削除する（`rmtree` は
リンク先をたどらない。残った `.trash` は起動時に削除）。実行中・待機中のジョブ（DB 上で queued/running の行も）は
数えず、削除もしない。終了直後のジョブは合計に数えるが、その回の削除対象にはしない（単独で上限を超えても
結果を取りに行く前に消えない。次の投入時の保持処理で対象になる）。上限は同時実行数と壁時計上限で別に抑える。
DB の行自体は削除しない（1 ジョブ 1 行、期限切れ後は結果本体を持たない）。空きディスクが 1 GiB 未満なら 507。
`api/` と `api/jobs/` は 0700。
レンダージョブのメモリ: IR は compile 経由でなくても長さ 1200 s・イベント 5 万個の上限をモデル検証で受け（超過は 422）、
レンダラは確保前に音声バッファ量を見積もって既定 8 GiB を超えれば `RenderError` でジョブを失敗させる（#188）。
見積もりはジョブ内の解析（`analyze` / compose の `evaluate`）も含む。上限は 1 ジョブあたりで、同時実行 `max_running_jobs`（既定 2）と掛けた値（既定 16 GiB）が最悪値。
上限は `musica serve --max-render-gib`（`Settings.max_render_bytes`）でサーバ側だけが変えられ、リクエストからは変えられない。render / compose の両ジョブに効く。
詳細は MUSIC_IR_SPEC「Resource limits」。

安全策: 127.0.0.1 既定でループバック以外へのバインドを拒否、Host ヘッダ許可リスト（DNS rebinding 対策）、
CSRF 対策として Origin が許可オリジン以外のリクエストと `Sec-Fetch-Site: cross-site` を 403、
本文付き POST は `application/json` 必須（415。ブラウザはプリフライト無しでこの型を送れない）、
CORS と Origin 検査は Studio UI の完全一致オリジン `http://127.0.0.1:3000` / `http://localhost:3000` のみ
（#192 L1。同じマシンの別ポートのローカル Web アプリは 403。UI を別ポートで配信するときはサーバ運用者が
`musica serve --allow-origin http://127.0.0.1:<port>` で完全一致のループバックオリジンを追加する。
ワイルドカード・パス・ループバック以外のホストは拒否）、リクエスト本文上限 `8 × MAX_SOURCE_BYTES`
（ストリーミング本文も計数）と `source` 単体の `MAX_SOURCE_BYTES` 上限（413）、未知フィールドは 422
（API キー等を受け取る欄は存在しない。422 の各項目は `loc` と `msg` だけで、入力値・`ctx`・URL は返さず、
未知キーは `<key>`、不正な判別タグや未知の `schema_version` は繰り返さず、パスは置換する #207。独自バリデータと移行のエラーは位置と規則だけを書き、id や名前などの値は繰り返さない #217）、ファイル配信はジョブ id/ファイル名の正規表現・`..` 拒否・
シンボリックリンク拒否・解決後のディレクトリ包含検査、ジョブ結果・エラー中のローカルパスは置換（資産ルートは
`<root:label>`、ジョブ/ホームは `<jobs>` / `<musicascript-home>`、その他の絶対パスや `~/…` は `<path>`）。
リクエスト由来の値でシェルを実行しない。`/check` `/compile` `/format` には壁時計上限がなく、
ソース長・イベント数・繰り返し・再帰深さのコンパイラ上限に依存する。
既知の残余: ファイル配信は検査後に `FileResponse` で開くため、ジョブディレクトリに書き込めるローカル攻撃者による
TOCTOU（検査と open の間の差し替え）は理論上残る（Range 再生対応を優先）。認証トークンは無い。

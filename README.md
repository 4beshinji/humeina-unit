# humeina-unit

合成音声ソフトの「読み」と「演じ分け」を、辞書と LLM で補う日本語読み上げツールです。

合成音声ソフトに付属する辞書は、人名・作品固有の語・英字・数式をよく読み間違えます。また、
台詞と地の文を区別せずに同じ調子で読みます。このプロジェクトは、合成前のテキストを分析して
次のことを行います。

- 正しい読みを決める
- 誰が話しているか、どんな場面・感情かを判断する
- 判断に合わせて読み上げのパラメータを調整する

計算資源を大量に使う LLM は、ルールと辞書で決めきれない箇所にだけ使います。

> **背景**: もともとは VOICEROID EX+ の弱い辞書を LLM で補う目的で設計されました。現在の
> 合成先は VoiSona Talk・VOICEVOX・VOICEPEAK です。名前は、異常な計算資源を要求する LLM を
> 『ARMORED CORE V』のオーバードウェポン（OW）に見立てたものです。OW は規格外の兵器を AC に
> 無理やり接続する装備で、装着すると「不明なユニットが接続されました」と警告されます。
> あなたのボイロ（広義）に不明なユニットを接続させましょう！

## 音声品質の改善でやっていること

### 1. 読みを直す

合成エンジンに渡す前に、次の優先順位で読みを決めます。

| 優先度 | 読みの出どころ | 例 |
| --- | --- | --- |
| 1 | 出現箇所ごとの明示修正 | この 1 か所だけ「一日」を「いちにち」と読む |
| 2 | 原文のルビ | `<ruby>小鳥遊<rt>たかなし</rt></ruby>` |
| 3 | 作品辞書 | この作品の人名・地名・造語 |
| 4 | 共通辞書 | どの作品でも同じ読みになる語 |
| 5 | LLM の提案 | 英字語句などの読み候補（人が確認してから辞書に入れる） |

- **ルビ:** 青空文庫・なろう・カクヨムのルビは捨てずに、位置付きの読みとして保持します。
- **数式と英字:** 数式は同梱の数式辞書で、英字は静的な辞書と LLM で読める形に変えます。
- **原文の保持:** 原文はそのまま残し、合成用の本文だけを書き換えます。そのため字幕や
  表示用のテキストは崩れません。
- **LLM の提案:** 自動では辞書に入りません。未確認の候補として別ファイルに保存されます。

### 2. 台詞・話者・場面を見分ける

- **分類:** 本文を地の文・台詞（`「」`）・心内語（`（）` や `『』`）に分けます。複数行にわたる台詞も、
  ひとつの発話として扱います。
- **話者:** 話者は、発話動詞や既知の人物などの根拠があるときだけ確定します。根拠がなければ
  「未解決」のまま残し、当て推量で埋めません。
- **場面・感情:** 場面（戦闘・日常など）と感情（喜び・悲しみなど）は LLM が判断します。
  判断結果は `scene_params.yaml` の規則で速度・ピッチ・抑揚などに変換されます。

### 3. LLM を必要な箇所だけに使う

演出は `expression.policy`、読みは `pronunciation.llm` で、LLM に送る範囲を別々に選べます。

| `expression.policy` | 動作 | 向いている用途 |
| --- | --- | --- |
| `off` | LLM を使わず、辞書・ルビ・ルールだけで読む | 一般の文章、LLM を用意できない環境 |
| `selective` | 未解決の台詞・心内語だけを LLM に送る | 小説を少ない計算量で読む |
| `full`（既定） | 場面区切り以外をすべて LLM で分析する | 小説の全体に演出を付ける |

1 回に送る量は、モデルの文脈長と出力の上限から計算して分割します。分析結果は発話計画
（UtterancePlan）として保存されます。辞書を変えたときだけ分析をやり直します。合成エンジンを
変えただけなら、保存済みの分析を再利用します。

### 4. 声を自分好みに合わせる

| エンジン | 調整方法 |
| --- | --- |
| VOICEVOX | `yomiage configure` で話速・ピッチ・抑揚・音量を試聴しながら調整する |
| VoiSona Talk | `yomiage tune` で、パラメータ範囲・人物の型（アーキタイプ）別プリセット・感情・ノイズを順に詰める |
| VOICEPEAK | `yomiage vp-tune` で同じ手順を行う |

キャラクターごとの声は `yomiage characters assign <名前> <ボイスID>` で固定できます。

> 誤読数や自然さの聴感評価、実モデルでの精度・計算量の測定はまだ終わっていません
> （[改善計画](docs/improvement/speech-quality-refactoring-plan.md) の第 9 節）。

## はじめかた

必要なもの:

- Linux と Python 3.12 以降
- [uv](https://docs.astral.sh/uv/)
- ffmpeg と `aplay`
- 合成エンジン 1 つ（ここでは無料の VOICEVOX を Docker で使います）

```bash
git clone https://github.com/4beshinji/humeina-unit.git
cd humeina-unit
uv sync
sudo apt install ffmpeg alsa-utils

docker compose -f infra/docker-compose.yml up -d voicevox   # VOICEVOX を起動
uv run yomiage configure                                    # LLM・声・API key を対話で設定
uv run yomiage read "https://www.aozora.gr.jp/cards/000879/files/127_15260.html"
```

- **LLM の既定:** クラウドの OpenCode Go です（API key が必要）。
  ローカルの llama.cpp を使う場合は、`YOMIAGE_LOCAL_LLM_ENABLED=true` と
  `YOMIAGE_LLM_PROVIDER=local` を設定します。
- **LLM が使えない場合:** 辞書とルールだけで読み上げます。
- **途中でやめた場合:** `uv run yomiage resume` で続きから再開できます。

## 辞書と分析範囲の設定

ユーザー設定（`~/.config/humeina-unit/config.yaml`）に次のように書きます。

```yaml
pronunciation:
  dictionaries:
    common: dictionaries/common.yaml
    work: dictionaries/my-novel.yaml
  detect: [explicit, latin]    # 明示範囲と英字語句を読みの問い合わせ候補にする
  llm: propose                 # off / propose。辞書で決まらない候補だけ LLM に提案させる
expression:
  content_kind: novel          # plain（一般文章） / novel（小説） / script（台本）
  policy: selective            # off / selective / full
```

旧形式の `analysis:` 節も読み込めます（読み込み時に上の形式へ変換し、warning を出します）。

辞書ファイルの例です。`before` / `after` を付けると、前後の文字列が一致する箇所だけに適用されます。

```yaml
schema_version: 1
status: confirmed
entries:
  - id: takanashi
    surface: 小鳥遊
    reading: たかなし
    version: "1"
  - id: first-day
    surface: 一日
    reading: ついたち
    version: "1"
    after: に集合
```

LLM の提案は `status: proposed` のファイルに保存されます。内容を確認し、正しいものだけを
確認済みの辞書へ移してから使います。詳しくは [設定リファレンス](docs/configuration.md#analysis)
と [NLP パイプライン](docs/nlp-pipeline.md) を参照してください。

## おまけ: 接続と周辺機能

品質改善の結果は、次の経路から使えます。いずれも同じ発話計画と合成処理を通るため、
どの入口でも読みと演じ分けは変わりません。

### 合成エンジン

| エンジン | 接続方法 | 指定方法 |
| --- | --- | --- |
| VOICEVOX（既定） | Docker の HTTP Engine | `-p voicevox` |
| VoiSona Talk | Windows VM 上の REST API | `-p voisona` |
| VOICEPEAK | ローカルの CLI | `-p voicepeak` |

既定のエンジンは `YOMIAGE_TTS_PRIMARY_PROVIDER` で変えられます。失敗時に別のエンジンへ切り替える
設定もあります（[TTS Provider](docs/tts-providers.md)）。

### 入口

| 入口 | 使い方 |
| --- | --- |
| その場で聞く | `yomiage read <URL>`（青空文庫・なろう・カクヨム・一般 Web）/ `yomiage resume` |
| 音声ファイル・動画にする | `yomiage batch run <URL>`（`-f mp3`、`--chapters 1-5`、`--video`）、`batch status <作品ID>`、`batch retry <作品ID>` |
| Firefox で開いているページ | `yomiage serve` を起動して [Firefox 拡張](docs/firefox-extension.md) を読み込む |
| 動画用の台本素材 | `yomiage studio synth script.txt --format ymm4` |
| REST API | `yomiage serve`（既定 `127.0.0.1:8030`）、[REST API](docs/api-reference.md) |
| Python SDK | `from yomiage import TTSBridge, TextAnalyzer, Pipeline`、[Python SDK](docs/sdk-reference.md) |
| ニュース RSS・Slack | `uv sync --extra news` / `--extra slack` を入れてから `yomiage news` / `yomiage slack` |

- **出力先:** Batch の成果物は `~/.local/share/humeina-unit/output/works/{作品ID}/runs/{実行ID}/` に
  作られます（`-o` か `YOMIAGE_OUTPUT_DIR` で変更できます）。合成に失敗した文が残っている間は、
  欠けた音声を結合しません（[Batch パイプライン](docs/batch-pipeline.md)）。
- **外部公開:** API を自分の PC の外に公開する場合は `YOMIAGE_API_TOKEN` が必須です。TLS や
  Firewall は自分で用意してください。

### 設定ファイルの場所

| 内容 | 既定の場所 | 変更する環境変数 |
| --- | --- | --- |
| ユーザー設定・辞書・`.env`・プロファイル | `~/.config/humeina-unit/` | `YOMIAGE_USER_CONFIG_DIR` |
| データ（ブックマークなど） | `~/.local/share/humeina-unit/` | `YOMIAGE_DATA_DIR` |
| 出力（音声・動画） | `~/.local/share/humeina-unit/output/` | `YOMIAGE_OUTPUT_DIR` |

標準設定はパッケージに同梱されています。リポジトリ直下の `config/` は読み込まれません。

## うまくいかないとき

| 症状 | 確認すること |
| --- | --- |
| 固有名詞を読み間違える | 作品辞書に登録したか。ルビのあるページなら取得元の本文にルビが残っているか |
| 台詞の話者が決まらない | 根拠がない台詞はわざと未解決にしている。`expression.policy` を `selective` / `full` にする |
| 場面・感情に合わせた読み分けがされない | `expression.policy` が `off` になっていないか、LLM の API key・接続先 |
| 音が出ない | `aplay` が入っているか。`curl http://localhost:50021/version` で VOICEVOX が応答するか |
| `news` / `slack` がエラーで終わる | 追加機能を入れたか（`uv sync --extra news` など） |

## ドキュメント

音声品質:

| 文書 | 内容 |
| --- | --- |
| [NLP パイプライン](docs/nlp-pipeline.md) | 読みの優先順位、分類・話者、LLM の窓と予算 |
| [読み補正・合成品質の改善計画](docs/improvement/speech-quality-refactoring-plan.md) | 所見、LLM 利用の削減、評価の状況 |
| [設定リファレンス](docs/configuration.md) | `analysis`・辞書・LLM の設定、環境変数、パス |
| [アーキテクチャ](docs/architecture.md) / [ADR 索引](docs/adr/README.md) | 発話計画の共有と依存方向 |

接続・運用:

| 文書 | 内容 |
| --- | --- |
| [インストール](docs/installation.md) | 各合成エンジン・LLM の準備 |
| [CLI リファレンス](docs/cli-reference.md) | コマンドとオプション（正は `yomiage --help`） |
| [TTS Provider](docs/tts-providers.md) | VoiSona / VOICEVOX / VOICEPEAK |
| [Batch パイプライン](docs/batch-pipeline.md) | plan/run、partial、成果物、動画 |
| [Firefox 拡張](docs/firefox-extension.md) | 導入、本文抽出、操作 |
| [REST API](docs/api-reference.md) / [Python SDK](docs/sdk-reference.md) | プログラムから使う |
| [API key 保管方針](docs/credential-storage.md) | secret の保管と対話設定 |
| [virtiofs](docs/virtiofs-setup.md) | VoiSona VM へのファイル出力 |
| [配置依存の変更](docs/path-independence.md) / [移行手順](docs/migration.md) | 旧環境・旧成果物の移行 |
| [改善ロードマップ](docs/improvement/README.md) | 残課題と Definition of Done |

## 開発者向け

```bash
uv sync --extra dev
uv run python -m pytest -q -m "not e2e and not packaging"   # CI と同じ範囲
uv run python -m ruff check src/ tests/
```

- 実サービスを使う E2E テスト（marker `e2e`）は、サービスがなければ skip されます。
- 課金が発生する LLM テストは `RUN_PAID_LLM_TESTS=1` を指定したときだけ実行されます。

HEMS/MQTT 連携や常駐クラウドサービスは提供していません。

## ライセンス

Private

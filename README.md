# humeina-unit

Web 小説や記事の日本語テキストを、VOICEVOX・VoiSona Talk・VOICEPEAK で読み上げるツールです。
台詞と地の文を見分け、場面や感情に合わせて読み方を変えます。その場で聞くことも、作品を
まるごと音声ファイルや動画にすることもできます。

コマンドは `yomiage` です。CLI のほかに、Firefox 拡張・REST API・Python SDK からも使えます。

## できること

| やりたいこと | 使うもの |
| --- | --- |
| Web 小説（青空文庫・小説家になろう・カクヨム）や Web 記事を聞く | `yomiage read <URL>` |
| 途中でやめた作品を続きから聞く | `yomiage resume` |
| ブラウザで開いているページや選択範囲を聞く | [Firefox 拡張](docs/firefox-extension.md) |
| 作品をまるごと音声ファイル（wav / mp3 / flac）や字幕付き動画にする | `yomiage batch run <URL>` |
| 台本から動画用の音声素材を作る（YMM4 形式など） | `yomiage studio synth <台本>` |
| 声・話速などを調整する、キャラクターに声を割り当てる | `yomiage configure` / `tune`（VoiSona） / `vp-tune`（VOICEPEAK） / `voices` / `characters` |
| ニュース RSS や Slack を読み上げる（追加インストールが必要） | `yomiage news` / `yomiage slack` |
| 自分のプログラムから使う | [REST API](docs/api-reference.md) / [Python SDK](docs/sdk-reference.md) |

## 必要なもの

- Linux（Ubuntu 22.04 以降を推奨）と Python 3.12 以降
- [uv](https://docs.astral.sh/uv/)（Python の依存管理ツール）
- 音声合成エンジン（次のいずれか 1 つ以上）
  - **VOICEVOX**: 無料。Docker で起動できるので、初めての方にはこれがおすすめです。
  - **VoiSona Talk**: Windows VM 上で動かします。
  - **VOICEPEAK**: ローカルにインストールした CLI を使います。
- ffmpeg（音声の結合や動画の生成に使います）
- 再生用の `aplay`（ALSA）。無い場合は `sounddevice` で再生します。
- 場面・感情の分析に使う LLM（任意）
  - 既定はクラウドの OpenCode Go で、API key が必要です。
  - ローカルの llama.cpp も選べます。
  - LLM が使えない場合も読み上げはできますが、場面・感情に合わせた読み分けは既定の読み方になります。

## はじめかた（VOICEVOX の例）

### 1. インストール

```bash
git clone https://github.com/4beshinji/humeina-unit.git
cd humeina-unit
uv sync --extra all        # ニュース・Slack・動画の追加機能も含めて入れる場合
sudo apt install ffmpeg alsa-utils
```

本体だけでよい場合は `uv sync` でも構いません。追加機能は後から `--extra news` などで足せます。
詳しくは [インストール](docs/installation.md#optional-extra) を参照してください。

### 2. VOICEVOX を起動する

```bash
docker compose -f infra/docker-compose.yml up -d voicevox
curl http://localhost:50021/version      # バージョンが返れば起動しています
```

### 3. 初期設定をする

```bash
uv run yomiage configure
```

対話形式で次の項目を順に選びます。

1. 使う LLM と音声エンジン
2. OpenCode Go の API key の保管方法
3. VOICEVOX のキャラクターとスタイル
4. 話速・ピッチ・抑揚・音量

値を変えるたびに試聴できます。API key は設定ファイルには書かれず、使える環境では KWallet に
保管されます（[API key 保管方針](docs/credential-storage.md)）。

### 4. 読み上げる

```bash
uv run yomiage read "https://www.aozora.gr.jp/cards/000879/files/127_15260.html"
```

途中で止めたら、`uv run yomiage resume` で続きから再開できます。

## 使いかた

### その場で聞く

```bash
uv run yomiage read "<URL>"                 # 設定した音声エンジンで読み上げる
uv run yomiage read "<URL>" -p voicevox     # 音声エンジンを指定する
uv run yomiage resume                       # 最後に聞いた位置から再開する
```

### 音声ファイル・動画にする

```bash
uv run yomiage batch run "<URL>"                          # 分析 → 合成 → 結合
uv run yomiage batch run "<URL>" --chapters 1-5 -f mp3    # 章を絞って mp3 で出力する
uv run yomiage batch run "<URL>" --video                  # 動画も作る
uv run yomiage batch status <作品ID>                      # 進み具合を見る
uv run yomiage batch retry <作品ID>                       # 失敗した文だけ合成し直す
```

成果物は現在のディレクトリの `output/works/{作品ID}/runs/{実行ID}/` に作られます
（出力先は `-o` で変更できます）。作品 ID はこのパスの `works/` の次の部分です。合成に失敗した文が
残っている間は、欠けた音声を結合しません。詳しくは [Batch パイプライン](docs/batch-pipeline.md)
を参照してください。

### ブラウザから聞く

`uv run yomiage serve` でローカルサーバーを起動し、Firefox 拡張を読み込みます。
ログインが必要なページや JavaScript で描画されるページも、表示中の本文を読み上げられます。
導入方法は [Firefox 拡張](docs/firefox-extension.md) を参照してください。

### 動画用の音声素材を作る

```bash
uv run yomiage studio synth script.txt --format ymm4
```

台本（.txt / .csv / .json）の各台詞を合成して、YMM4 で取り込める形式で書き出します。

### プログラムから使う

```bash
uv run yomiage serve        # http://127.0.0.1:8030 で起動
curl -X POST http://127.0.0.1:8030/api/yomiage/synthesize \
  -H 'Content-Type: application/json' \
  -d '{"text":"テスト読み上げです","output_format":"wav"}' --output output.wav
```

Python から使う場合は `from yomiage import TTSBridge, TextAnalyzer, Pipeline` で import します
（[Python SDK](docs/sdk-reference.md)）。

自分の PC 以外からもつながるように公開する場合は、`YOMIAGE_API_TOKEN` を必ず設定してください。
token がないと起動しません。`/health` 以外の API には Bearer 認証がかかります。TLS や Firewall は
自分で用意してください（[REST API](docs/api-reference.md)）。

## 音声エンジンと LLM の切り替え

`configure` で選んだ設定のほかに、環境変数でも切り替えられます。`read` と `batch` では
コマンドのオプションでも指定できます。

| 対象 | 選択肢 | 指定方法 |
| --- | --- | --- |
| 音声エンジン | `voicevox`（既定） / `voisona` / `voicepeak` | `YOMIAGE_TTS_PRIMARY_PROVIDER`、`read -p`、`batch run --mode` |
| LLM | `opencode_go`（既定） / `local`（llama.cpp） | `YOMIAGE_LLM_PROVIDER` |

ローカル LLM は、明示的に有効にしたときだけ使われます。

```bash
YOMIAGE_LOCAL_LLM_ENABLED=true YOMIAGE_LLM_PROVIDER=local uv run yomiage read "<URL>"
```

VoiSona Talk・VOICEPEAK・llama.cpp の準備方法は [インストール](docs/installation.md) と
[TTS Provider](docs/tts-providers.md) を参照してください。

## 設定ファイルの場所

| 内容 | 既定の場所 | 変更する環境変数 |
| --- | --- | --- |
| ユーザー設定・`.env`・プロファイル | `~/.config/humeina-unit/` | `YOMIAGE_USER_CONFIG_DIR` |
| データ（ブックマークなど） | `~/.local/share/humeina-unit/` | `YOMIAGE_DATA_DIR` |
| API・SDK の出力（音声・動画） | データディレクトリの `output/` | `YOMIAGE_OUTPUT_DIR` |
| CLI `batch` の出力 | 現在のディレクトリの `output/` | `batch` の `-o` オプション |

接続先や secret は `~/.config/humeina-unit/.env` か環境変数で指定します。リポジトリの
`.env.example` が雛形です。標準設定はパッケージに同梱されています。リポジトリ直下の `config/` は
読み込まれません。詳しくは [設定リファレンス](docs/configuration.md) を参照してください。

## うまくいかないとき

| 症状 | 確認すること |
| --- | --- |
| 音が出ない | `aplay` が入っているか。`curl http://localhost:50021/version` で VOICEVOX が応答するか |
| `news` / `slack` がエラーで終わる | 追加機能を入れたか（`uv sync --extra news` など） |
| 場面・感情に合わせた読み分けがされない | LLM の API key、またはローカル LLM の設定 |
| 読み上げ範囲がおかしい（Firefox） | 読みたい部分を選択して実行するか、「URLから取得」を試す |
| 結合や動画の生成で失敗する | ffmpeg が入っているか。`batch status` で失敗した文がないか |

## ドキュメント

| 文書 | 内容 |
| --- | --- |
| [インストール](docs/installation.md) | 依存、各音声エンジン・LLM の準備 |
| [CLI リファレンス](docs/cli-reference.md) | コマンドとオプション（正は `yomiage --help`） |
| [設定リファレンス](docs/configuration.md) | 設定項目、環境変数、パス |
| [API key 保管方針](docs/credential-storage.md) | secret の保管と対話設定 |
| [Firefox 拡張](docs/firefox-extension.md) | 導入、権限、本文抽出、操作 |
| [Batch パイプライン](docs/batch-pipeline.md) | plan/run、partial、成果物、動画 |
| [TTS Provider](docs/tts-providers.md) | VoiSona / VOICEVOX / VOICEPEAK |
| [NLP パイプライン](docs/nlp-pipeline.md) | 分類・話者・シーン分析 |
| [REST API](docs/api-reference.md) | endpoint、認証、制限 |
| [Python SDK](docs/sdk-reference.md) | `TTSBridge`、`TextAnalyzer`、`Pipeline` |
| [virtiofs](docs/virtiofs-setup.md) | VoiSona VM へのファイル出力 |
| [配置依存の変更](docs/path-independence.md) | 共有領域・ランタイムデータの配置と旧環境の移行 |
| [移行手順](docs/migration.md) | 旧形式の成果物のバックアップ・取り込み・切り戻し |

## 開発者向け

```bash
uv sync --extra dev
uv run python -m pytest -q -m "not e2e and not packaging"   # CI と同じ範囲
uv run python -m ruff check src/ tests/
```

- 実サービスを使う E2E テスト（marker `e2e`）は、サービスがなければ skip されます。
- 課金が発生する LLM テストは `RUN_PAID_LLM_TESTS=1` を指定したときだけ実行されます。
- 設計については [アーキテクチャ](docs/architecture.md) と [ADR 索引](docs/adr/README.md) を参照してください。
- 作業計画については [改善ロードマップ](docs/improvement/README.md) と
  [読み補正・合成品質の改善計画](docs/improvement/speech-quality-refactoring-plan.md) を参照してください。

HEMS/MQTT 連携や常駐クラウドサービスは提供していません。

## ライセンス

Private

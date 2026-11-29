# 設定リファレンス

設定は `load_settings()`/`Settings`（新規コード）または互換用 `load_config()`（legacy
Provider/CLI）から読み込みます。解決順は次のとおりです。

1. wheel に同梱された immutable 標準 YAML
2. `YOMIAGE_USER_CONFIG_DIR` のユーザー YAML
3. YAML 内 `${VAR}` 展開と `YOMIAGE_*` 環境変数
4. `overrides` など呼び出し側の明示値

相対パスは、その値を定義した YAML のディレクトリを基準に絶対化します。環境変数・
明示 overrides の相対値はユーザー設定ディレクトリが基準です。`base_dir` を渡す場合は
それを基準にします。標準 YAML は `importlib.resources` から読み込みます。
CLI の入力ファイルや明示した `--output` は、通常どおり呼び出し時の CWD が基準です。

## ファイルとパスの境界

| 種類 | 既定値/例 | 編集可否 |
| --- | --- | --- |
| 標準設定 | `yomiage/resources/config/{default,voices,scene_params,math_dict}.yaml` | 不可（wheel 内） |
| ユーザー設定 | `~/.config/humeina-unit/config.yaml` または `settings.yaml` | 可 |
| Batchプロファイル | `batch.voice_profile_dir` 等で指定したディレクトリ | 可 |
| runtime data | `~/.local/share/humeina-unit/`（`YOMIAGE_DATA_DIR`） | 可/バックアップ対象 |
| Batch output | `~/.local/share/humeina-unit/output/`（`YOMIAGE_OUTPUT_DIR` または `batch.output_dir`） | 可/成果物 |
| assets | `~/.local/share/humeina-unit/assets/`（`YOMIAGE_ASSETS_DIR`） | 可 |
| Job DB | `~/.local/share/humeina-unit/jobs.sqlite3`（`YOMIAGE_SQLITE_PATH`） | 可/バックアップ対象 |

`XDG_CONFIG_HOME` / `XDG_DATA_HOME` が指定されている場合は各 XDG ディレクトリを使います。
共有音声の既定はデータディレクトリ内の `voisona/` で、最終出力先とは独立します。

`.env` はユーザー設定ディレクトリから読み込み、プロセス環境変数を優先します。
任意の `.env` は `YOMIAGE_ENV_FILE=/absolute/path/to/.env` で指定します。
親ディレクトリやチェックアウトを暗黙に探索しません。

checkout の `config/` を開発用に使う場合は `load_config(config_dir=Path("config"))` または
`Settings.from_yaml("config", base_dir=...)` のように明示します。インストール後の標準値を
リポジトリ相対パスから解決しないでください。

## 主要な YAML セクション

### `tts`

```yaml
tts:
  primary_provider: voicevox      # voisona / voicevox / voicepeak
  fallback_provider: null         # primary と同じ値は禁止
  lookahead_chunks: 5
  max_chunk_chars: 200
```

### Provider

```yaml
voisona:
  url: ${VOISONA_URL:-http://localhost:32766}
  username: ${VOISONA_USERNAME}
  password: ${VOISONA_PASSWORD}
  default_voice: nurse-robot-type-t_ja_JP

voicevox:
  url: ${VOICEVOX_URL:-http://localhost:50021}
  default_speaker: 47

voicepeak:
  path: /absolute/path/to/voicepeak
  default_narrator: "Otomachi Una"
  max_chars: 140
```

`Settings` では同じ内容を `providers.voisona` / `providers.voicevox` /
`providers.voicepeak` に正規化します。primary Provider が有効な場合、VoiSona の username/password、
VOICEPEAK の executable path など必要値を起動前に検証します。無効な fallback の secret は要求
されません。

### `llm` とニュース

```yaml
llm:
  providers:
    local:
      type: llama_cpp
      base_url: ${LLAMA_CPP_URL:-http://127.0.0.1:8080/v1}
      model: ${LLAMA_CPP_MODEL:-Qwen3.8-27B}
      protocol: chat_completions
      context_tokens: 32768
      timeout_seconds: 600
      min_output_tokens: 512
      enabled: false
    opencode_go:
      type: opencode_go
      base_url: https://opencode.ai/inference/go
      api_key: ${OPENCODE_GO_API_KEY:-}
      model: ${OPENCODE_GO_MODEL:-deepseek-v4.1-flash}
      protocol: auto
      context_tokens: 131072
      min_output_tokens: 8192   # 推論が出力上限を使い切って本文が空にならないよう広げる
      enabled: true
  routes:
    scene_analysis: {provider: opencode_go, max_output_tokens: 16384}
    news_summary: {provider: opencode_go, max_output_tokens: 16384}
    urgency_scoring: {provider: opencode_go, max_output_tokens: 4096}
  fallback:
    order: [opencode_go]
    "on": [unavailable, timeout, rate_limit]

news:
  urgency_threshold: 0.8
  sources: [nhk_main, bbc_world, guardian_world]
  tts: {speed: 1.1}
```

### 定額契約の CLI を使う provider（Claude / Codex）

Claude と Codex の定額契約は、端末に入っている公式 CLI を非対話で起動して使います。
ログインは各 CLI（`claude auth login` / `codex login`）で済ませてください。本ツールは資格情報を
読みません。既定では無効です。

```yaml
llm:
  providers:
    claude_cli:
      type: claude_cli
      command: claude
      model: ${YOMIAGE_CLAUDE_MODEL:-haiku}
      enabled: true
    codex_cli:
      type: codex_cli
      command: codex
      model: ${YOMIAGE_CODEX_MODEL:-}          # 空なら Codex CLI 側の既定モデル
      extra_args: ["-c", 'model_reasoning_effort="low"']
      enabled: true
  routes:
    reading_proposal: {provider: claude_cli, max_output_tokens: 8192}
  fallback:
    order: [opencode_go]
```

- 読み提案の task 名は `reading_proposal` です。旧名 `llm.routes.romanization` は読み込み時に
  `reading_proposal` へ変換し、warning を出します（次のリリースで削除予定）。
- 1 要求ごとにプロセスを起動するので、1 要求に数秒かかります。事前スキャンや batch 向けです。
- ツールを無効化し、空の一時ディレクトリと最小限の環境変数で起動します。API key や `YOMIAGE_*` は
  CLI へ渡しません。Codex は Web 取得などのツールが残るため、完全な無効化ではありません。
- `temperature` と出力 token 上限は指定できません。`timeout_seconds`（既定 180）と
  `max_concurrency`（既定 1）は指定できます。
- API を非 loopback で bind している場合、CLI provider が有効だと起動時にエラーになります。
- 定額契約を自動実行に使ってよいかは、各契約の利用条件を確認してください。

Provider（接続先）とProtocol（`chat_completions` / `responses` / `messages`）は独立しています。
OpenCode Go が既定で、API keyは環境変数・KWallet・所有者専用のOpenCode認証ファイルの
いずれかから実行時にだけメモリへ読み込みます。本文、完全URL、API keyはmetrics、manifest、
Job DBへ保存されません。旧`ollama:`は`ollama_legacy`へ自動変換され、deprecation warningを
出します。

OpenCode Goへ小説、ニュース、Slack本文を送る前に、利用モデルのprivacy条件を確認してください。
標準fallbackにローカルLLMは含まれません。ローカルLLMを使うには、`local.enabled: true` と
task routeの`provider: local`を両方指定するか、環境変数
`YOMIAGE_LOCAL_LLM_ENABLED=true YOMIAGE_LLM_PROVIDER=local`を指定します。

`yomiage configure`はAPI keyをYAMLへ書かず、`secrets.opencode_go`へKWallet、既存OpenCode
mode 0600ファイル、または環境変数の参照だけを保存します。詳細は
[API key保管方針](credential-storage.md)を参照してください。

クラウド既定では、呼び出し側が小さな値を指定しても`min_output_tokens: 2048`を確保し、
`max_output_tokens`は通常taskで8192〜16384、短い採点でも4096とします。上限は暴走・課金事故を
防ぐガードであり、回答の短さを強制する値ではありません。短さと形式はprompt、JSON schema、
response validationで制御します。ローカルLLMを選択した場合も最低512を確保し、VRAM/生成時間向け
の別上限（通常2048〜8192、採点1024）へ切り替わります。OpenCode Go公式catalogはQwen3.8 Flashの
context上限を掲載していないため、クラウド設定の`context_tokens`は保守的な128Kです。

### `batch`

```yaml
batch:
  output_dir: output
  default_mode: voicevox
  analysis_window_chars: 3000
  analysis_window_sentences: 25
  analysis_strategy: single_pass
  manifest_save_interval: 10
  silence_duration: 1.5
  concat_format: wav
  cleanup_after_concat: false
  voisona_vm_mount: Z:  # 互換入力。新規設定は voisona.vm_mount
  voice_profile_dir: ~/.config/humeina-unit/voice_profiles
  voicevox_profile_dir: ~/.config/humeina-unit/voicevox_profiles
  voicepeak_profile_dir: ~/.config/humeina-unit/voicepeak_profiles
  synth_concurrency: 1
```

`analysis_window_sentences`はモデルcontextではなく1batchの最大項目数です。実際の分割は
`context_tokens`、出力token予算、安全率から決まり、`analysis_strategy: exhaustive`だけが品質比較用の
旧2-pass相当動作を有効にします。`output/works/{work_id}/plans/{plan_id}.json` と `runs/{run_id}/` が
新しい保存形式です。
旧 manifest は読み取り互換ですが、既存ファイルを上書きして移行しません。`synth_concurrency`
は 1 以上 256 以下です。

### `server` と `storage`

```yaml
server:
  host: 127.0.0.1
  port: 8030
  api_token: ${YOMIAGE_API_TOKEN}
  max_body_bytes: 1048576
  max_text_chars: 100000
  max_url_response_bytes: 10485760
  job_queue_size: 64
  max_active_jobs: 65
  client_rate_limit: 60
  client_rate_window_seconds: 60

storage:
  data_dir: data
  output_dir: output
  assets_dir: assets
  sqlite_path: data/jobs.sqlite3
  ffmpeg_executable: null
```

`server.host` の既定は loopback です。非 loopback bind は token がないと拒否されます。
`/health` と `/health/live` 以外の endpoint に Bearer 認証を付ける場合は、[REST API](api-reference.md)
の起動手順に従います。本文、URL取得サイズ、job admission、rate limit は API 側でも検証されます。

## 環境変数

Provider/LLM の接続先は従来の変数も受け付けます。パス・運用制御は `YOMIAGE_*` を優先します。

| 変数 | 用途 |
| --- | --- |
| `VOISONA_URL`, `VOISONA_USERNAME`, `VOISONA_PASSWORD` | VoiSona 接続/認証 |
| `VOICEVOX_URL` | VOICEVOX 接続 |
| `VOICEPEAK_PATH` | VOICEPEAK executable |
| `OPENCODE_GO_API_KEY`, `OPENCODE_GO_MODEL` | 標準OpenCode Go接続 |
| `YOMIAGE_LLM_PROVIDER` | LLM選択（`opencode_go` / `local`） |
| `YOMIAGE_LOCAL_LLM_ENABLED` | ローカルLLMの明示的な有効化 |
| `LLAMA_CPP_URL`, `LLAMA_CPP_MODEL` | 任意llama.cpp接続/model alias |
| `YOMIAGE_LLM_GPU_DEVICE`, `LLAMA_MODEL_PATH` | ROCm GPU選択/server起動 |
| `OLLAMA_URL`, `OLLAMA_MODEL`, `OLLAMA_SUMMARY_MODEL` | 旧Ollama rollback |
| `GEMINI_API_KEY` | ニュース用 Gemini fallback |
| `YOMIAGE_USER_CONFIG_DIR` | ユーザー設定/プロファイル root |
| `YOMIAGE_DATA_DIR`, `YOMIAGE_OUTPUT_DIR`, `YOMIAGE_ASSETS_DIR` | data/output/assets |
| `YOMIAGE_SQLITE_PATH` | JobRepository DB |
| `YOMIAGE_FFMPEG_EXECUTABLE` | ffmpeg の絶対パス |
| `YOMIAGE_API_TOKEN` | 外部 bind と API Bearer token |
| `YOMIAGE_SERVER_MAX_TEXT_CHARS`, `YOMIAGE_SERVER_MAX_BODY_BYTES` | API 入力上限 |
| `YOMIAGE_SERVER_MAX_URL_RESPONSE_BYTES` | URL 取得 bytes 上限 |
| `YOMIAGE_SERVER_JOB_QUEUE_SIZE`, `YOMIAGE_SERVER_MAX_ACTIVE_JOBS` | admission 上限 |
| `YOMIAGE_SERVER_CLIENT_RATE_LIMIT`, `YOMIAGE_SERVER_CLIENT_RATE_WINDOW_SECONDS` | peer 単位 rate limit |
| `VOISONA_SHARED_DIR` | libvirt の source dir と一致する Linux 共有元 |
| `YOMIAGE_ENV_FILE` | 明示的に読み込む .env のパス |
| `VOISONA_VM_MOUNT` | VoiSona VM 内の file destination mount |
| `EX_VOICE_WAV_DIR` | EX voice WAV ディレクトリ |
| `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` | 任意 Slack 監視 |

HEMS/MQTT 用の設定キーや接続手順はありません。

## Python から読む

```python
from yomiage.settings import Settings
from yomiage.config import load_settings

settings = load_settings(user_config_dir="~/.config/humeina-unit")
settings = Settings.from_yaml(user_config_dir="~/.config/humeina-unit")
legacy = settings.to_legacy_dict()  # 旧 Provider/CLI adapter 用
```

公開 SDK の `PipelineConfig.from_yaml()` は互換用の軽量 DTO です。新規 application 境界では
型付き `Settings` を渡してください。Provider secret を `print(settings)` やログに出さないでください。

### `pronunciation` と `expression`

読み補正（主）と演出（従）は別々の節で設定する（[ADR-0004](adr/ADR-0004-pronunciation-expression-llm-boundaries.md)）。
CLI・RESTのReader/Batch・Studioと、`PipelineConfig.from_dict()`は同じ設定を読む。
一般文章を外部LLMなしで読む例:

```yaml
pronunciation:
  dictionaries:
    common: dictionaries/common.yaml
    work: dictionaries/my-novel.yaml
  detect: [explicit, latin]
  llm: "off"
expression:
  content_kind: plain
  policy: "off"
```

相対パスはその設定ファイルの基準ディレクトリで解決する。辞書がない場合は空辞書として扱う。
LLM は `pronunciation.llm: propose` または `expression.policy` が `off` 以外のときだけ構築する。
どちらも不要なら `llm.enabled` は自動で無効になり、資格情報の検証を起動条件にしない。
`batch.analysis_strategy: single_pass/exhaustive`は人物発見のパス数で、`expression.policy`とは別。
`exhaustive`の追加人物発見は`full`の場合だけ有効になる。

| フィールド | 既定値 | 意味 |
|---|---|---|
| `pronunciation.dictionaries.common` / `.work` | null | 確認済みYAML辞書。作品が共通より優先 |
| `pronunciation.detect` | `[explicit, latin, homograph, numeric_unit, rare_kanji, ruby]` | 問い合わせ候補の検出器（[NLPパイプライン](nlp-pipeline.md#読み補正の検出器と同梱資源)） |
| `pronunciation.max_targets` | 200 | 一文書の問い合わせ候補の上限。超過分は理由の優先順で切り、件数を plan warning に出す |
| `pronunciation.llm` | `propose` | `off` / `propose`。`propose` で LLM が無ければ規則だけで読み、plan warning を残す |
| `pronunciation.max_items` | 25 | 一要求の target 数上限 |
| `pronunciation.max_requests` | 20 | 一文書の要求数上限。超過分は未解決として plan warning |
| `pronunciation.apply_unconfirmed` | true | 回答ストアの未確認（pending）の読みを当該 run に適用する |
| `pronunciation.probe` | `batch` | エンジンの読みの取得（VOICEVOX）。`off` / `batch`（`dict scan --provider` と batch の分析）/ `always`（Reader でも） |
| `pronunciation.store_dir` | null | 回答ストア・既定辞書の置き場所。未指定時 `storage.data_dir/pronunciation` |
| `expression.content_kind` | `novel` | `plain` / `novel` / `script` |
| `expression.policy` | `off` | `off` / `selective` / `full`（旧 `llm_policy` と同じ意味）。話者・感情の LLM 分析は明示で有効にする |
| `expression.max_items` | 25 | 一窓の対象数上限 |
| `expression.max_requests` | 100 | 一回の窓分析での論理要求上限。物理要求予算は`llm.limits` |

`dictionaries.common` を省略すると `store_dir/common.yaml`、`dictionaries.work` を省略すると作品ごとの
`store_dir/works/{work_key}.yaml` を読む（`yomiage dict promote` の書き込み先と同じ）。LLM の回答は
`store_dir/answers.sqlite3` に作品ごとに残り、同じ作品では再問い合わせしない。

`probe` が有効な batch の分析では、VOICEVOX が各箇所をどう読むかを `/accent_phrases` で調べ、
`store_dir/engine_readings.sqlite3` に engine の版ごとに記録する（前後の文字列は fingerprint だけ）。
probe がある実行では難読漢字も問い合わせ、ルビの再出現はエンジンがルビどおりに読むなら確認対象から外す。
合成時は、辞書・LLM 由来の読みのうちエンジン自身の読みと一致するものを置換せずエンジンのアクセントを残す
（明示・ルビ由来の読みは常に置換する）。記録が無い・エンジンに繋がらない場合は従来どおり置換する。

窓の文脈長は `llm.providers.*.context_tokens`（route 上の候補 provider の最小値）と
`llm.limits.context_safety_ratio`、出力上限は `llm.routes.*.max_output_tokens` が正になる。

#### 旧 `analysis.*`

旧 `analysis` 節は読み込み時に設定層ごと（配布設定・利用者設定・overrides）に変換し、変換したことを
一度だけ warning に出す。書かれていない旧キーは旧既定値（`llm_policy: full`, `suggest_readings: false`）
で補うので、旧設定の利用者の挙動は変わらない。同じ層に新キーもあれば新キーを優先し、無視した旧キーを
warning に出す。変換表は[移行手順](migration.md#旧-analysis-設定の移行)を参照。

辞書は大小文字を区別し、`before`・`after`を指定すると直前・直後の文字列が一致する箇所だけ適用する。
正規表現ではなく文字列の条件である。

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

更新は`PronunciationDictionary.save()`で検証後にatomic writeできる。単一更新元を前提とし、
複数プロセスの同時編集APIは提供しない。`status: proposed`は未確認候補で、確認済み辞書として
読み込むとエラーになる。内容を確認し、必要な項目を確認済み辞書へ移してから利用する。

以前の解析範囲へ戻す場合は`novel/full`を明示する。実装自体を旧版に戻す場合は旧Plan/runを使い、
schema 2のUtterancePlan・schema 3のBatch manifestを旧版へ読み込ませない。

合成音声cacheを起動間で共有するときは、Provider設定に`cache_version`を指定する。
例えば`voicevox.cache_version: "engine-0.25-bank-20260914"`のように、確認したengine・音源の版を
識別できる値を使い、音源更新時に変更する。Providerが版を提供せず設定もない場合、標準adapterは
インスタンス固有のcache識別子を使う。同じ起動内のcache再利用は可能だが、起動間の音声cacheは
再利用しない。読み辞書と保存済みPlanの再利用には影響しない。

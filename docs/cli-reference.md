# CLI リファレンス

エントリポイントは `yomiage`（`src/yomiage/cli.py`）です。オプションの完全な表示は実装の
help を正とします。

```bash
uv run yomiage --help
uv run yomiage <command> --help
```

## 対話セットアップ

### `yomiage configure`

LLM/TTSサービス、OpenCode Go資格情報の保管先を選択します。VOICEVOXでは、最初に
キャラクター一覧から選び、次にそのキャラクターのスタイルを選びます。話速・ピッチ・抑揚・音量は
一つのメニューで上下キーにより項目を選択し、左右キーで変更します。値を変更するたびに最新設定を
バックグラウンドで合成・再生します。秘密値はユーザーYAMLへ保存しません。

```bash
yomiage configure
yomiage configure --no-preview
```

## Reader

### `yomiage read URL`

URL を取得し、リアルタイム読み上げを開始します。

```bash
yomiage read "https://www.aozora.gr.jp/cards/000879/files/127_15260.html" --provider voicevox
yomiage read "https://example.com/article" --ex-voice --verbose
```

`--provider/-p` は `voisona|voicevox|voicepeak`、`--ex-voice` は設定済み WAV クリップを有効化、
`--verbose/-v` は詳細ログです。

### `yomiage resume`

保存済み bookmark から再開します。

```bash
yomiage resume --provider voisona
```

## 読み辞書（dict）

辞書・ルビ・規則で決まらない箇所への LLM の回答を作品ごとの回答ストア
（`pronunciation.store_dir/answers.sqlite3`）に残し、確認してから確認済み辞書（YAML）へ昇格します。
一度得た回答は採否にかかわらず同じ作品で再問い合わせしません。作品キーは `--work-id` で指定するか、
`--source` に URL・ファイルを渡して計算します（同じ URL なら Reader・Batch と同じキー）。

### `yomiage dict scan SOURCE`

URL またはテキストファイルを取得し、問い合わせ候補を検出して LLM の回答を記録します。読み上げはしません。

```bash
yomiage dict scan "https://example.com/novel/1" --llm
yomiage dict scan chapter.txt --no-llm
```

`--work-id`、`--llm/--no-llm`（未指定なら `pronunciation.llm` に従う）、`--verbose/-v` を受け取り、
検出理由ごとの件数と回答の状態（`resolved/pending` など）を表示します。`--provider voicevox` を付けると
VOICEVOX の読みを probe し（`pronunciation.probe: off` なら無効）、エンジンの読みが取れた件数と
`engine_mismatch`（ルビ・辞書の読みとエンジンの読みの食い違い）の件数も表示します。

### `yomiage dict review`

回答を一覧し、採否を記録します。

```bash
yomiage dict review --source "https://example.com/novel/1"
yomiage dict review --work-id work_xxx --accept s:abcd --reject o:efgh
yomiage dict review --work-id work_xxx --accept-agreed 2
```

`--reason` で検出理由を絞り込みます。`--accept` / `--reject` は target key を複数指定でき、未知の key は
何も変えずに失敗します。`--accept-agreed N` は N 個以上の proposer が同じ読みを返し、食い違いの無い候補だけを
承認します。読みの無い回答（deferred）は承認できません。

### `yomiage dict promote`

承認済みの回答を確認済み辞書へ atomic に追記します。

```bash
yomiage dict promote --source "https://example.com/novel/1"
yomiage dict promote --work-id work_xxx --to common
```

`--to work`（既定。`pronunciation.dictionaries.work`、無ければ `store_dir/works/{work_key}.yaml`）か
`--to common`（`pronunciation.dictionaries.common`、無ければ `store_dir/common.yaml`）。出現ごとの回答
（同形異音語・明示範囲）は前後の文字列を条件に作品辞書へだけ昇格でき、`--to common` は拒否します。
id の重複や未確認ファイルへの追記は、既存辞書を変更せずに失敗します。

### `yomiage dict show` / `yomiage dict diff`

`show` は共通・作品辞書の内容と回答ストアの件数を、`diff` は承認済み回答のうち辞書に無いもの（`+`）・
読みが食い違うもの（`~`）を表示します。どちらも `--work-id` / `--source` を受け取ります。

### `yomiage dict sync`

確認済み辞書の surface 項目（前後の条件が無く、読みがかなのもの）を VOICEVOX のユーザー辞書へ反映します。

```bash
yomiage dict sync --provider voicevox --dry-run
yomiage dict sync --provider voicevox --work-id work_xxx
```

エンジンのユーザー辞書はエンジン全体の状態なので、明示実行だけで同期し、読み上げや batch からは呼びません。
既定は共通辞書だけで、`--work-id` / `--source` を付けるとその作品の辞書も加えます。登録した語の ID は
`store_dir/sync/voicevox.json` に記録し、更新・削除はその語にだけ行います（GUI などで登録された語には
触れません）。登録は VOICEVOX の既定の優先度で行うので、エンジンが既に知っている語の読みは変わりません
（変えると複合語の読みまで変わるため。その語は合成時の置換で直します）。`--dry-run` は操作の一覧だけを
表示します。

### `yomiage dict eval`

正解読み付き fixture で、provider ごとの読み提案の成績を出します。回答ストアは使いません。

```bash
yomiage dict eval --fixture tests/fixtures/pronunciation/eval_stories.json \
  --llm-provider opencode_go=glm-5.3-flash --llm-provider claude_cli --json summary.json
```

`--llm-provider` は `NAME` または `NAME=MODEL` を複数指定でき、各 provider は無効化されていても
この実行の間だけ有効にし、fallback しません。出力は検出 recall・問い合わせ数・基準（LLM なし）の正答数・
適用後の正答数・直した数・壊した数・保留率・物理要求数・1 要求の所要時間の中央値と、複数指定時の一致率です。
`--assume-probe` は難読漢字も問い合わせます。`--json` は箇所ごとの結果（表層と読みだけ）も書き出します。
実 LLM を使うので、費用・定額枠を消費します。

## Batch

Batch は `work_id` とは別に immutable な `plan_id` と実行ごとの `run_id` を記録します。新規
成果物は `output/works/{work_id}/plans/` と `runs/{run_id}/` に保存されます。

### `yomiage batch analyze URL`

Phase A（全文分析）を実行します。

```bash
yomiage batch analyze "https://ncode.syosetu.com/n1234ab/" --mode voicevox --chapters 1-5
```

| option | default | 説明 |
| --- | --- | --- |
| `--mode/-m` | 設定値（既定`voicevox`） | `voisona|voicevox|voicepeak` |
| `--chapters` | なし | `1-5` または `3` |
| `--output/-o` | 設定 `batch.output_dir` → `YOMIAGE_OUTPUT_DIR` → データ領域/`output` | output base directory |
| `--verbose/-v` | false | 詳細ログ |

### `yomiage batch synthesize WORK_ID`

既存 manifest/plan を使い Phase B の合成を行います。

```bash
yomiage batch synthesize c8113c64b0dc --mode voicevox --output output
```

`--mode/-m`、`--output/-o`、`--verbose/-v` を指定できます。

### `yomiage batch concat WORK_ID`

検証済み WAV を Phase C で結合します。

```bash
yomiage batch concat c8113c64b0dc --format mp3 --cleanup
```

`--format/-f` は `wav|mp3|flac`、`--cleanup` は個別 WAV の削除、`--output/-o` は output base
directory です。未解決文や欠損 artifact があると通常 concat は拒否されます。

### `yomiage batch run URL`

Analyze→synthesize→concat（`--video` 時は Phase D）を実行します。

```bash
yomiage batch run "https://www.aozora.gr.jp/cards/000879/files/127_15260.html" \
  --mode voicevox --format wav
yomiage batch run "https://example.com/story" --mode voicepeak --video --style portrait
```

`--mode/-m`、`--chapters`、`--output/-o`、`--format/-f (wav|mp3|flac)`、`--cleanup`、
`--video`、`--style/-s (subtitle|portrait)`、`--verbose/-v` を指定できます。

### `yomiage batch subtitle WORK_ID`

```bash
yomiage batch subtitle c8113c64b0dc --format ass
```

`--format/-f` は `ass|srt`（既定 `ass`）、`--output/-o`、`--verbose/-v` を指定できます。

### `yomiage batch video WORK_ID`

```bash
yomiage batch video c8113c64b0dc --style subtitle
```

`--style/-s` は `subtitle|portrait`、`--output/-o`、`--verbose/-v` を指定できます。partial
run から動画は生成されません。

### `yomiage batch status WORK_ID`

```bash
yomiage batch status c8113c64b0dc --output output
```

`--output/-o` と `--verbose/-v` を指定できます。status には analysis/synthesis と
`completion_status`（`complete|complete_with_warnings|partial|failed`）が反映されます。

### `yomiage batch retry WORK_ID`

```bash
yomiage batch retry c8113c64b0dc --mode voicevox
```

失敗文のみを再合成します。`--mode/-m`、`--output/-o`、`--verbose/-v` を指定できます。

`allow_partial` は REST API で明示する契約です。CLI の通常 concat/run は partial を自動で成功扱い
にしません。旧 `output/{work_id}/manifest.json` の移行は [migration.md](migration.md) を参照してください。

## Voice / Character

```bash
yomiage voices list --provider voicevox
yomiage characters list
yomiage characters assign "太郎" 47 --work-id c8113c64b0dc
```

`voices list` は `--provider/-p` と `--verbose/-v`、`characters list` は `--verbose/-v`、
`characters assign` は必須 `NAME VOICE_ID` と任意 `--work-id`/`--verbose/-v` です。

## Profile tuning

VoiSona/VOICEVOX 系:

```bash
yomiage tune range nurse-robot-type-t_ja_JP
yomiage tune preset nurse-robot-type-t_ja_JP
yomiage tune emotion nurse-robot-type-t_ja_JP --base female_young
yomiage tune noise nurse-robot-type-t_ja_JP --base female_young
yomiage tune demo nurse-robot-type-t_ja_JP
yomiage tune test nurse-robot-type-t_ja_JP male_young --emotion happy --intensity 0.7
```

`range/preset/demo` は `--text/-t`（demo はテスト文）と `--verbose/-v`、`emotion/noise` は
追加で `--base/-b`、`test` は `PRESET` 引数と `--emotion/-e`、`--intensity/-i`、`--text/-t`、
`--verbose/-v` を受け取ります。

VOICEPEAK 系:

```bash
yomiage vp-tune range "Otomachi Una"
yomiage vp-tune preset "Otomachi Una"
yomiage vp-tune emotion "Otomachi Una" --base female_young
yomiage vp-tune noise "Otomachi Una" --base female_young
yomiage vp-tune demo "Otomachi Una"
yomiage vp-tune test "Otomachi Una" male_young --emotion happy --intensity 0.7
```

チューニングの profile は checkout の `config/voice_profiles/` または
`config/voicepeak_profiles/` に保存されます。インストール環境では、実行時の作業ディレクトリと
profile path を明示してください。

## Studio

```bash
yomiage studio synth script.txt --format ymm4
yomiage studio preview script.txt --line 3
yomiage studio voices --provider voicevox
```

`studio synth SCRIPT_FILE` は `.txt/.csv/.json`、`--provider/-p`、`--output/-o`（未指定時は Batch と同じ出力領域）、
`--format/-f (ymm4|plain)`、`--pause`、`--speaker-map`、`--project/-n`、`--no-cache`、
`--verbose/-v` を受け取ります。`preview` は `--line/-l`（1-based）、provider、speaker-map、
verbose、`voices` は provider と verbose を受け取ります。

## News / Slack

News は action を positional に渡します。

```bash
yomiage news daily --output news.wav
yomiage news check --provider voicevox
yomiage news daily --gemini-key "$GEMINI_API_KEY"
```

`news` の action は `daily|check`（既定 `daily`）。共通 option は `--provider/-p`、`--output/-o`、
`--gemini-key`（`GEMINI_API_KEY` env も可）、`--verbose/-v` です。

Slack は `slack-sdk` extra と `SLACK_BOT_TOKEN`/`SLACK_APP_TOKEN` が必要です。

```bash
yomiage slack start
```

action は `start`（既定、停止は Ctrl+C）、option は `--verbose/-v` です。`news` / `slack` とも未知の action は終了コード 1 です。HEMS/MQTT command はありません。

## FastAPI server

```bash
# local-only (default)
yomiage serve
yomiage serve --host 127.0.0.1 --port 8030

# explicitly authenticated external bind
YOMIAGE_API_TOKEN='replace-with-a-long-random-token' \
  yomiage serve --host 0.0.0.0 --port 8030
```

`--host` の既定は `127.0.0.1`、`--port` の既定は `8030`、`--api-token`（env:
`YOMIAGE_API_TOKEN`）は外部 bind に必須、`--verbose/-v` は詳細ログです。非 loopback で token が
ない場合は uvicorn 起動前に拒否されます。認証、rate limit、partial semantics は
[REST API リファレンス](api-reference.md)を参照してください。

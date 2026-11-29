# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 概要

合成音声ソフトの弱い辞書と単調な読みを、辞書・ルール・LLM で補う日本語読み上げの品質改善ツール
（Python 3.12+）。もともと VOICEROID EX+ の辞書を LLM で補う目的で設計された。中核は、読み補正
（明示修正 > ルビ > 作品辞書 > 共通辞書 > LLM 提案、数式・英字）、構造分類と根拠のある話者確定、
`expression.policy` で範囲を絞った場面・感情分析、声パラメータへの変換、それらを保持する発話計画である。

合成エンジン（VoiSona Talk / VOICEVOX / VOICEPEAK）との接続、CLI / FastAPI / Python SDK / Firefox 拡張
（`browser-extension/firefox/`）、Batch・動画・Studio・ニュース・Slack は、この結果を届ける周辺機能として
扱う。ドキュメントも音声品質を主、接続を従として書く。単一プロセスのモジュラーモノリス。

HEMS/MQTT 連携、SPICE 再生、常駐クラウドサービスは現行アーキテクチャに含まれない。

## コマンド

依存管理は `uv`。`.venv/bin/pytest` の shebang が旧パスを指すことがあるため、`uv run pytest` ではなく
`uv run python -m pytest` を使う。

```bash
uv sync --extra dev

# テスト（CI と同じ範囲。e2e は外部サービス、packaging は wheel が必要）
uv run python -m pytest -q -m "not e2e and not packaging"
uv run python -m pytest tests/test_core_plan.py::test_name -q   # 単一テスト

# Lint（CI は src/ と tests/ の両方）
uv run python -m ruff check src/ tests/

# 実行
uv run yomiage --help                       # コマンド一覧の正は実装の help
uv run yomiage read "<URL>" -p voicevox
uv run yomiage batch run "<URL>" --mode voicevox
uv run yomiage serve                        # 既定 127.0.0.1:8030
```

- E2E（`tests/e2e/`, marker `e2e`）は実サービスが無ければ skip。llama.cpp 系は
  `RUN_LLAMA_CPP_E2E=1` / `RUN_LLAMA_CPP_QUALITY_E2E=1`、有料 LLM（marker `paid_llm`）は
  `RUN_PAID_LLM_TESTS=1` と `OPENCODE_GO_API_KEY`、定額契約の Claude / Codex CLI
  （marker `subscription_llm`）は `RUN_SUBSCRIPTION_LLM_TESTS=1` が必要。有料・定額のテストは明示の許可なしに実行しない。
- VOICEVOX は `infra/` の Docker Compose で起動する。

## アーキテクチャ

詳細は `docs/architecture.md` と `docs/adr/`。要点:

- **依存方向（ADR-0001）**: `interfaces`（`interfaces/cli/`, `server.py`）→ `application`
  （planning / synthesis / jobs / health）→ `core`（`UtterancePlan`, identity, job state）↔ `ports`
  （TTS / source / repository / artifact 契約）← `adapters`。`core` / `application` / `ports` は
  fastapi・typer・具象 TTS Provider（`yomiage.tts.voisona` 等）を import してはならない。
  `tests/test_architecture.py` が AST で検査する。外側の framework / Provider 依存は理由付きの
  `OUTER_IMPORT_RULES` でのみ許容する。ADR-0004 の境界（`llm/**` は `nlp` / `core.text` を、
  `application/**` は `yomiage.llm` を import しない）の移行中の例外は、所有タスク ID 付きの
  `BOUNDARY_EXCEPTIONS` でのみ許容する。消費者は具象 `LLMService` ではなく
  `ports.llm.StructuredLLM` に依存する。
- **composition root**: `bootstrap.py`。`nlp`, `reader`, `batch`, `tts`, `sources`, `studio`, `video`,
  `news`, `slack` は legacy feature package で、ports/application の互換実装として配線される。
  `cli.py` は `interfaces/cli/` への互換 facade。
- **発話境界の共有（ADR-0002）**: Reader / Batch / API / SDK はすべて `core.plan.UtterancePlan` に変換し、
  `application.synthesis.SynthesisService` を通して合成する。新しい合成経路を個別に作らない。
- **LLM**: `llm/` が provider 非依存のサービス（既定はクラウドの OpenCode Go。ローカル llama.cpp は
  `YOMIAGE_LOCAL_LLM_ENABLED=true` と `YOMIAGE_LLM_PROVIDER=local` で明示的に有効化、Gemini は
  明示 fallback、Ollama は rollback 用互換のみ）。`nlp/scene_analyzer.py` などはこれを経由する。
- **Batch 成果物**: `output/works/{work_id}/plans/{plan_id}.json` と
  `runs/{run_id}/{manifest.json,artifact-manifest.json,*.wav}`。書き込みは `utils/atomic_io.py` で atomic に
  publish/verify し、欠損があれば concat を拒否（`allow_partial` 明示時のみ partial、partial では動画を作らない）。
  旧 `output/{work_id}/manifest.json` は `batch/manifest_adapter.py` で read-only 互換。
- **ジョブ状態**: SQLite repository（ADR-0003, `adapters/persistence/sqlite.py`）で compare-and-set 遷移。

## 設定とパス

- 標準 YAML は wheel 同梱の `src/yomiage/resources/config/`（`resource_loader.py`）。リポジトリ直下の
  `config/` ではない点に注意。新しい標準 YAML を追加したら `pyproject.toml` の `force-include` も更新する。
- ユーザー編集設定・プロファイル・`.env` は `YOMIAGE_USER_CONFIG_DIR`（既定 `~/.config/humeina-unit`）。
  データ・出力は `YOMIAGE_DATA_DIR` / `YOMIAGE_OUTPUT_DIR`（`runtime_paths.py`, `settings.py`）。
- `tests/conftest.py` が非 e2e テストで XDG / `YOMIAGE_*` を tmp に隔離する。テストで実ユーザー領域に
  依存しないこと。
- API の非 loopback bind は `YOMIAGE_API_TOKEN` 必須（`/health`, `/health/live` 以外は Bearer 認証）。

## ドキュメントと作業管理

- `tests/test_docs.py` が README と `docs/**/*.md` のローカルリンク、および `docs/cli-reference.md` に
  載せた CLI コマンドの `--help` 描画を検査する。CLI やドキュメントを変更したら合わせて更新する。
- 進行中の改善計画と Definition of Done は `docs/improvement/README.md`。完了済みタスクの記録は
  git 履歴に置き、新しい台帳は作らない。公開契約を変える場合はコミットに明記する（大きな境界変更は ADR）。
- Definition of Done には失敗系テストを最低 1 つ追加すること、secret・本文・認証付き URL をログや
  fixture に入れないこと、テスト出力などの生データを docs にコミットしないことが含まれる。
- コメント・docstring は日本語が慣例。ログは `loguru`、行長 100。

# 読み補正・演出・LLM 接続の境界分離計画

- **状態**: Proposed（2026-11-29 初版、同日レビューを反映して改訂）
- **関連 ADR**: [ADR-0004](../adr/ADR-0004-pronunciation-expression-llm-boundaries.md)
- **前提文書**: [speech-quality-refactoring-plan.md](speech-quality-refactoring-plan.md)（SQ-001〜007 の契約を引き継ぐ）
- **進捗**: BND-001・BND-003・BND-002・BND-005・BND-004・BND-009・BND-010 は実装済み（ブランチ `bnd/pronunciation-boundaries`）。それ以外は未着手。

## 0. 目的と設計原則

本プロジェクトは、合成音声エンジン（出自は VOICEROID EX+）の弱い辞書を LLM で補うために作られた。
LLM は計算資源・費用・遅延の負担が大きい「外付けの重装備」（AC5 の OW）として扱う。
現在の実装では、その装備の接続部分（transport / route / 予算 / health）と、装備で何を補うか
（読み補正・場面/感情の演出）が同じスイッチ `analysis.llm_policy` と同じ `SceneAnalyzer` に
乗っている。本計画はこれを三つの文脈に分ける。

設計原則:

1. **無くても読める**: LLM が未装備・利用不能・予算切れでも、辞書・規則・ルビで最後まで合成する。
   未解決は記録して既定値で進む（SQ 計画 §4.2 を維持）。
2. **照準は安い部品で付ける**: LLM に「全文の読み」を聞かない。決定的な検出器とエンジン自身の
   読み（probe）で「怪しい箇所」を絞り、その箇所だけを問い合わせる。
3. **LLM は正しい読みだけを答える**: 「エンジンの読みで合っているか」は LLM に判定させない。
   LLM の回答とエンジンの読みの一致は、こちらがかなを正規化して比較する（§4.3）。
4. **一度得た回答は二度聞かない**: 回答は種類（解決・保留）と確認状態を問わず回答ストアに残し、
   同じ箇所を再度問い合わせない。確認を経たものは作品辞書・共通辞書へ昇格する。
5. **発話計画はエンジンに依存させない**: `UtterancePlan` には「正しい読み」だけを載せる
   （ADR-0002）。エンジンごとの判断（置換するか、どの方式で渡すか）は合成側で行う。
6. **装備と用途を分離する**: LLM 接続層はタスク非依存の構造化生成だけを提供し、読み・演出の
   ドメイン知識（プロンプト、検証、採否）を持たない。
7. **装備は複数から選べる**: OpenCode Go（HTTP）、Claude（Claude Code CLI）、Codex（Codex CLI）の
   三つの契約を同じ port の裏に並べ、同じ fixture で比較してから既定の経路を決める。
8. **既定値は測ってから変える**: 読み LLM の既定有効化は、「直した数 − 壊した数」が正であることを
   確認した後の独立した変更とする。

## 1. 現状の問題（2026-11-29 時点）

| ID | 所見 | 根拠 |
|---|---|---|
| BF-01 | 読みの LLM 提案が SceneAnalyzer の存在を条件に実行される | `nlp/pipeline.py` `analyze_for_plan` |
| BF-02 | 一つの `llm_policy` が読み補正と演出の両方を支配し、既定 `full` で演出は常時、読み拡張（`suggest_readings`）は既定 off | `resources/config/default.yaml`, `bootstrap.py` |
| BF-03 | LLM へ問い合わせる対象が英字正規表現と明示範囲のみ。難読漢字・同形異音語・数字単位・エンジン誤読を検出しない | `nlp/pronunciation.py` |
| BF-04 | 読み補正経路が 4 本に分散し、うち `LLMBackend.romanize*` は接続層にプロンプトと静的辞書を持つ | `llm/_compat.py`（BND-001 で隔離済み）, `nlp/text_processor.py`, `nlp/math_processor.py`, `news/scheduler.py` |
| BF-05 | 提案は未確認 YAML に上書き保存されるだけで、再利用・確認・昇格の経路がなく、毎回 LLM 費用を払い直す。前後 32 文字の本文も保存している | `nlp/pronunciation.py`, `adapters/persistence/pronunciation.py` |
| BF-06 | 接続詳細がアプリケーション層へ漏れる（`AnalysisSettings` のトークン予算と `llm.providers.*.context_tokens` の二重管理、`batch/engine.py` が `local` provider の設定を直読み） | `batch/engine.py`, `settings.py` |
| BF-07 | TTS port が読みを文字列置換後のテキストしか受け取らず、エンジン側辞書・TSML を使えない | `ports/tts.py`, `application/synthesis.py` |
| BF-08 | LLM provider が HTTP API（OpenCode Go / llama.cpp / Gemini）だけで、定額契約の Claude・Codex を使えない。provider 間で読みの品質を比べる手段もない | `llm/transports/`, `llm/factory.py` |

## 2. 目標の境界

```
interfaces (cli / server)
   │
application ──┬─ PronunciationService  … 読み（主）
              ├─ ExpressionService     … 話者・場面・感情 → VoiceIntent（従）
              ├─ PlanningService       … 上二つの結果を UtterancePlan に組む（既存）
              └─ SynthesisService      … 既存。provider ごとに読みの渡し方を選ぶ
   │
core:  TextDocument / ReadingSpan（既存）, ReadingTarget, ReadingAnswer（新）
ports: pronunciation.py（新）, expression.py（新）, llm.py（BND-001 で追加済み）, tts.py（拡張）
   ▲
adapters: pronunciation/{detectors, llm_proposer, voicevox_probe, voisona_probe, answer_store}
          expression/llm_analyst.py（nlp/scene_analyzer.py を包む）
          llm/ （既存パッケージ。transports に agent_cli を追加）
```

### 2.1 Pronunciation（読み補正）

責務: 原文から合成用の読みを決める。ルビ・明示・辞書・規則の決定的な適用、怪しい箇所の検出、
LLM による提案、回答の保存と昇格、エンジンの読みとの照合、エンジン辞書との同期。

持たないもの: LLM transport・route・リトライ。話者や感情の判断。

### 2.2 Expression（演出）

責務: 構造分類・根拠のある話者確定（規則）と、ポリシーで範囲を絞った LLM 場面・感情分析、
`VoiceIntent` への変換。既存の `TextClassifier` / `SpeakerExtractor` / `SceneAnalyzer` /
`application/voice_parameters.py` を再利用する。

持たないもの: 読み。LLM 接続の詳細。

### 2.3 LLM Mount（接続）

責務: provider / transport / route / fallback / cache / 予算 / health / job scope / 解析 identity。
既存 `llm/service.py` の `LLMService` を実装として使う。HTTP transport に加えて、利用者の端末に
入っている公式 CLI を非対話で起動する `agent_cli` transport を持つ（§7）。

持たないもの: タスク固有のプロンプト・検証・静的読み辞書。`romanize` / `romanize_many` は
Pronunciation へ移し、接続層からは削除する（移行期間は deprecated shim）。

### 2.4 依存規則（`tests/test_architecture.py`）

- `llm/**` は `nlp/**`, `core.text`, `adapters.pronunciation` を import しない（BND-001 で検査済み。
  BND-003 で `llm/_compat.py` を削除し、`BOUNDARY_EXCEPTIONS` は空）。
- `application/**` は具象 `LLMService` を import せず `ports.llm.StructuredLLM` に依存する（同上）。
- `application/pronunciation*`, `ports/pronunciation.py`, `adapters/pronunciation/**` は
  `nlp.scene_analyzer`, `nlp.speaker`, `application.voice_parameters` を import しない（BND-003）。
- `application/expression*`, `ports/expression.py` は `adapters.pronunciation`, `nlp.pronunciation`
  を import しない（BND-003）。

## 3. データ契約

### 3.1 core（外部依存なし。`core/pronunciation.py` を新設）

```python
class TargetReason(StrEnum):
    EXPLICIT = "explicit"          # 利用者・入力が範囲指定した（既存 reading_targets）
    LATIN = "latin"                # 英字語句（既存 suggest_readings の対象）
    HOMOGRAPH = "homograph"        # 同形異音語リストに一致し、確定規則で決まらない
    NUMERIC_UNIT = "numeric_unit"  # 数字＋助数詞・単位で、規則で決まらない
    RARE_KANJI = "rare_kanji"      # 常用漢字外を含む漢字列
    ENGINE_MISMATCH = "engine_mismatch"  # エンジンの読みが確定済みの読みと食い違う表層

@dataclass(frozen=True, slots=True)
class ReadingTarget:
    key: str                                    # 下記の規則で決まる再利用キー
    start: int; end: int; surface: str          # 原文座標（ReadingSpan と同じ規約）
    reasons: frozenset[TargetReason]
    scope: Literal["occurrence", "surface"]
    before: str = ""; after: str = ""           # occurrence のときの前後最大 8 文字
    candidates: tuple[str, ...] = ()            # HOMOGRAPH の候補読み。空なら自由回答
    engine_reading: str | None = None           # probe で得たかな（任意。LLM への参考情報）

@dataclass(frozen=True, slots=True)
class ReadingAnswer:
    target_key: str
    status: Literal["resolved", "deferred"]
    reading: str | None          # resolved のときのみ。かな以外は拒否（既存検証を流用）
    proposer: Mapping[str, str]  # kind(llm/ruby), provider, model, prompt_version
```

- **再利用キー**: `surface` scope は `fingerprint(surface)`。`occurrence` scope は
  `fingerprint(surface, before, after)`。LLM へは従来どおり前後 32 文字を渡すが、キーと保存には
  8 文字だけを使う。同じ表層・同じ前後 8 文字の出現は同じ回答を共有する。
- **scope の割り当て**: `HOMOGRAPH` / `NUMERIC_UNIT` / `EXPLICIT` は `occurrence`、それ以外は `surface`。
- **回答の種類は二つだけ**: `resolved`（読みを答えた）と `deferred`（分からない）。初版にあった
  `keep_engine` は廃止する。エンジンの読みを知らない経路（Reader の即時再生、VOICEPEAK）で意味を
  持たず、エンジンごとに答えが変わって発話計画を provider 依存にするため。
- `HOMOGRAPH` で `candidates` があるとき、候補以外の読みは採用しない。
- `ReadingSpan.origin` は既存の 5 値を維持する。確認済みは `work_dictionary` / `common_dictionary`、
  未確認の LLM 回答は当該 run だけ `llm` として載せる。`TextDocument` は変更しない。

### 3.2 確認済み辞書（YAML、schema_version 2）

```yaml
schema_version: 2
status: confirmed
entries:
  - id: work:3f2a…
    surface: 一日
    reading: ついたち
    before: "四月"        # 任意の前後リテラル条件（v1 から継続）
    after: null
    accent: null          # 任意（新）。エンジン辞書同期で使う。人が入力したときだけ持つ
    origin: proposal      # manual / proposal（新・監査用）
```

- v1 ファイルは読み込み可能（新フィールドを既定値で補う）。書き込みは v2。
- 人が直接編集する資産なので YAML のまま、既存の mkstemp + fsync + `os.replace` で保存する。
- 初版にあった `engines`（特定エンジン専用の項目）は入れない。辞書は「正しい読み」だけを持ち、
  エンジンごとの要否は §4.3 の照合で決める。

### 3.3 回答ストア（SQLite、`YOMIAGE_DATA_DIR/pronunciation/answers.sqlite3`）

読み上げ・batch・`serve` の並行ジョブが同じ作品へ同時に書くため、YAML の読み書き戻しではなく
SQLite にする（接続と migration の作法は ADR-0003 の `adapters/persistence/sqlite.py` に合わせる）。

| 列 | 内容 |
|---|---|
| `work_key`, `target_key`, `proposer_key` | 主キー。同じ箇所に複数の proposer の回答を持てる |
| `surface`, `scope`, `before`, `after` | 表層と前後最大 8 文字。**32 文字文脈は保存しない** |
| `reasons` | 検出理由 |
| `status`, `reading` | `resolved` / `deferred` と読み |
| `proposer` | kind / provider / model / prompt_version |
| `decision` | `pending` / `accepted` / `rejected` |
| `occurrences`, `first_seen`, `last_seen` | 件数と時刻 |

再問い合わせの規則（原則 4）:

| ストアの状態 | 次回の扱い |
|---|---|
| `accepted`（昇格前を含む） | 問い合わせない。読みを適用する |
| `rejected` | 問い合わせない。適用しない |
| `pending` かつ `resolved` | 問い合わせない。`apply_unconfirmed` が真なら当該 run に `origin=llm` で適用する |
| `pending` かつ `deferred` | 同じ proposer には問い合わせない。別の provider・model・prompt_version なら問い合わせる |
| 複数 proposer の `resolved` が食い違う | 未確認のままでは適用しない（未解決として warning）。レビューで決める |

- `work_key` は `PronunciationContext`（§4.1）で渡す。無い入力（SDK へ直接渡した文字列など）は
  ストアを使わず、その実行内の重複排除だけを行う。
- 旧 `analysis.reading_proposals` の YAML は読み込まない（現行でも毎回上書きされ、参照されていない）。

### 3.4 ports

```python
# ports/pronunciation.py
@dataclass(frozen=True, slots=True)
class PronunciationContext:
    work_key: str | None = None
    provider: str | None = None                       # probe に使う TTS provider（任意）
    mode: Literal["interactive", "batch", "scan"] = "interactive"

class ReadingDetector(Protocol):
    reason: TargetReason
    def detect(self, document: TextDocument) -> Sequence[ReadingTarget]: ...

class EngineReadingProbe(Protocol):
    provider: str
    cache_version: str
    async def readings(self, document: TextDocument,
                       targets: Sequence[ReadingTarget]) -> Mapping[str, str]: ...
    # target key -> 正規化済みかな。対応が取れない target は含めない

class ReadingProposer(Protocol):
    async def propose(self, document: TextDocument, targets: Sequence[ReadingTarget],
                      *, budget: ProposalBudget) -> Sequence[ReadingAnswer]: ...

class AnswerStore(Protocol):
    def lookup(self, work_key: str, keys: Sequence[str]) -> Mapping[str, Sequence[StoredAnswer]]: ...
    def record(self, work_key: str, answers: Sequence[...]) -> None: ...
    def decide(self, work_key: str, keys: Sequence[str], decision: Decision) -> None: ...

class EngineDictionarySync(Protocol):
    provider: str
    async def sync(self, entries: Sequence[DictionaryEntry], *, dry_run: bool) -> SyncReport: ...
```

`ports/llm.py`（BND-001 で実装済み）: `StructuredLLM` は `generate_json` / `effective_output_limit` /
`analysis_identity` / `ensure_job_scope` / `context_budget` / `is_available` を持つ。`generate_json`
だけの旧 backend は `as_structured_llm` が互換 wrapper で包み、それも無ければ構築時に `TypeError`。
テキスト生成（`generate`）と `close` は port に含めない。news / slack / math の `generate` 利用は
`LLMBackend` への依存のまま残し、`close` は composition root が `unwrap_llm` で行う。

```python
# ports/expression.py
class UtteranceAnalyst(Protocol):
    async def analyze(self, segments, *, known_characters, policy) -> Sequence[AnalyzedSegment]: ...
```

`ports/tts.py` の拡張（BF-07）:

```python
class ReadingInputMode(str, Enum):
    KANA_SUBSTITUTION = "kana_substitution"   # 既存。全エンジン
    TSML = "tsml"                             # VoiSona: 解析結果の該当語の発音を書き換える
    ACCENT_PHRASES = "accent_phrases"         # VOICEVOX。BND-006 の実測で採否を決める

@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    ...
    reading_input: frozenset[ReadingInputMode] = frozenset({ReadingInputMode.KANA_SUBSTITUTION})
    reading_probe: bool = False
    user_dictionary: bool = False

@dataclass(frozen=True, slots=True)
class SpeechPart:
    text: str                       # 読みなし: 正規化し数式規則を適用した文字列。読みあり: 表層
    reading: ReadingSpan | None = None

@dataclass(frozen=True, slots=True)
class SpeechText:
    parts: tuple[SpeechPart, ...]
    rendered: str                   # 現行 render_speech_text と同じ文字列
```

- 読みは原文座標、合成用本文は正規化と数式規則を経た別の文字列なので、座標を写さずに
  「読みの無い区間」と「読みの付いた区間」の列で渡す。
- 現行は読み置換後の文字列全体に `MathProcessor` を掛ける。区間ごとに掛けた結果の連結が現行の
  `rendered` と一致しない発話は、`parts` を持たせず `KANA_SUBSTITUTION` で合成する（挙動を変えない）。
- `ProviderSynthesisRequest.text` は互換のため `rendered` を保持し、`speech: SpeechText | None` を足す。

## 4. 処理フロー

### 4.1 PronunciationService.resolve（全入口共通）

`NLPAnalyzer.analyze_for_plan(..., pronunciation_context=None)` から呼ぶ。`work_key` は Batch の
`work_id`、Reader と API は取得元 URL から `core/identity.py` で作る（Reader が `CharacterDB` 用に
使っている `md5(url)[:12]` は変更しない）。

```
TextProcessor.process_document            既存: 正規化・ルビ・STATIC_READINGS
  → PronunciationDictionary.apply         既存: 作品 > 共通
  → detectors（設定 pronunciation.detect の順）
  → 既に readings で覆われた範囲を除外
  → [probe] mode が batch / scan で、provider に probe があり pronunciation.probe が有効なとき
       ・target に engine_reading を付ける
       ・ルビ・辞書の読みとエンジンの読みが食い違う表層を ENGINE_MISMATCH として追加
  → probe が無い実行では RARE_KANJI を落とす（§5）
  → AnswerStore.lookup                    §3.3 の表に従い、回答済みを問い合わせ対象から外す
  → [LLM] ReadingProposer                 残りだけ。pronunciation.llm = propose かつ LLM 装備時
  → AnswerStore.record
  → document.with_readings(適用対象の回答を origin=llm で)
```

- LLM 失敗・予算超過は未解決として記録し、既存の plan warning に積む（現行の `break` は直す）。
- `mode="interactive"`（Reader の即時再生）では、遅延の大きい provider（§7 の `latency: batch`）へ
  問い合わせない。route がそれしか持たない場合はストアの回答だけを使い、一度だけ warning を出す。
- 発話計画に載るのは読みだけで、エンジン名や probe 結果は載らない。plan identity には
  `pronunciation` 設定と proposer の解析 identity が入る。

### 4.2 事前スキャンと確認（OW の明示的な出撃）

```
yomiage dict scan <URL|FILE> [--work-id] [--provider voicevox] [--llm-provider NAME ...] [--no-llm]
   → 取得 → resolve（mode=scan）→ 件数・理由別集計を表示
   → --llm-provider を複数指定すると、同じ target を各 provider に問い合わせて別々に記録する
yomiage dict review [--work-id] [--reason homograph] [--accept <key>] [--reject <key>]
                    [--accept-agreed N]
   → 一覧（surface / 前後 / engine_reading / 各 proposer の reading / occurrences）
   → --accept-agreed N は、N 個以上の proposer が同じ読みで食い違いが無い候補だけを承認する
yomiage dict promote [--work-id] [--to work|common]
   → accepted を確認済み辞書へ atomic に追記（id 重複は拒否）
yomiage dict sync --provider voicevox [--dry-run]
   → 確認済み辞書の surface 項目をエンジンのユーザー辞書へ反映（§6）
yomiage dict eval --fixture PATH --llm-provider NAME ...
   → 正解読み付き fixture で provider ごとの成績を出す（§11）
yomiage dict show / diff
```

昇格の規則:

- `occurrence` scope の回答は、保存した `before` / `after` を条件に付けて**作品辞書へだけ**昇格できる。
  `--to common` は拒否する（「一日→ついたち」を全出現へ広げない）。
- 条件を外して広げたい場合は、利用者が辞書 YAML を編集する。CLI では自動で広げない。
- `surface` scope の回答は作品辞書・共通辞書のどちらへも昇格できる。

### 4.3 合成時の照合（エンジン依存の判断はここだけ）

`SynthesisService` は provider を決めた後、`SpeechText` から provider に渡す形を作る。

1. provider に probe があり、その provider・版・表層・前後の probe 結果が cache にあるとき、
   `origin=llm` と辞書由来の読みについて、エンジンの読みと正規化かなが一致すれば**置換しない**
   （エンジン自身のアクセントを残す）。cache に無い、または一致を判定できない場合は置換する。
2. 明示・ルビ由来の読みは常に適用する（現行挙動を変えない）。
3. 置換する読みは、provider の `reading_input` に応じて `TSML` などの構造で渡し、失敗したら
   その発話だけ `KANA_SUBSTITUTION` へ落として metrics に記録する。
4. synthesis cache key は、provider ごとに確定した最終入力（文字列、または構造の fingerprint と
   入力方式）から作る。fallback provider では 1〜3 をその provider についてやり直す。

かなの正規化（カタカナ化、長音・助詞「は/へ/を」・無声化記号の扱い）は BND-006 の実測で決め、
判定できない組み合わせは「不一致」として扱う。

### 4.4 ExpressionService

既存 `analyze_for_plan` の後半（classifier → speaker → `SceneAnalyzer.analyze_batch`）をそのまま移す。
`expression.policy` が `off` なら LLM を参照しない。`selective` / `full` の意味は現行の
`llm_policy` と同じ。

## 5. 検出器

| 検出器 | 規則 | probe 無しで LLM に聞くか | 資源（`src/yomiage/resources/config/`） |
|---|---|---|---|
| `explicit` | 既存 `reading_targets` | 聞く | なし |
| `latin` | 既存正規表現。`STATIC_READINGS`・辞書・ルビで覆われたものは除外 | 聞く | なし |
| `homograph` | 表層一致で、確定規則（前後条件）で読みが決まらないもの | 聞く（候補から選ばせる） | `homographs.yaml`（表層・候補読み・確定規則）。初期 100 語程度 |
| `numeric_unit` | 数字＋助数詞で、`homographs.yaml` の規則で決まらないもの | 聞く（候補から選ばせる） | `homographs.yaml` と共用 |
| `rare_kanji` | 常用漢字表外の字を含む漢字連続（最長一致） | **聞かない** | `joyo_kanji.txt`（2136 字） |
| `engine_mismatch` | ルビ・辞書の読みとエンジンの読みが食い違う表層の、読みが付いていない他の出現 | probe 必須 | なし |

- `rare_kanji` は小説で大量に当たり（呟・頷・囁・掴 など）、その大半をエンジンは正しく読む。
  probe 無しで聞くと、正しく読めていた語までかな置換してアクセントを失う。probe のある実行
  （`dict scan` と batch）でだけ対象にし、合成時は §4.3 の照合で不要な置換を避ける。
- 数式・数値の規則変換（`MathProcessor`）は読み置換の後段にある。`numeric_unit` は
  `homographs.yaml` に書いた規則だけを見て、`MathProcessor` の結果は先読みしない。
- **ルビの伝播**: ルビの付いた表層が同じ作品内でルビ無しで再出現する箇所は、LLM を使わずに
  `proposer.kind=ruby` の回答として記録する。自動では適用せず、`dict review` の対象にする。
- 1 文書あたりの上限 `pronunciation.max_targets`（既定 200）。超過分は
  explicit > engine_mismatch > homograph > numeric_unit > rare_kanji > latin の順で切り、
  切り捨て件数を warning に出す。
- 初版にあった「漢字列でエンジンが音読みの単字連結を返したもの」の検出は、単漢字の音読み表が
  必要になるため入れない。

## 6. エンジン連携（probe / 読み入力 / 辞書同期）

| Provider | probe | 読み入力 | 辞書同期 |
|---|---|---|---|
| VOICEVOX | `POST /accent_phrases` の mora 列から読みを得る | 第一段は `KANA_SUBSTITUTION`（§4.3 の照合つき）。`ACCENT_PHRASES` は実測後に判断 | `POST /user_dict_word`。surface 項目だけ |
| VoiSona Talk | `text-analyses` の解析結果（TSML）の語ごとの発音 | `TSML`（該当語の発音を書き換えて `analyzed_text` として渡す） | ユーザー辞書 API の有無は未確認 |
| VOICEPEAK | なし | `KANA_SUBSTITUTION` のみ | なし（GUI 辞書） |

未確認の事項と先行確認（どちらも実機で行い、結果を本節へ追記してから実装する）:

- **VOICEVOX**: `/accent_phrases` の応答は mora 列だけで、原文の文字位置を持たない。アクセント句は
  助詞を含む（「一日は」で一句）ため、句の差し替えには句全体のかなとアクセント位置が要る。
  先行確認の項目は、(a) 表層単独の probe と文脈つき probe の突き合わせで target の読みを取り出せる
  割合、(b) かな正規化の規則、(c) `ACCENT_PHRASES` で読みだけを差し替えたときの聴感。
  (a) が低い target は `engine_reading=None` とし、検出対象からは外さない。(c) で利点が確認できなければ
  `ACCENT_PHRASES` は実装しない。
- **VoiSona Talk**: `text-analyses` / `analyzed_text` / 発音属性は非公式ラッパーの文書
  （<https://windsekirun.github.io/voisona-talk-api/guide/custom-pronunciation>）で確認しただけで、
  公式文書と実機での確認が要る。

辞書同期の規則:

- エンジンのユーザー辞書はエンジン全体で共有される状態で、他のアプリの読みにも影響する。
  `dict sync` は明示実行だけとし、読み上げや batch から自動では呼ばない。
- 登録した語の ID を `YOMIAGE_DATA_DIR/pronunciation/sync/{provider}.json` に記録し、更新・削除は
  自分が登録した語だけに行う。利用者が GUI で登録した語には触れない。
- 同期するのは条件なしの surface 項目だけ。`before` / `after` 付きの項目はエンジン辞書で表せないので
  合成時に適用する。

probe の実行:

- probe は target の周辺文（句点区切り）単位で要求し、結果を
  `(provider, cache_version, surface, before, after)` で cache する。
- `pronunciation.probe` は `off` / `batch`（既定。`dict scan` と batch で実行）/ `always`（Reader でも実行）。

### 6.1 VOICEVOX の先行確認（2026-11-29、VOICEVOX ENGINE 0.25.2 CPU、speaker 1）

評価 fixture（BND-010）と検出 fixture の文章で、検出した target 38 箇所を測った。

- **(a) 読みの取り出し**: 文全体・target より前・target より後の 3 つを `/accent_phrases` に渡し、
  文全体の mora 列から前後を除く方法で、**38 箇所すべて**の読みを取り出せた（要求 144 回。
  文全体は文ごとに 1 回で済む）。表層だけを渡す方法は、送り仮名の要る難読漢字（呟・頷・撫）で
  空文字や別の活用（撫→ナデ）になり、文脈つきより正しい読みが 3 箇所少なかった。採用するのは
  文脈つきの方法で、前後の mora 列が文全体の先頭・末尾と一致しない箇所は `engine_reading=None`。
- **(b) かなの正規化**: 正解の読みとエンジンの読みが同じ 22 箇所は、すべて次の規則で一致と判定
  できた（誤った不一致は 0）。カタカナ→ひらがな、オ段・ウ段の後の「う」「お」とエ段の後の
  「い」「え」と「ー」を長音として同一視する。加えて、エンジンは「ぢ」「づ」「ヴ」を出さない
  （鼻血→ハナジ、三日月→ミカズキ、ヴァイオリン→バイオリン）ので、ぢ→じ・づ→ず・ヴ行→バ行に
  寄せる。助詞「は/へ/を」はエンジンがワ・エ・オと出すが、target は語の範囲なので含まない。
  判定できない組み合わせは不一致（置換する）。
- **(c) `ACCENT_PHRASES`**: 聴感の確認ができていないため利点は確認できず、**実装しない**。
- **辞書同期**: `POST /user_dict_word` は読みにカタカナ（ひらがなは 422）、アクセント核に mora 数
  以下の整数（範囲外は 422）を要求する。既定の優先度 5 では、エンジンが既に知っている語
  （市場→シジョオ）の読みは変わらず、未知の語（小鳥遊→タカナシ）だけが変わる。優先度 10 にすると
  既知の語も変わるが、**複合語まで変わる**（株式市場→カブシキイチバ、市場調査→イチバチョオサ）。
  エンジン辞書はエンジン全体の状態なので、`dict sync` は既定の優先度 5 で登録し、既知語の読みの
  変更は合成時の置換（§4.3）に任せる。存在しない ID の削除は 422。登録した表層はエンジンが全角へ
  変換して保存する（OpenAI→ＯｐｅｎＡＩ）。
- **cache**: `cache_version` は `GET /version` の値。cache には前後の文字列そのものではなく、
  その fingerprint を保存する（本文を data 領域に残さない）。
- **文の区切り**: 合成時は発話（`Utterance.text_content`）の中で同じ区切りを求めるので、句点に加えて
  かぎ括弧（「」『』）でも区切る。分析時と合成時で区切りが違って cache に無い箇所は置換する。
- **実装で決めたこと**: `ProviderCapabilities` は拡張せず、probe は composition root（`bootstrap`・
  `BatchEngine`）が provider 名に対応付けて `SynthesisService` と `PronunciationService` へ注入する。
  読み入力の方式（`reading_input`）は、二つ目の方式（VoiSona の `TSML`）が入る BND-007 で追加する。
  合成時の照合は cache だけを引き、エンジンへの mora 要求はしない（版の取得 1 回だけ）。

## 7. LLM Mount の変更と provider 対応

### 7.1 接続層の整理

- `context_budget(task)` は route 上の候補 provider 全体の最小 `context_tokens` と
  `llm.limits.context_safety_ratio` から作る（BND-001 で実装済み）。`AnalysisSettings.context_tokens` /
  `context_safety_ratio` / `max_output_tokens` と、`batch/engine.py` の `local` provider 直読みは
  これに置き換える（BND-002）。
- task 名は消費側で定義する: `reading_proposal`（旧 `romanization` を alias として route 解決）、
  `scene_analysis`、`character_analysis`、`news_summary` …。route 未定義の task は `default` へ落ちる。
- **遅延装備**: composition root（`bootstrap.py`, `interfaces/cli/composition.py`, `batch/engine.py`,
  `api/*`）は `pronunciation.llm != off or expression.policy != off or <機能側の明示利用>` のときだけ
  `create_llm_service` を呼ぶ。health の `llm` check は「未装備（要求する消費者なし）」と
  「装備済み・利用不能」を区別する。
- 単発の比較用に、route を上書きした service を作れるようにする
  （`create_llm_service(config, route_overrides={"reading_proposal": "claude_cli"})`）。

### 7.2 対応する三つの契約

| 契約 | provider type | 接続 | 認証 | 位置づけ |
|---|---|---|---|---|
| OpenCode Go | `opencode_go`（既存） | HTTP（chat_completions / responses / messages） | `OPENCODE_GO_API_KEY` | 既定。応答が速く、Reader の即時再生でも使える |
| Claude | `claude_cli`（新） | `claude -p` を子プロセスで起動 | Claude Code のログイン状態。本ツールは資格情報を読まない | `dict scan` / batch / 比較用。`latency: batch` |
| Codex | `codex_cli`（新） | `codex exec` を子プロセスで起動 | Codex CLI のログイン状態。同上 | 同上 |

- 定額契約の資格情報を取り出して API を直接叩くことはしない。公式 CLI の非対話モードだけを使う。
  自動実行に関する各契約の利用条件は BND-009 の先行確認に含め、利用者が判断する。
- CLI provider は既定で `enabled: false`。利用者が設定で有効化する。
- `serve` を非 loopback で bind している間は CLI provider を使わない（契約者本人以外の要求で
  定額契約を消費しないため）。構築時に検査して明確なエラーにする。

```yaml
llm:
  providers:
    claude_cli:
      type: claude_cli
      command: claude
      model: ${YOMIAGE_CLAUDE_MODEL:-haiku}
      context_tokens: 200000
      timeout_seconds: 180
      max_concurrency: 1
      latency: batch
      enabled: false
    codex_cli:
      type: codex_cli
      command: codex
      model: ${YOMIAGE_CODEX_MODEL:-}     # 空なら CLI 側の既定
      context_tokens: 200000
      timeout_seconds: 180
      max_concurrency: 1
      latency: batch
      enabled: false
```

### 7.3 `agent_cli` transport（`llm/transports/agent_cli.py`）

`LLMTransport` の実装として、1 要求につき 1 プロセスを起動する。`LLMService` の route / fallback /
cache / job 予算 / identity はそのまま使える。

| 項目 | Claude Code 2.1.332 | Codex CLI 0.170.0 |
|---|---|---|
| 非対話実行 | `claude -p`、プロンプトは stdin | `codex exec … -`、プロンプトは stdin |
| 応答 | `--output-format json` の `result`（文字列）と `structured_output` | `-o FILE` の最終応答。`--json` の `turn.completed` に usage |
| 構造化出力 | `--json-schema` | `--output-schema FILE` |
| system プロンプト | `--system-prompt` | 専用フラグ無し。プロンプト先頭に置く |
| ツールの無効化 | `--tools ""`、`--strict-mcp-config`、`--setting-sources ""` | `-s read-only` と `--disable shell_tool --disable unified_exec` |
| 状態を残さない | `--no-session-persistence` | `--ephemeral`、`--skip-git-repo-check` |
| ログイン確認 | `claude auth status`（JSON の `loggedIn`） | `codex login status`（終了コード） |
| エラー | 終了コード 1、JSON の `is_error` と `api_error_status` | 終了コード 1、stderr の `ERROR:` 行 |

2026-11-29 に実機（定額ログイン済みの Claude Code と Codex CLI）で確認した結果:

- 上表の起動方法で、両 CLI とも読み提案の JSON を返す。所要時間は 1 要求あたり Claude（haiku）が
  約 3〜4 秒、Codex が約 5〜7 秒。
- **Codex は `-s read-only` だけではシェルを実行でき、ローカルのファイルを読める**（本文に仕込んだ
  指示で `/etc/hostname` を読んで回答に含めた）。`--disable shell_tool --disable unified_exec` を
  付けると実行も読み取りもできなくなる。この二つを必須の引数とする。
- Claude は `--tools ""` で、同じ指示に対して「ツールが使えない」と答え、何も実行しなかった。
- Codex は 1 要求あたり約 4 万 input tokens（大半は cache 済み）をハーネス自身が使う。既定 YAML では
  `extra_args` で `model_reasoning_effort="low"` を指定する。
- Codex の stderr はプロンプトを復唱する。エラー分類には `ERROR` で始まる行だけを使い、
  CLI の出力はエラーメッセージにも log にも入れない。
- `--bare` は使わない（keychain を読まないため定額ログインを使えない、と `--help` に記載がある。
  実機では試していない）。
- 利用上限に達したときの出力は再現できていない。HTTP 429 と文言（`rate limit` / `usage limit` など）で
  `rate_limit` に分類する実装で、実際の文言は未確認。
- 各契約の自動実行に関する利用条件は、本計画では確認していない。利用者が確認する。

実装の要点:

- **本文は信頼できない入力**: ツール無効化の引数を必須とし、作業ディレクトリは要求ごとの空の
  一時ディレクトリ、環境変数は許可リスト（`PATH`, `HOME`, locale, `XDG_*`, `CLAUDE_CONFIG_DIR`,
  `CODEX_HOME`, proxy）だけを渡す。API key と `YOMIAGE_*` は渡さない。
- **残るツール**: Codex は上記の無効化後も `web__run`（Web 取得）、`view_image`、サブエージェント系の
  ツールを持つ。ファイルを読む手段は画像表示だけになるが、完全な無効化ではない。
- **JSON の形**: 両 CLI の構造化出力は最上位が object の schema を前提にする。transport は最上位が
  object の schema だけを CLI へ渡す。配列が最上位の既存 schema（読み提案・場面分析）は渡さず、
  プロンプトの指示と `LLMService.generate_json` の検証に任せる。Codex へ渡す schema は strict
  （全 property が required、`additionalProperties: false`）である必要がある。
  初版の「応答を `{"items": [...]}` に統一する」は、既存の配列応答がそのまま通るため見送った。
- **指定できない値**: `temperature` と `max_tokens` は CLI では指定できない。`analysis_identity` の
  provider ごとの項目に `sampling: provider_default` を記録する。
- **エラー分類**: コマンドが無い・未ログインは `unavailable`、利用上限は `rate_limit`、時間切れは
  プロセスグループごと終了させて `timeout`。いずれも既存の fallback 条件に乗る。
- **同時実行**: `max_concurrency`（既定 1）で直列化する。
- **遅延の区分**: transport の `latency` は `batch`。`LLMService.latency_class(task)` で task の
  主 provider の区分を取れる。Reader の即時再生で問い合わせを省く処理（§4.1）は、
  `PronunciationContext.mode` を使う側のタスクで入れる。

### 7.4 `romanize*`

`LLMBackend.romanize` / `romanize_many` は `application.pronunciation.romanize_texts()` へ委譲する
deprecated shim（`DeprecationWarning`）を 1 リリース残し、`news/scheduler.py` は新 API へ移す（BND-003 で実施）。

## 8. 設定

### 8.1 新スキーマ

```yaml
pronunciation:
  dictionaries:
    common: null
    work: null                 # 未指定時 YOMIAGE_DATA_DIR/pronunciation/works/{work_key}.yaml
  detect: [explicit, latin, homograph, numeric_unit, rare_kanji]
  max_targets: 200
  probe: batch                 # off / batch / always
  llm: "off"                   # off / propose。BND-011 で既定を propose にする
  apply_unconfirmed: true      # 未確認の LLM 回答を当該 run に適用する
  max_requests: 20             # 1 文書あたり

expression:
  content_kind: novel          # plain / novel / script
  policy: full                 # off / selective / full。BND-011 で既定を off にする
  max_items: 25
  max_requests: 100
```

`llm.routes` に `reading_proposal` を追加し、`romanization` は互換 alias とする。

### 8.2 旧 `analysis.*` からの変換（`settings.py` の legacy 正規化に追加）

- 利用者の設定に `analysis` の旧キーが**一つでも**あれば、書かれていない旧キーは**旧既定値**
  （`llm_policy: full`, `suggest_readings: false` など）で補ってから下表で変換する。
  変換したことを一度だけ warning に出す。
- `analysis.*` と `pronunciation.*` / `expression.*` の両方が書かれている場合は新キーを優先し、
  無視した旧キーを warning に出す。
- `analysis` が無い利用者には新しいパッケージ既定値が適用される。BND-002 の時点では既定値を
  現行と同じ挙動に保ち、変更は BND-011 で行う。

| 旧設定 | 新設定 |
|---|---|
| `analysis.llm_policy: off` | `expression.policy: off`, `pronunciation.llm: off` |
| `analysis.llm_policy: selective` | `expression.policy: selective`, `pronunciation.llm: propose` |
| `analysis.llm_policy: full` | `expression.policy: full`, `pronunciation.llm: propose` |
| `analysis.suggest_readings: false` | `pronunciation.detect: [explicit]` |
| `analysis.suggest_readings: true` | `pronunciation.detect: [explicit, latin]` |
| `analysis.common_dictionary` / `work_dictionary` | `pronunciation.dictionaries.common` / `work` |
| `analysis.reading_proposals` | 削除（warning）。回答は回答ストアへ保存する |
| `analysis.content_kind` | `expression.content_kind` |
| `analysis.max_items` / `max_requests` | `expression.max_items` / `max_requests` |
| `analysis.context_tokens` / `context_safety_ratio` / `max_output_tokens` | 削除。provider 設定と異なれば warning |

`AnalysisSettings` は 1 リリースの間 read-only 互換 view として残す（SDK の
`AnalyzerConfig.analysis` は公開契約）。解析設定を受け取る CLI フラグ・REST フィールドは現状無いので、
入力側の変換は不要。

## 9. 影響範囲（2026-11-29 の棚卸し）

| 変更点 | 主な箇所 |
|---|---|
| `SceneAnalyzer._backend`（互換 property）の残り参照を除去 | `reader/engine.py`, `api/pipeline.py`（close）, `application/health.py`（BND-003） |
| `SceneAnalyzer` 構築を ExpressionService 側へ集約 | `bootstrap.py`, `interfaces/cli/composition.py`, `nlp/pipeline.py`（暗黙構築）, `batch/analyzer.py`（2 箇所） |
| `analyze_for_plan` に `pronunciation_context` を追加 | `nlp/pipeline.py`, `application/planning.py`, `batch/analyzer.py`, `api/analyzer.py`, `reader/engine.py` |
| `AnalysisSettings` 消費者を新設定へ移行 | `bootstrap.py`, `interfaces/cli/composition.py`, `api/config.py`, `api/pipeline.py`, `api/analyzer.py`, `application/health.py`, `batch/engine.py`, `batch/analyzer.py`, `reader/engine.py`, `studio/synthesizer.py` / `studio/engine.py`, `nlp/classifier.py` |
| 旧設定の正規化 | `settings.py` `_normalize_raw` の「`llm_policy: off` → `llm.enabled: false`」を「LLM を要求する消費者が無い → `enabled: false`」に一般化 |
| `romanize*` の移設 | `llm/_compat.py`, `llm/protocols.py`, `llm/service.py`, 唯一の本番呼び出し `news/scheduler.py` |
| CLI provider | `llm/transports/agent_cli.py`（新）, `llm/protocols.py`（`LLMProtocol`）, `llm/factory.py`, `llm/defaults.py`, `resources/config/default.yaml`, `application/health.py`, `yomiage config` の対話設定 |
| 合成入力 | `ports/tts.py`, `application/speech_text.py`, `application/synthesis.py`（provider 確定後の描画と cache key）, `tts/voicevox.py`, `tts/voisona.py` |
| `MathProcessor(llm=)` | 本番で `llm=` を渡す箇所は無い（LaTeX の LLM 変換は死んだ経路）。BND-008 で削除する |
| CLI | `interfaces/cli/dict.py` に `dict_app` と `register(app)` を置き、`cli.py` の登録・再 export・`__all__` に加える |
| テスト | `tests/test_speech_quality.py`, `tests/test_llm_platform.py`, `tests/test_planning.py`, `tests/test_batch_llm_optimization.py`, `tests/test_api_analyzer.py`, `tests/test_architecture.py`, `tests/test_docs.py` の `DOCUMENTED_COMMANDS`, `tests/test_cli_matrix.py` の `COMMAND_HELP_CASES`, `pyproject.toml` の markers |
| 文書 | `docs/configuration.md`, `docs/nlp-pipeline.md`, `docs/api-reference.md`, `docs/cli-reference.md`, `docs/tts-providers.md`, `docs/migration.md`, `CLAUDE.md`（テスト用環境変数） |

## 10. 実装タスク（順序と受入条件）

各タスクは README の Definition of Done（失敗系テスト 1 件以上、ruff / pytest 通過、docs 更新）に従う。
タスク ID は初版から変えず、実施順だけを変える。

実施順: **001 → 003 → 002 → 005 → 004 → 010 → 006 → 007 → 011 → 008**。
009 は 001 だけに依存し、003〜004 と並行できる。010 は 004・005・009 に依存する。

### BND-001: LLM Mount port と依存の逆流解消（作業ツリーで実装済み）
- `ports/llm.py`（`StructuredLLM`, `TokenBudget`, `as_structured_llm`）、`llm/json.py`
  （`extract_json` 移設）、`LLMService.context_budget`（route 候補の最小 context）、
  `llm/_compat.py` への `romanize*` 隔離、`application/planning.py` の port 経由化、§2.4 の LLM 規則。
- 受入: architecture test に §2.4 の LLM 規則を追加して通る。挙動差なし（既存テスト全通過）。
- 失敗系: `generate_json` を持たない backend を渡すと構築時に `TypeError`。
- 実装上の決定（後続タスクが前提にするもの）:
  - `TokenBudget` の正本は `ports/llm.py`（`llm.budgeting` は再 export）。
  - `generate_json` だけを持つ旧 duck-typed backend は `as_structured_llm` が互換 wrapper で包む
    （上限なし・identity なし・job scope なし）。
  - `LLMBackend` は port の残りメソッドに中立な既定実装を持つ。`SceneAnalyzer.llm` と
    `NLPAnalyzer.llm` が公開参照で、`SceneAnalyzer._backend` は BND-003 まで残す互換 property。
  - `llm/_compat.py` の `core.text` 依存は `tests/test_architecture.py` の `BOUNDARY_EXCEPTIONS`
    （所有 BND-003）で許容している。

### BND-003: PronunciationService への分離（挙動維持、旧設定のまま）
- `application/pronunciation.py`、`ports/pronunciation.py`、`adapters/pronunciation/llm_proposer.py`
  （`nlp/pronunciation.py` の `propose_readings` を移植、検証規則は維持）。
- `analyze_for_plan` は辞書適用〜提案を `PronunciationService.resolve` に委譲し、`SceneAnalyzer` の
  有無に依存しない。後半を `ExpressionService` に移す。`pronunciation_context` 引数を足す。
- `romanize*` を移し、`news/scheduler.py` を移行、`LLMBackend` は shim。`_backend` 互換 property を削除。
- 受入: `llm_policy` を演出 off 相当にした内部設定で読み提案だけが呼ばれる。§2.4 の残りの規則を
  追加。`BOUNDARY_EXCEPTIONS` が空になる。既存テストは全通過。
- 失敗系: LLM が重複 ID・範囲不一致・非かなを返したとき採用しない（既存テストを移設）。
  LLM が途中で失敗しても残りの窓を処理し、未解決が warning に載る。
- 実装上の決定（後続タスクが前提にするもの）:
  - `ReadingProposer.propose` は回答列ではなく `ProposalOutcome(answers, unresolved, requests)` を返す。
    失敗・予算超過・無効行で読みが決まらなかった key を `unresolved` に入れ、
    `PronunciationService` が plan warning `READING_PROPOSAL_INCOMPLETE`（件数のみ、本文なし）にする。
  - 同じ再利用キーの target は 1 行にまとめて問い合わせ、回答をすべての出現に適用する（英字の
    surface 集約は BND-003 から有効。`suggest_readings` が既定 off なので既定挙動は不変）。
  - `PronunciationService` は `DocumentProcessor` / `ReadingDictionary` / `ReadingDetector` /
    `ReadingProposer` / `AnswerRecorder` の port だけに依存し、組み立ては `NLPAnalyzer` が行う。
    旧 `analysis.reading_proposals` への書き出しは `adapters/pronunciation/legacy_yaml.py` に隔離
    （BND-002 で廃止）。検出器は `explicit` と `latin` だけ（他は BND-004）。
  - `UtteranceAnalyst`（`ports/expression.py`）は既存 `SceneAnalyzer.analyze_batch` の形をそのまま
    契約にした。`ExpressionService(policy="off")` は analyst を持たない。
  - `NLPAnalyzer(pronunciation=..., expression=...)` で両サービスを注入できる。`NLPAnalyzer.llm` は
    演出、無ければ読み補正の LLM を返す（planning の job scope / identity 用）。
  - romanize の正本は関数 `application.pronunciation.romanize_texts(llm, texts, memo=)`。
    `LLMBackend` の shim は呼び出し時に遅延 import で委譲する（接続層の module 依存は増やさない）。
    旧 `nlp/pronunciation.py` は削除。`ROMANIZE_SYSTEM_PROMPT` は旧 client 用に `nlp/llm_utils.py` へ戻した。

### BND-002: 設定の分割と旧設定変換（既定の挙動は変えない）
- `PronunciationSettings` / `ExpressionSettings`、§8.2 の変換、`AnalysisSettings` 互換 view、
  遅延装備（§7.1）、トークン予算の一本化。
- 受入: 旧 YAML（off / selective / full × `suggest_readings` の有無 × キーの部分指定）が、変換後も
  同じ LLM 呼び出し集合になることをモック LLM の task 記録で確認する。`analysis` を書いていない
  設定でも LLM 呼び出し集合が変更前と同じ。
- 失敗系: `pronunciation.llm: propose` で LLM 未設定でも plan 生成が成功し warning が出る。
  新旧キーの併記で旧キーが無視され warning が出る。
- 実装上の決定（後続タスクが前提にするもの）:
  - 新しい型は `settings.py` の `PronunciationSettings` / `ExpressionSettings` と、その組の
    `SpeechSettings`（`needs_llm` / `llm_consumers`、`from_config` / `from_analysis`）。消費者は
    `SpeechSettings.from_config(config)` で読む。`AnalysisSettings` は SDK・旧 YAML の入力型と
    読み取り専用 view（`from_speech`）だけに残した。
  - 旧 `analysis` の変換 `migrate_analysis_layer` は `load_config` で設定層ごと（配布・`YOMIAGE_CONFIG_DIR`・
    利用者・overrides）に merge 前に適用する。raw dict を直接渡す経路（SDK・テスト）は
    `SpeechSettings.from_config` が同じ関数で変換する。`load_config()` の戻り値に `analysis` は残らない。
  - §8.1 の項目のうち未実装の機能に属するもの（`max_targets`・`probe`・`apply_unconfirmed`、
    `detect` の `homograph` / `numeric_unit` / `rare_kanji`）は、その機能のタスクで追加する。
    `detect` の既定は実装済みの `[explicit, latin]`（`llm: off` の間は要求に影響しない）。
  - `pronunciation.max_items`（既定 25）を足した。旧設定では読み提案も `analysis.max_items` /
    `max_requests` を使っていたので、変換では両方の節へ写す。
  - 配布既定 `pronunciation.llm: "off"` と旧既定（`llm_policy: full`）の差は、明示範囲
    （`reading_targets`）を問い合わせないことだけ。配布物の入口は明示範囲を作らないので、受入の
    「`analysis` を書いていない設定」は明示範囲なしの入力で確認した。
  - 旧 `analysis.reading_proposals` の書き出し（`adapters/pronunciation/legacy_yaml.py`）は削除。
    `AnswerRecorder` port は BND-005 の回答ストア用に残す。
  - health の LLM 項目は `status: disabled` を返し（`_SAFE_STATUSES` に追加）、
    `details.consumers` に `{pronunciation: bool, expression: bool}` を入れる（details は真偽値・数値のみ）。
  - 旧設定ごとの要求列は変更前（8bbe121）の実装で記録し、`tests/test_speech_settings.py` に固定した。

### BND-009: Claude / Codex の CLI provider（実装済み）
- 先行確認（実機、利用者の明示許可のもとで少数回）: §7.3 の表の応答形式、未ログイン・利用上限時の
  終了コードと出力、ツール無効化が効いていること、各契約の自動実行に関する条件。結果を §7.3 に追記。
- `llm/transports/agent_cli.py`、provider type `claude_cli` / `codex_cli`、factory と既定 YAML、
  health、`latency` 属性、非 loopback bind 時の拒否、`route_overrides`。
- 単体テストは偽の実行ファイル（決まった JSON を返すスクリプト）で行い、実 CLI を呼ばない。
- 実機テストは `tests/e2e/` に marker `e2e` と新 marker `subscription_llm` を付け、
  `RUN_SUBSCRIPTION_LLM_TESTS=1` かつ CLI がログイン済みのときだけ実行する。OpenCode Go は既存の
  `paid_llm`（`RUN_PAID_LLM_TESTS=1`）のまま。三つとも同じ読み提案の契約テストを通す。
  （`tests/e2e/test_llm_subscription.py`。Claude / Codex は 2026-11-29 に実機で通過。
  OpenCode Go の分は有料テストのため未実行。）
- 受入: 同じ `ReadingProposer` が三つの provider で同じ形の回答を返す。route の fallback が
  `claude_cli` の `rate_limit` から `opencode_go` へ落ちる。
- 失敗系: コマンド不在、非 0 終了、時間切れ（子プロセスが残らない）、壊れた JSON、
  API key を含む環境変数が子プロセスへ渡らないこと、非 loopback bind での構築拒否。

### BND-005: 回答ストアと dict CLI
- 辞書 schema v2、`AnswerStore`（SQLite adapter）、§3.3 の再問い合わせ規則、
  `yomiage dict scan/review/promote/show/diff`、`docs/cli-reference.md`。
- 受入: 同じ作品の 2 回目の resolve で、レビューの有無にかかわらず `reading_proposal` 要求が 0。
  scan → review → promote 後は辞書だけで同じ読みになる。v1 辞書を読める。
- 失敗系: `occurrence` 回答の `--to common` を拒否する。id 重複の promote で既存辞書を変更しない。
  二つのプロセスが同じ作品へ同時に record しても回答が失われない。食い違う未確認回答は適用しない。
- 実装上の決定（後続タスクが前提にするもの）:
  - 回答ストアは `adapters/pronunciation/answer_store.py` の `SQLiteAnswerStore`。呼び出しごとに接続を
    開閉し（WAL、`BEGIN IMMEDIATE` の UPSERT）、ファイルが無ければ lookup は空を返して作らない。
    主キー `(work_key, target_key, proposer_key)`。昇格済みは `promoted_to` 列で記録する。
  - `proposer_key` は proposer identity（kind・task・prompt_version・`backend` = LLM の
    `analysis_identity` の fingerprint）の fingerprint。model や route を変えると別 proposer になる。
  - 作品キーは `core.identity.pronunciation_work_key(source)`（source_kind を含めない正規化 URL）。
    Batch の `work_id` とは別の値で、Reader・Batch・`yomiage dict` が同じ URL から同じキーを得る。
    `UtterancePlanner.from_text` は `source` があれば `PronunciationContext(work_key=...)` を渡す。
  - 既定の置き場所は `pronunciation.store_dir`（未指定時 `storage.data_dir/pronunciation`）。
    共通辞書の既定は `store_dir/common.yaml`、作品辞書の既定は `store_dir/works/{work_key}.yaml`
    （`dictionaries.work` を明示したときはそちらだけ）。`store_dir` は plan identity に入れない。
  - `pronunciation.apply_unconfirmed`（既定 true）を追加した。
  - `ReadingDictionary.apply(document, *, work_key=None)` に変えた。`AnswerRecorder` port は
    `AnswerStore`（`lookup` / `record` / `decide` / `answers`）に置き換えた。
  - `yomiage dict sync` は BND-006、`dict eval` は BND-010 で追加する。

### BND-004: 検出器と資源
- `homograph` / `numeric_unit` / `rare_kanji` 検出器、ルビの伝播、`joyo_kanji.txt` /
  `homographs.yaml`（`pyproject.toml` の `force-include` 更新）、上限と優先順。
- 受入: fixture（SQ-001 を拡張）で検出件数・理由が固定される。probe の無い実行で `rare_kanji` が
  問い合わせ対象にならない。`homograph` の候補外の読みを採用しない。
- 失敗系: 壊れた `homographs.yaml` は起動時に明確なエラー（黙って空リストにしない）。
- 実装上の決定（後続タスクが前提にするもの）:
  - 資源の出典と検証（2026-11-29）: 常用漢字表は cjkvi-tables の `joyo2010.txt` を告示 PDF の
    抽出テキストと照合（2,136 字すべて出現・削除 5 字は不出現）して自前で書き出した。同形異音語の
    表層は言語処理学会 2022 論文付録（CC BY 4.0、205 語）、候補の出現数は NDL 振り仮名注釈コーパス
    （青空文庫、No Copyright）。原データは `data/external/`（`.gitignore` 対象、`PROVENANCE.md` と
    `SHA256SUMS` 付き）に保存し、`scripts/build_reading_resources.py` で再生成する。
  - コーパスの読みは点字由来の表記（長音「ー」）なので、候補は人が標準のかなで `CURATED` に書き、
    コーパスでの出現を照合する。出現しない候補は `UNATTESTED_OK` に明示したものだけ残す
    （十分→じっぷん、一月→いちがつ など。分かち書きの都合でコーパスに現れない）。
  - 205 語のうち、第 2 候補がコーパスで 5% 以上かつ 5 件以上あるものを中心に 115 語を採用した。
    一字の語（表・角・骨・係・魚）は送り仮名の語幹と区別できないため外した。§12 の保留事項
    （初期内容と保守方法）はこの方法で埋め、追加・修正は `CURATED` を直して再生成する。
  - 確定規則は `before` / `after` の正規表現。初版は「X月」の後の「一日」→ついたちだけで、
    コーパスで 99/99 一致した。規則は組み込み辞書（`builtin:homograph:*`、common 優先度）として
    LLM や設定に関係なく適用する（挙動の変更）。
  - 前後が漢字の出現は複合語として検出しない（論文の集計方法と同じ）。「一日中」「十一日」も対象外。
  - `TargetReason.RUBY` を追加した。ルビの伝播だけの target は LLM に聞かず、上限にも数えない。
    `proposer.kind=ruby` の pending は適用しない（承認後に適用）。
  - `rare_kanji` は `PronunciationService.probe_available` が真のときだけ問い合わせる（BND-006 で設定）。
  - `detect` の既定は §8.1 どおり全検出器（`ruby` を含む）。`pronunciation.llm: off` の既定では
    LLM 要求は増えない。

### BND-010: provider 比較と既定経路の決定
- `yomiage dict eval`（§11）。正解読み付き fixture を `tests/fixtures/` に置く（自作の文で、
  配布物の本文を入れない）。
- OpenCode Go の 2〜3 モデル、`claude_cli`、`codex_cli` で実測し、`reading_proposal` の既定 route と
  fallback 順、`--accept-agreed` の推奨値を決める。数値は本書 §11 に要約だけを書く。
- 受入: モック provider で eval の集計（直した数・壊した数・保留率）が固定値になる。
- 失敗系: 正解と表層が一致しない fixture 行を拒否する。
- 実装上の決定（後続タスクが前提にするもの）:
  - 集計は `application/reading_eval.py`、CLI は `yomiage dict eval`。基準は「LLM なしの解決結果
    （辞書・規則）、無ければ fixture の `engine`」、適用後は「provider の回答を適用した読み、無ければ
    `engine`」。
  - fixture の `engine` は `scripts/measure_engine_readings.py` が VOICEVOX の `/accent_phrases` で測る
    （文全体の mora 列から前後を除く。取れなければ前方差分）。BND-006 の probe の整合方法の下敷き。
  - 読みの比較は暫定の `phonetic_key`（カタカナ→ひらがな、オ段・ウ段の後の「う/お」、エ段の後の
    「い/え」を長音とみなす）。BND-006 で正規化規則を確定する。
  - 「十分」の候補に「じゅっぷん」を足した（資源を再生成）。

### BND-006: VOICEVOX probe / 照合 / 辞書同期
- 先行確認（§6）。結果を §6 に追記してから実装する。
- `adapters/pronunciation/voicevox_probe.py`、`ProviderCapabilities` 拡張、`SpeechText`、§4.3 の照合、
  `dict sync --provider voicevox`、`engine_mismatch` 検出。`ACCENT_PHRASES` は先行確認で利点が
  あったときだけ実装する。
- 受入: モック VOICEVOX で、エンジンの読みと一致する LLM 回答は置換されず、食い違う回答は置換される。
  fallback provider では照合をやり直す。実機 E2E（marker `e2e`）。
- 失敗系: probe 失敗時は置換ありで合成が成功する。`dict sync` が自分の登録していない語を消さない。
  区間ごとの数式処理が現行の `rendered` と一致しない発話は `KANA_SUBSTITUTION` になる。

### BND-007: VoiSona Talk probe / TSML 読み入力
- 先行確認（§6）: `text-analyses` の応答形式、TSML の属性、ユーザー辞書 API の有無と認証。
- `adapters/pronunciation/voisona_probe.py`、`TSML` 描画（XML を安全に編集し、外部実体を無効化）。
  辞書 API が無ければ `user_dictionary=False` のままにする。
- 受入: モック VoiSona で probe と TSML 置換。実機 E2E（marker `e2e`）。
- 失敗系: TSML が想定外の構造ならその発話だけ `KANA_SUBSTITUTION` に落ちる。

### BND-011: パッケージ既定値の変更
- `pronunciation.llm: propose`、`expression.policy: off` を既定にし、`reading_proposal` の既定 route を
  BND-010 の結果で決める。公開契約の変更として独立したコミットにし、`docs/migration.md` に明記する。
- 着手条件: BND-010 の実測で、既定にする経路の「直した数 − 壊した数」が正で、壊した数が
  合意した上限以下であること。満たさなければ既定は変えず、`propose` は利用者の明示設定とする。
- 受入: 既定設定の 1 作品 2 回目で `reading_proposal` と `scene_analysis` の要求が 0。
- 失敗系: 既定設定で LLM の資格情報が無くても読み上げが成功する。

### BND-008: 旧経路の退役と文書
- `AnalysisSettings` 互換 view、`LLMBackend.romanize*` shim、`romanization` route alias、
  `MathProcessor` の LLM 経路を削除。
- `docs/architecture.md`, `docs/nlp-pipeline.md`, `docs/api-reference.md`, `docs/configuration.md`,
  `docs/tts-providers.md`, `docs/migration.md` を更新。
- 実施（2026-11-29）: §7.4・§8.2 の「1 リリース残す」を優先し、未リリースの互換 API は削除しなかった。
  task 名を `reading_proposal` にして `romanization` を alias（設定は層ごとに変換して warning）にし、
  本番で使われていない `MathProcessor` の LLM 経路を削除し、文書を更新した。

### BND-012: 互換 API の削除（次のリリース後）
- `AnalysisSettings` 互換 view・`Settings.analysis`・旧 `analysis.*` の変換、`LLMBackend.romanize*`
  shim、`romanization` task alias を削除し、`docs/migration.md` に破壊的変更として書く。
- 失敗系: 旧 `analysis` / `llm.routes.romanization` を書いた設定は、黙って無視せず明確なエラーにする。

## 11. 品質・コストの検証

`yomiage dict eval` は、正解読み付き fixture（同形異音語・難読語・数字単位・英字を含む断片）に対して
provider ごとに次を出す。生データは docs にコミットせず、再現コマンドと要約だけを残す。

| 指標 | 定義 |
|---|---|
| 検出 recall | 人手で付けた要注意箇所のうち target になった割合 |
| 直した数 | 基準（LLM なし）で誤読だった箇所が正しくなった数 |
| **壊した数** | 基準で正しかった箇所が誤った読みになった数 |
| 保留率 | `deferred` と無回答の割合 |
| 一致率 | 複数 proposer の `resolved` が同じ読みだった割合と、そのときの正答率 |
| 要求数・所要時間 | 文書あたりの物理要求数、1 要求の中央値。usage が取れる provider は tokens も |

- 基準の誤読は、probe のあるエンジンではエンジンの読みと正解の比較で機械的に求める。
- 既定値変更（BND-011）の判定には「直した数 − 壊した数」と壊した数の上限を使う。
- 費用の回帰はモック LLM の task 記録で固定する（BND-002 前後で要求集合が同じ、BND-005 以降は
  2 回目の要求が 0）。
- 実測は `RUN_PAID_LLM_TESTS=1`（OpenCode Go）または `RUN_SUBSCRIPTION_LLM_TESTS=1`（Claude / Codex）を
  明示したときだけ行う。
- probe の cache hit 率と追加リクエスト数を metrics に出す。

### 11.1 BND-010 の実測（2026-11-29）

条件: `tests/fixtures/pronunciation/eval_stories.json`（自作の 5 文書・32 箇所。基準の誤読 8 箇所は
VOICEVOX ENGINE 0.25.2 の実測）、probe なし（難読漢字 3 箇所は問い合わせない）、各 provider 2 回
（1 回 5 要求）。生データは `data/external/analysis/eval-20261129/`（コミットしない）。
再現: `yomiage dict eval --fixture tests/fixtures/pronunciation/eval_stories.json --llm-provider …`。

| provider | 直した / 壊した（1 回目, 2 回目） | 保留率 | 1 要求の中央値 |
|---|---|---|---|
| `codex_cli`（既定モデル、reasoning low） | 6/0, 6/0 | 0% | 約 6.6 秒 |
| `claude_cli`（haiku） | 6/0, 6/1 | 0% | 約 5 秒 |
| `opencode_go` glm-5.3-flash | 3/1, 3/1 | 0% | 約 3 秒 |
| `opencode_go` qwen3.8-flash（現行既定） | 2/0, 4/0 | 41%（数字の文書の窓が 2 回とも失敗） | 9〜19 秒 |
| `opencode_go` deepseek-v4-flash / kimi-k2.6 | 全要求が HTTP 400（invalid_request）。原因未調査 | — | — |

- Claude と Codex が同じ読みを返した 26 箇所のうち正解は 24。外れた 2 箇所（何時→なんじ、
  気質→きしつ）はどちらも文脈上ありうる読みで、正解の付け方が厳しい可能性がある。Claude が 2 回目に
  壊した 1 箇所（一時→いっとき）も同様。fixture の正解は結果を見て変えていない。
- 標本が小さい（直せる箇所 8）。順位の目安であって、確率の推定には使えない。

決定（BND-011 の入力）:

- 読み提案の推奨経路は、定額 CLI を有効にした利用者には `codex_cli` → `claude_cli` の順
  （どちらも壊した数が最小で直した数が最大）。CLI provider は既定で無効なので、配布設定の
  `romanization` route は変えない。
- OpenCode Go の中では glm-5.3-flash が速く保留も無いが、2 回とも 1 箇所壊した。qwen3.8-flash は
  壊さないが窓の失敗と遅さが大きい。OpenCode Go の既定モデルの変更は、窓の失敗の原因を調べて
  から決める。
- `--accept-agreed` の推奨値は 2（Claude と Codex の両方が同じ読み）。この条件での不一致は
  上の 2 箇所だけだった。

### 11.2 OpenCode Go の失敗の原因（2026-11-29）

- `deepseek-v4-flash`: HTTP 400「OpenCode Go に含まれない」。`kimi-k2.6`: HTTP 410「deprecated」。
  どちらも `llm/catalog.py`（2026-08-29 の一覧）が古いのが原因で、読み提案の問題ではない。
- `qwen3.8-flash` の窓の失敗: 応答が thinking だけで、出力上限（`min_output_tokens` 2048）を使い切って
  `stop_reason=max_tokens` になり、本文が空だった。数字＋助数詞の文書（十分・一分・一月）で毎回起きる。
  - 上限を 8192 にしても同じ窓は 81 秒考えて上限に達した。残りの窓は 1 要求 4〜12 秒で、直した 3・壊した 0。
  - thinking を無効にすると（`thinking: {type: disabled}`）全窓が 1.6〜3.6 秒で成功し、直した 4・壊した 1
    （保留 0%）。glm-5.3-flash（3/1）と同程度。
- 失敗した窓の target は未解決として記録されないので、次の run でも再び問い合わせる。thinking ありの
  qwen3.8-flash を既定にすると、BND-011 の受入（2 回目の要求 0）を数字を含む作品で満たせない。
- `GET /models` の現行一覧（37 件、text model は 31 件）で `llm/catalog.py` を更新した。無料枠の
  DeepSeek は一覧に無く、DeepSeek V4.1 Flash の ID は `deepseek-v4.1-flash`（Go の利用枠を消費する）。
- `deepseek-v4.1-flash`: `min_output_tokens` 2048 では 2 回目に 3 窓が推論だけで上限に達した
  （`finish_reason=length`、本文 0 文字。直した 1・保留 67%）。1 回目は 6/0。8192 にした 2 回は
  直した 6・5、壊した 0、保留 0%、1 要求の中央値 4.6〜5.0 秒。

決定（BND-011）: 壊した数の上限を 0 とし、それを満たす `deepseek-v4.1-flash`（`min_output_tokens`
8192）を OpenCode Go の既定にして、`pronunciation.llm: propose` / `expression.policy: off` を既定にした。

## 12. 保留事項

- 同形異音語リストの初期内容と保守方法（作品ジャンルで偏る）。
- `rare_kanji` の人名・地名の扱い（probe 前提にしたので費用は抑えられるが、review の件数は増える）。
- VoiSona のユーザー辞書 API の有無（BND-007 の先行確認に依存）。
- BND-011 の「壊した数の上限」の具体値。BND-010 の実測では最良の経路で 0〜1/32。fixture を
  増やしてから決める。
- OpenCode Go の deepseek-v4-flash / kimi-k2.6 が HTTP 400 になる原因と、qwen3.8-flash の窓の失敗。
- ルビの伝播を自動適用に格上げするか（その場合は `ReadingSpan.origin` に新しい値が要る）。
- OpenCode の CLI（`opencode run`）経由の接続。現状は HTTP API で足りるため対象外とする。

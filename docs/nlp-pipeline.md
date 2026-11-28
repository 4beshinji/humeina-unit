# NLP処理パイプライン

Reader・Batch・SDKの読み上げは、原文と読み指定を保持する共通の発話解析を使う。
Studioは台本の話者・感情指定を維持し、同じ辞書適用・合成サービスへ渡す。

```mermaid
flowchart TD
    A[本文・HTMLルビ・明示修正] --> B[TextDocument: 原文と位置付き読み]
    B --> C[正規化と共通・作品辞書]
    C --> D[構造分類と根拠のある話者確定]
    D --> E{expression.policy}
    E -->|off| G[UtterancePlan]
    E -->|selective: 未解決だけ| F[SceneAnalyzer: 予算内の窓]
    E -->|full: 全対象| F
    F --> G
    G --> H[ParamMapper.context_for / 共通parameter resolver]
    G --> I[読み指定と数式辞書から合成用本文を生成]
    H --> J[SynthesisService / Provider adapter]
    I --> J
```

## 原文・読み・正規化

`TextProcessor.process_document()`は`TextDocument`を返す。`original`はルビの親文字を
残した表示本文、`text`は正規化本文、`source_map`は正規化後の各文字が由来する原文の
半開区間`[start, end)`である。NFKCによる展開・結合や注記削除の時点で範囲を伝播する。
変換済み本文の部分一致で位置を推定し直さない。

`extract_html_document()`はinlineタグ間へ改行を挿入せず、`rb`の有無に対応してルビを
`ReadingSpan`へ取り込む。読み指定は範囲・表記・読み・根拠・適用範囲・辞書ID・版を保持する。
優先順位は出現箇所の明示修正、原文ルビ、作品辞書、共通辞書、LLM提案。同順位の重複語句は
長い語句を優先し、採用しなかった競合も`conflicts`へ保存する。共通辞書は同梱英字辞書より優先する。

`Utterance.text_content`が発話に対応する原文・読みを保持し、`synthesis_text`が位置指定を適用する。
`render_speech_text()`は続いて既存の数式辞書・規則を適用する。字幕・表示用本文は上書きしない。
低水準の互換API `TextProcessor.process()`は従来の文字列クリーニングとして残る。

辞書のYAML形式・保存先は[設定リファレンス](configuration.md#pronunciation-と-expression)を参照。
読み補正（`PronunciationService`）は演出の LLM 分析とは独立して動き、`pronunciation.llm: propose`
のときだけ LLM に問い合わせる。未登録の日本語全語をLLMへ送ることはない。`pronunciation.detect`の
検出器（`explicit`: `TextDocument.reading_targets`で明示した範囲、`latin`: 英字語句）が挙げた
箇所だけを候補にし、同じ表層・同じ前後文脈の出現は 1 回だけ問い合わせる。提案は仮名・ID・範囲を検証し、
上位の読みを上書きしない。失敗・予算超過で決まらなかった箇所は plan warning
`READING_PROPOSAL_INCOMPLETE` に件数だけを残す（本文は残さない）。

取得元（Batch の URL、Reader・API の `source`）が分かる実行では、回答を作品ごとの回答ストア
（SQLite、`pronunciation.store_dir/answers.sqlite3`）に記録し、同じ作品では次の規則で再利用する。
保存するのは表層と前後最大 8 文字だけで、LLM へ渡した 32 文字文脈は保存しない。

| ストアの状態 | 次回の扱い |
|---|---|
| `accepted` | 問い合わせない。読みを適用する |
| `rejected` | 問い合わせない。適用しない |
| `pending` かつ `resolved` | 問い合わせない。`pronunciation.apply_unconfirmed` が真なら当該 run に適用する |
| `pending` かつ `deferred` | 同じ proposer には問い合わせない。別の provider・model・prompt_version なら問い合わせる |
| 複数 proposer の `resolved` が食い違う | 適用しない（`READING_ANSWER_CONFLICT`）。`yomiage dict review` で決める |

確認と辞書への昇格は [`yomiage dict`](cli-reference.md#読み辞書dict) で行う。

## 構造と話者

`TextClassifier.classify()`が全文から位置を持つ論理セグメントを作る。複数文・複数行の
`「台詞」`は一つの発話であり、TTS用に後から分割しても同じ話者と音声意図を継承する。
地の文の段落も位置を保つ。`***`などの場面区切りは合成対象から除き、Planへ警告を記録する。

| content_kind | 分類 |
|---|---|
| `plain` | 括弧・引用を含む一般文章を地の文として読む |
| `novel` | `「」`は台詞、`（）`・`()`・`『』`は心内語 |
| `script` | 台本向け。丸括弧を心内語にしない。Studioでは話者欄をそのまま維持 |

`SpeakerExtractor`の候補一覧と確定話者は別である。発話動詞との対応、既知人物の指定などを
根拠として確定し、直前の主語だけでは確定しない。例えば`空は青かった。「きれいだね。」`の
台詞の話者は未解決となる。機械的な二人交互発話では補完しない。
`Utterance.speaker_origin`は`explicit`・`rule`・`llm`・`default`、`unresolved_reason`は
判断できなかった理由を記録する。

## LLM窓と保留

| expression.policy | 動作 |
|---|---|
| `off` | LLM構築・probe・生成を行わない。辞書・指定・規則だけで合成可能 |
| `selective` | 未解決の台詞・心内語を対象にする。地の文は中立 |
| `full` | 場面区切り以外を分析。規則や明示指定で確定した話者は保護する |

既知話者の台詞にLLMで演出を付けたい場合は`full`を使う。新規の推奨例は一般文章向けに
`plain/off`を明示する。旧設定と配布設定は`novel/full`を維持している。
聴感比較を終える前に既存利用者の解析範囲を切り替えないためである。

`SceneAnalyzer`はsystem・指示・既知人物・周辺文脈・対象本文を同じ入力予算に含める。
出力要求は`512 + 96 × 対象数`で、routeの実効上限と照合する。2,048 tokensなら最大16対象、
4,096 tokensなら既定の`max_items: 25`までになる。日本語・ASCII混在のtoken数は保守的な推定であり、
モデルの厳密なtokenizer計測ではない。

一発話が長すぎる場合は内部範囲へ分割し、発話IDを保って統合する。部分範囲の話者・シーン・感情が
競合したら保留する。応答の`status: deferred`は正当な保留で、欠落とは区別する。
重複ID、対象外ID、未知ラベル、不正な強度は採用せず、不正・欠落対象だけ一度再問い合わせする。
context超過の二分割には深さ・要求数上限があり、予算切れでも成功済み結果と確定済みの読みを保つ。
物理要求の再試行・キャッシュ・使用量計測は既存の`LLMService`が担当する。

窓を作っても、現在のReaderはPlan全体の確定後に再生する。先頭窓からの即時再生は未実装。
ニュースの要約・翻訳は読み上げの`expression.policy`・`pronunciation.llm`とは独立した明示機能である。

## パラメータと再利用

`ParamMapper.context_for()`がReader・SDK・新Batchに共通のprofile・scene・emotion・明示上書きを
渡し、`resolve_voice_parameters()`が解決する。プロファイルで計算済みの感情は再補正しない。
VOICEPEAKの既存YAMLの速度・pitchは読み込み時に相対値へ変換し、Provider固有の出力値は
adapterで一度だけ生成する。プロファイル固有の演出は既存の計算規則を維持している。
新しい平滑化やシーン持続補正は比較結果がないため採用していない。

Planは本文・読み・解析設定・結果・利用するモデル情報を識別に含める。辞書変更や再解析で
内容が変わった場合は新しいPlanになる。Provider変更だけなら保存済みPlanを再利用する。
合成cacheには実際の合成用本文・Provider版・パラメータを含め、読みが変われば再合成する。
旧manifestの文番号・artifactは既存runのまま維持する。

[実装計画と検証結果](improvement/speech-quality-refactoring-plan.md)、
[原文保持のADR](adr/ADR-0002-utterance-plan-and-identities.md)も参照。

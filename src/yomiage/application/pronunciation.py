"""読み補正（Pronunciation）の use case（ADR-0004 §4.1）。

原文から合成用の読みを決める。ルビ・静的読み・確認済み辞書を決定的に適用し、検出器が挙げた
未確定の箇所だけを proposer（LLM など）に問い合わせる。話者・感情（Expression）と LLM 接続の
詳細は扱わない。全入口（Reader / Batch / API / SDK）は ``NLPAnalyzer.analyze_for_plan`` から
``resolve`` を通る。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, replace

from loguru import logger

from ..core.identity import fingerprint
from ..core.models import PlanWarning
from ..core.pronunciation import (
    REASON_PRIORITY,
    ReadingAnswer,
    ReadingTarget,
    TargetReason,
    is_kanji,
    kana_key,
)
from ..core.text import STATIC_READINGS, ReadingSpan, TextDocument
from ..ports.llm import StructuredLLM
from ..ports.pronunciation import (
    AnswerStore,
    DocumentProcessor,
    ProbeError,
    PronunciationContext,
    ProposalBudget,
    ReadingDetector,
    ReadingDictionary,
    ReadingProbe,
    ReadingProposer,
)

READING_PROPOSAL_INCOMPLETE = "READING_PROPOSAL_INCOMPLETE"
READING_LLM_UNAVAILABLE = "READING_LLM_UNAVAILABLE"
READING_ANSWER_CONFLICT = "READING_ANSWER_CONFLICT"
READING_TARGETS_TRUNCATED = "READING_TARGETS_TRUNCATED"
READING_PROBE_FAILED = "READING_PROBE_FAILED"
#: 合成時に照合する読み（明示・ルビは常に置換するので含めない。§4.3）。
MATCHABLE_ORIGINS = frozenset({"llm", "work_dictionary", "common_dictionary"})
#: 既知の読みがあり、ほかの出現をエンジンの読みと突き合わせる読み（§4.1 の ENGINE_MISMATCH）。
_KNOWN_ORIGINS = frozenset({"ruby", "work_dictionary", "common_dictionary"})
#: ルビの伝播で記録する回答の proposer。LLM ではないので自動では適用しない。
RUBY_PROPOSER = {"kind": "ruby", "prompt_version": "1"}


def proposer_key(identity: dict) -> str:
    """回答ストアで proposer を区別するキー（provider・model・prompt_version が変われば別）。"""

    return "p:" + fingerprint(identity)


@dataclass(frozen=True, slots=True)
class PronunciationResult:
    """読みを確定した文書と、未解決などの警告。"""

    document: TextDocument
    warnings: tuple[PlanWarning, ...] = ()
    #: 問い合わせ・記録の対象にした target（probe の読みと上限の適用後）。
    targets: tuple[ReadingTarget, ...] = ()


class PronunciationService:
    """辞書・規則・提案器を組み合わせて文書の読みを確定する。"""

    def __init__(
        self,
        *,
        processor: DocumentProcessor,
        dictionary: ReadingDictionary,
        detectors: Sequence[ReadingDetector] = (),
        proposer: ReadingProposer | None = None,
        budget: ProposalBudget | None = None,
        store: AnswerStore | None = None,
        apply_unconfirmed: bool = True,
        proposer_expected: bool = False,
        max_targets: int = 200,
        ruby_readings: Callable[[TextDocument], dict[str, str]] | None = None,
        probes: Mapping[str, ReadingProbe] | None = None,
        probe_policy: str = "batch",
    ) -> None:
        self.processor = processor
        self.dictionary = dictionary
        self.detectors = tuple(detectors)
        self.proposer = proposer
        self.budget = budget or ProposalBudget()
        self.store = store
        #: 未確認（pending）の resolved 回答を当該 run に適用する。
        self.apply_unconfirmed = apply_unconfirmed
        #: 設定上は提案を求めているのに proposer が無い（LLM 未装備）場合に warning を出す。
        self.proposer_expected = proposer_expected
        if max_targets < 1:
            raise ValueError("max_targets must be positive")
        self.max_targets = max_targets
        #: ルビの伝播（RUBY 理由の target）に使う、表層 → ルビの読み。
        self.ruby_readings = ruby_readings
        #: provider 名 → エンジンの読みの probe（§6）。
        self.probes = dict(probes or {})
        if probe_policy not in ("off", "batch", "always"):
            raise ValueError(f"unknown probe policy: {probe_policy}")
        self.probe_policy = probe_policy
        #: probe が無くても probe がある実行として扱う（評価・``dict scan --assume-probe``）。
        self.probe_available = False

    def probe_for(self, context: PronunciationContext) -> ReadingProbe | None:
        """この実行で使う probe。``pronunciation.probe`` と実行の種類・provider で決まる。"""

        if self.probe_policy == "off" or context.provider is None:
            return None
        if self.probe_policy == "batch" and context.mode == "interactive":
            return None
        return self.probes.get(context.provider)

    def identity(self) -> dict:
        """plan identity に入れる、読み補正の設定と proposer の識別情報。"""

        return {
            "detectors": [str(detector.reason) for detector in self.detectors],
            "proposer": self.proposer.identity() if self.proposer is not None else None,
        }

    def targets(self, document: TextDocument) -> list[ReadingTarget]:
        """検出器の結果を範囲ごとに統合し、既に読みが付いた範囲を除く。"""

        by_range: dict[tuple[int, int], ReadingTarget] = {}
        for detector in self.detectors:
            for target in detector.detect(document):
                span = (target.start, target.end)
                by_range[span] = by_range[span].merged(target) if span in by_range else target
        return [
            target
            for target in by_range.values()
            if not any(
                target.start < reading.end and reading.start < target.end
                for reading in document.readings
            )
        ]

    async def resolve(
        self,
        text: str | TextDocument,
        context: PronunciationContext | None = None,
    ) -> PronunciationResult:
        """原文から読みを確定する。proposer が失敗しても辞書・規則の結果で完了する。

        ``context.work_key`` があれば回答ストアを引き、§3.3 の規則で回答済みの箇所を問い合わせ
        対象から外す。新しい回答は（採否と種類を問わず）ストアへ記録する。
        """

        context = context or PronunciationContext()
        work_key = context.work_key
        document = self.dictionary.apply(
            self.processor.process_document(text), work_key=work_key
        )
        store = self.store if work_key else None
        probe = self.probe_for(context)
        if (
            self.proposer is None
            and not self.proposer_expected
            and store is None
            and probe is None
        ):
            return PronunciationResult(document)
        targets = self.targets(document)
        warnings: list[PlanWarning] = []
        probed = False
        if probe is not None:
            try:
                targets = await self._probe(probe, document, targets)
                probed = True
            except ProbeError as exc:
                logger.warning(f"Reading probe failed: {exc}")
                warnings.append(
                    PlanWarning(
                        code=READING_PROBE_FAILED,
                        message=(
                            f"the {probe.provider} reading probe failed; readings are "
                            "substituted without checking the engine"
                        ),
                        severity="info",
                    )
                )
        targets, truncated = self._limit(targets, probed=probed)
        if not targets:
            return PronunciationResult(document, tuple(warnings))
        current_key = proposer_key(self.proposer.identity()) if self.proposer else None
        stored = store.lookup(work_key, [t.key for t in targets]) if store else {}
        if store is not None and self._record_ruby(document, targets, stored, work_key, store):
            stored = store.lookup(work_key, [t.key for t in targets])
        readings, ask, conflicts = self._reuse(targets, stored, current_key)
        if truncated:
            warnings.append(
                PlanWarning(
                    code=READING_TARGETS_TRUNCATED,
                    message=(
                        f"{truncated} reading target(s) were not asked because the document "
                        f"exceeded pronunciation.max_targets ({self.max_targets})"
                    ),
                    severity="info",
                )
            )
        if conflicts:
            warnings.append(
                PlanWarning(
                    code=READING_ANSWER_CONFLICT,
                    message=(
                        f"{conflicts} reading target(s) have conflicting unconfirmed answers; "
                        "review them with `yomiage dict review`"
                    ),
                )
            )
        if ask and self.proposer is None and self.proposer_expected:
            warnings.append(
                PlanWarning(
                    code=READING_LLM_UNAVAILABLE,
                    message=(
                        f"{len(ask)} reading target(s) were read by rules only because "
                        "pronunciation.llm is propose but no LLM is configured"
                    ),
                    severity="info",
                )
            )
        if ask and self.proposer is not None:
            outcome = await self.proposer.propose(document, ask, budget=self.budget)
            if store is not None and outcome.answers:
                store.record(work_key, ask, outcome.answers, proposer_key=current_key)
            readings.update(
                (a.target_key, a.reading) for a in outcome.answers if a.status == "resolved"
            )
            if outcome.unresolved:
                warnings.append(
                    PlanWarning(
                        code=READING_PROPOSAL_INCOMPLETE,
                        message=(
                            f"{len(set(outcome.unresolved))} reading target(s) were left "
                            "unresolved because a proposal request failed or exceeded its budget"
                        ),
                    )
                )
        spans = [
            ReadingSpan(
                target.start,
                target.end,
                target.surface,
                readings[target.key],
                "llm",
                "occurrence",
                "proposal:" + fingerprint((target.start, target.end, readings[target.key])),
                "1",
            )
            for target in targets
            if target.key in readings
        ]
        return PronunciationResult(
            document.with_readings(spans), tuple(warnings), tuple(targets)
        )

    async def _probe(
        self,
        probe: ReadingProbe,
        document: TextDocument,
        targets: list[ReadingTarget],
    ) -> list[ReadingTarget]:
        """エンジンの読みを target に付け、既知の読みとの食い違いを ENGINE_MISMATCH にする。

        同時に、合成時に照合する読み（辞書・LLM 由来）の範囲も probe して cache を満たす。
        ルビの再出現のうち、エンジンがルビと同じに読む箇所は確認対象から外す。
        """

        original = document.original
        known: dict[str, str] = {}
        for reading in document.readings:
            if reading.origin in _KNOWN_ORIGINS:
                known.setdefault(reading.surface, reading.reading)
        by_range = {(t.start, t.end): t for t in targets}
        for surface in known:
            start = original.find(surface)
            while start >= 0:
                end = start + len(surface)
                standalone = not (start and is_kanji(original[start - 1])) and not (
                    end < len(original) and is_kanji(original[end])
                )
                covered = any(
                    start < r.end and r.start < end for r in document.readings
                )
                if standalone and not covered and (start, end) not in by_range:
                    by_range[(start, end)] = ReadingTarget.at(
                        original, start, end, [TargetReason.ENGINE_MISMATCH]
                    )
                start = original.find(surface, start + 1)
        spans = [
            *by_range,
            *((r.start, r.end) for r in document.readings if r.origin in MATCHABLE_ORIGINS),
        ]
        engine = await probe.readings(original, list(dict.fromkeys(spans)))
        result: list[ReadingTarget] = []
        for span, target in by_range.items():
            reading = engine.get(span)
            if reading is not None:
                target = replace(target, engine_reading=reading)
            expected = known.get(target.surface)
            if target.reasons == {TargetReason.ENGINE_MISMATCH} or TargetReason.RUBY in (
                target.reasons
            ):
                if reading is not None and expected and kana_key(reading) == kana_key(expected):
                    if _review_only(target) or target.reasons == {TargetReason.ENGINE_MISMATCH}:
                        continue  # エンジンが既知の読みどおりに読む
                elif reading is not None and expected:
                    target = target.merged(
                        replace(target, reasons=frozenset({TargetReason.ENGINE_MISMATCH}))
                    )
                elif target.reasons == {TargetReason.ENGINE_MISMATCH}:
                    continue  # エンジンの読みが取れなければ食い違いとは言えない
            result.append(target)
        return result

    def _limit(
        self, targets: list[ReadingTarget], *, probed: bool = False
    ) -> tuple[list[ReadingTarget], int]:
        """probe の無い実行では難読漢字だけの target を落とし、上限を理由の優先順で適用する。

        ルビの伝播だけの target は問い合わせないので上限に数えない。
        """

        if not (probed or self.probe_available):
            targets = [t for t in targets if t.reasons != {TargetReason.RARE_KANJI}]
        askable = [t for t in targets if not _review_only(t)]
        if len(askable) <= self.max_targets:
            return targets, 0
        ranked = sorted(
            askable,
            key=lambda t: (min(REASON_PRIORITY[reason] for reason in t.reasons), t.start),
        )
        kept = {id(t) for t in ranked[: self.max_targets]}
        limited = [t for t in targets if id(t) in kept or _review_only(t)]
        return limited, len(askable) - self.max_targets

    def _record_ruby(
        self,
        document: TextDocument,
        targets: list[ReadingTarget],
        stored: dict,
        work_key: str,
        store: AnswerStore,
    ) -> bool:
        """ルビの再出現を ``proposer.kind=ruby`` の回答として記録する（未記録の key だけ）。"""

        if self.ruby_readings is None:
            return False
        ruby = [t for t in targets if TargetReason.RUBY in t.reasons]
        if not ruby:
            return False
        readings = self.ruby_readings(document)
        key = proposer_key(RUBY_PROPOSER)
        recorded = {k for k, rows in stored.items() if any(r.proposer_key == key for r in rows)}
        answers = {
            t.key: ReadingAnswer(t.key, "resolved", readings[t.surface], RUBY_PROPOSER)
            for t in ruby
            if t.surface in readings and t.key not in recorded
        }
        if not answers:
            return False
        store.record(
            work_key,
            [t for t in ruby if t.key in answers],
            list(answers.values()),
            proposer_key=key,
        )
        return True

    def _reuse(
        self,
        targets: list[ReadingTarget],
        stored: dict,
        current_key: str | None,
    ) -> tuple[dict[str, str], list[ReadingTarget], int]:
        """§3.3 の再問い合わせ規則。適用する読み・問い合わせる target・食い違い件数を返す。"""

        readings: dict[str, str] = {}
        ask: list[ReadingTarget] = []
        conflicts: set[str] = set()
        for target in targets:
            rows = stored.get(target.key, [])
            if _review_only(target) and not any(
                r.decision == "accepted" for r in rows
            ):
                continue  # ルビの伝播だけの箇所は問い合わせない
            if not rows:
                ask.append(target)
                continue
            accepted = {r.reading for r in rows if r.decision == "accepted" and r.reading}
            if accepted:
                if len(accepted) == 1:
                    readings[target.key] = next(iter(accepted))
                else:
                    conflicts.add(target.key)
                continue
            if any(r.decision == "rejected" for r in rows):
                continue
            # ルビの伝播による回答は確認前に適用しない。LLM にも聞き直さない。
            automatic = [r for r in rows if r.proposer.get("kind") != "ruby"]
            if not automatic:
                continue
            rows = automatic
            pending = {r.reading for r in rows if r.status == "resolved" and r.reading}
            if len(pending) > 1:
                conflicts.add(target.key)
                continue
            if pending:
                if self.apply_unconfirmed:
                    readings[target.key] = next(iter(pending))
                continue
            # deferred だけ: 同じ proposer には聞き直さない。別の proposer なら問い合わせる。
            if current_key is not None and all(r.proposer_key != current_key for r in rows):
                ask.append(target)
        return readings, ask, len(conflicts)


def _review_only(target: ReadingTarget) -> bool:
    """ルビの伝播（とエンジンとの食い違い）だけの target。LLM には聞かず、確認対象にする。"""

    return TargetReason.RUBY in target.reasons and target.reasons <= {
        TargetReason.RUBY,
        TargetReason.ENGINE_MISMATCH,
    }


# --- 英字語句のかな化（旧 LLMBackend.romanize*） -------------------------------------------

_ROMAN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9.+#_/-]*")
_ROMANIZE_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "reading": {"type": "string"}},
        "required": ["id", "reading"],
    },
}


async def romanize_texts(
    llm: StructuredLLM | None,
    texts: Sequence[str],
    *,
    memo: MutableMapping[str, str] | None = None,
    task: str = "reading_proposal",
) -> list[str]:
    """文中の英字語句をかなへ置き換える。未知語だけを重複排除して 1 要求で問い合わせる。

    ``memo`` は語句ごとの読みを呼び出しをまたいで保持する。LLM が無い・失敗した場合は
    静的読みと ``memo`` だけで置換し、残りの英字はそのまま返す。
    """

    texts = list(texts)
    if not texts:
        return []
    memo = memo if memo is not None else {}
    terms = list(dict.fromkeys(term for text in texts for term in _ROMAN_TOKEN.findall(text)))
    readings = dict(STATIC_READINGS)
    readings.update({term: memo[term] for term in terms if term in memo})
    unknown = [term for term in terms if term not in readings]
    if unknown and llm is not None:
        items = [{"id": index, "term": term} for index, term in enumerate(unknown)]
        prompt = (
            "次の英字語句を日本語音声読み上げ用のカタカナへ変換してください。"
            "固有名詞は一般的な日本語読みを使い、JSON配列のみ返してください。\n"
            + json.dumps(items, ensure_ascii=False)
            + '\n形式: [{"id": 0, "reading": "..."}]'
        )
        try:
            result = await llm.generate_json(
                prompt,
                system="あなたは日本語の読み仮名変換器です。",
                temperature=0.1,
                task=task,
                json_schema=_ROMANIZE_SCHEMA,
                max_tokens=max(128, len(unknown) * 24),
            )
        except Exception as exc:
            logger.warning(f"Romanization batch failed: {type(exc).__name__}")
            result = []
        for item in result if isinstance(result, list) else ():
            if not isinstance(item, dict):
                continue
            index, reading = item.get("id"), item.get("reading")
            if isinstance(index, int) and 0 <= index < len(unknown) and isinstance(reading, str):
                readings[unknown[index]] = memo[unknown[index]] = reading
    # 長い語句を先に置換し、部分一致による破損を避ける。
    ordered = sorted(readings.items(), key=lambda item: len(item[0]), reverse=True)
    converted: list[str] = []
    for text in texts:
        for term, reading in ordered:
            text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", reading, text)
        converted.append(text)
    return converted


__all__ = [
    "MATCHABLE_ORIGINS",
    "READING_ANSWER_CONFLICT",
    "READING_PROBE_FAILED",
    "READING_TARGETS_TRUNCATED",
    "RUBY_PROPOSER",
    "READING_LLM_UNAVAILABLE",
    "READING_PROPOSAL_INCOMPLETE",
    "PronunciationResult",
    "PronunciationService",
    "proposer_key",
    "romanize_texts",
]

"""読み補正（Pronunciation）の use case（ADR-0004 §4.1）。

原文から合成用の読みを決める。ルビ・静的読み・確認済み辞書を決定的に適用し、検出器が挙げた
未確定の箇所だけを proposer（LLM など）に問い合わせる。話者・感情（Expression）と LLM 接続の
詳細は扱わない。全入口（Reader / Batch / API / SDK）は ``NLPAnalyzer.analyze_for_plan`` から
``resolve`` を通る。
"""

from __future__ import annotations

import json
import re
from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass

from loguru import logger

from ..core.identity import fingerprint
from ..core.models import PlanWarning
from ..core.pronunciation import ReadingTarget
from ..core.text import STATIC_READINGS, ReadingSpan, TextDocument
from ..ports.llm import StructuredLLM
from ..ports.pronunciation import (
    AnswerStore,
    DocumentProcessor,
    PronunciationContext,
    ProposalBudget,
    ReadingDetector,
    ReadingDictionary,
    ReadingProposer,
)

READING_PROPOSAL_INCOMPLETE = "READING_PROPOSAL_INCOMPLETE"
READING_LLM_UNAVAILABLE = "READING_LLM_UNAVAILABLE"
READING_ANSWER_CONFLICT = "READING_ANSWER_CONFLICT"


def proposer_key(identity: dict) -> str:
    """回答ストアで proposer を区別するキー（provider・model・prompt_version が変われば別）。"""

    return "p:" + fingerprint(identity)


@dataclass(frozen=True, slots=True)
class PronunciationResult:
    """読みを確定した文書と、未解決などの警告。"""

    document: TextDocument
    warnings: tuple[PlanWarning, ...] = ()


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
        if self.proposer is None and not self.proposer_expected and store is None:
            return PronunciationResult(document)
        targets = self.targets(document)
        if not targets:
            return PronunciationResult(document)
        current_key = proposer_key(self.proposer.identity()) if self.proposer else None
        stored = store.lookup(work_key, [t.key for t in targets]) if store else {}
        readings, ask, conflicts = self._reuse(targets, stored, current_key)
        warnings: list[PlanWarning] = []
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
        return PronunciationResult(document.with_readings(spans), tuple(warnings))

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
    task: str = "romanization",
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
    "READING_ANSWER_CONFLICT",
    "READING_LLM_UNAVAILABLE",
    "READING_PROPOSAL_INCOMPLETE",
    "PronunciationResult",
    "PronunciationService",
    "proposer_key",
    "romanize_texts",
]

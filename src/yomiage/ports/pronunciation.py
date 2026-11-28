"""読み補正（Pronunciation）の port（ADR-0004 §3.4）。

``PronunciationService`` は具象の TextProcessor・辞書・LLM 提案器を知らず、ここに定義した
契約だけに依存する。probe・回答ストア・エンジン辞書同期の port は BND-005〜007 で追加する。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from ..core.pronunciation import ReadingAnswer, ReadingTarget, TargetReason
from ..core.text import TextDocument
from .llm import TokenBudget

PronunciationMode = Literal["interactive", "batch", "scan"]


@dataclass(frozen=True, slots=True)
class PronunciationContext:
    """読み解決の呼び出し文脈。``work_key`` が無ければ回答を作品へ保存しない。"""

    work_key: str | None = None
    provider: str | None = None
    mode: PronunciationMode = "interactive"


@dataclass(frozen=True, slots=True)
class ProposalBudget:
    """1 文書あたりの提案要求の上限。"""

    tokens: TokenBudget = field(default_factory=TokenBudget)
    max_output_tokens: int = 4096
    max_requests: int = 100


@dataclass(frozen=True, slots=True)
class ProposalOutcome:
    """提案の結果。``unresolved`` は失敗・予算超過・無回答で読みが決まらなかった target key。"""

    answers: tuple[ReadingAnswer, ...] = ()
    unresolved: tuple[str, ...] = ()
    requests: int = 0


@runtime_checkable
class DocumentProcessor(Protocol):
    """原文を正規化し、ルビ・静的読みを付けた ``TextDocument`` を作る。"""

    def process_document(self, text: str | TextDocument) -> TextDocument: ...


@runtime_checkable
class ReadingDictionary(Protocol):
    """確認済み辞書（作品 > 共通）を文書へ適用する。"""

    def apply(self, document: TextDocument) -> TextDocument: ...


@runtime_checkable
class ReadingDetector(Protocol):
    """決定的な規則で問い合わせ候補を見つける。"""

    reason: TargetReason

    def detect(self, document: TextDocument) -> Sequence[ReadingTarget]: ...


@runtime_checkable
class ReadingProposer(Protocol):
    """target ごとに正しい読みを提案する（LLM など）。"""

    async def propose(
        self,
        document: TextDocument,
        targets: Sequence[ReadingTarget],
        *,
        budget: ProposalBudget,
    ) -> ProposalOutcome: ...

    def identity(self) -> dict: ...


@runtime_checkable
class AnswerRecorder(Protocol):
    """採用した回答を記録する。BND-005 で SQLite の ``AnswerStore`` に置き換える。"""

    def record(
        self,
        document: TextDocument,
        targets: Sequence[ReadingTarget],
        answers: Sequence[ReadingAnswer],
    ) -> None: ...


__all__ = [
    "AnswerRecorder",
    "DocumentProcessor",
    "PronunciationContext",
    "PronunciationMode",
    "ProposalBudget",
    "ProposalOutcome",
    "ReadingDetector",
    "ReadingDictionary",
    "ReadingProposer",
]

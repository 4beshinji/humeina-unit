"""読み補正（Pronunciation）の port（ADR-0004 §3.4）。

``PronunciationService`` は具象の TextProcessor・辞書・LLM 提案器を知らず、ここに定義した
契約だけに依存する。エンジン側の probe・辞書同期の契約もここに置く（§6）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from ..core.pronunciation import ReadingAnswer, ReadingTarget, TargetReason
from ..core.text import TextDocument
from .llm import TokenBudget

PronunciationMode = Literal["interactive", "batch", "scan"]
Decision = Literal["pending", "accepted", "rejected"]
DECISIONS: tuple[Decision, ...] = ("pending", "accepted", "rejected")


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
    """確認済み辞書（作品 > 共通）を文書へ適用する。``work_key`` で作品辞書を選ぶ。"""

    def apply(self, document: TextDocument, *, work_key: str | None = None) -> TextDocument: ...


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


@dataclass(frozen=True, slots=True)
class StoredAnswer:
    """回答ストアの 1 行。本文の文脈は前後最大 8 文字（``before`` / ``after``）だけを持つ。"""

    work_key: str
    target_key: str
    proposer_key: str
    surface: str
    scope: str
    before: str
    after: str
    reasons: tuple[str, ...]
    status: str
    reading: str | None
    proposer: dict
    decision: Decision = "pending"
    occurrences: int = 1
    first_seen: str = ""
    last_seen: str = ""
    promoted_to: str | None = None


@runtime_checkable
class AnswerStore(Protocol):
    """作品ごとの回答を保存し、同じ箇所を二度問い合わせないための記録（§3.3）。"""

    def lookup(self, work_key: str, keys: Sequence[str]) -> dict[str, list[StoredAnswer]]: ...

    def record(
        self,
        work_key: str,
        targets: Sequence[ReadingTarget],
        answers: Sequence[ReadingAnswer],
        *,
        proposer_key: str,
    ) -> None: ...

    def decide(
        self,
        work_key: str,
        keys: Sequence[str],
        decision: Decision,
        *,
        proposer_key: str | None = None,
    ) -> int: ...

    def answers(self, work_key: str) -> list[StoredAnswer]: ...


class ProbeError(RuntimeError):
    """エンジンの読みを取得できなかった（接続・応答の失敗）。呼び出し側は置換ありで続行する。"""


@runtime_checkable
class ReadingProbe(Protocol):
    """合成エンジンが文中の語をどう読むかを返す（§6）。

    ``readings`` は ``text`` の各範囲について、エンジンの読み（カタカナ）を返す。取り出せない
    範囲は ``None``。``cached_only`` では cache だけを引き、エンジンへ要求しない（合成時の照合）。
    文脈は ``core.pronunciation.sentence_bounds`` の文で、cache は
    ``(provider, cache_version, surface, 前後)`` 単位。
    """

    provider: str

    async def readings(
        self,
        text: str,
        spans: Sequence[tuple[int, int]],
        *,
        cached_only: bool = False,
    ) -> dict[tuple[int, int], str | None]: ...


@dataclass(frozen=True, slots=True)
class EngineWord:
    """エンジンのユーザー辞書の 1 語。``pronunciation`` はカタカナ。"""

    word_id: str
    surface: str
    pronunciation: str


@runtime_checkable
class EngineDictionary(Protocol):
    """エンジンのユーザー辞書（エンジン全体で共有される状態。§6 の辞書同期）。"""

    provider: str

    async def words(self) -> list[EngineWord]: ...

    async def add(self, surface: str, pronunciation: str, accent: int | None = None) -> str: ...

    async def update(
        self, word_id: str, surface: str, pronunciation: str, accent: int | None = None
    ) -> None: ...

    async def delete(self, word_id: str) -> None: ...


__all__ = [
    "DECISIONS",
    "AnswerStore",
    "Decision",
    "StoredAnswer",
    "DocumentProcessor",
    "EngineDictionary",
    "EngineWord",
    "ProbeError",
    "ReadingProbe",
    "PronunciationContext",
    "PronunciationMode",
    "ProposalBudget",
    "ProposalOutcome",
    "ReadingDetector",
    "ReadingDictionary",
    "ReadingProposer",
]

"""LLM Transportと互換Backendの契約。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from enum import StrEnum
from typing import AsyncIterator

from ..ports.llm import TokenBudget
from ._compat import romanize_with_generate
from .json import extract_json
from .models import LLMRequest, LLMResponse


class LLMProtocol(StrEnum):
    CHAT_COMPLETIONS = "chat_completions"
    RESPONSES = "responses"
    MESSAGES = "messages"
    OLLAMA_CHAT = "ollama_chat"
    GEMINI = "gemini"


class LLMTransport(ABC):
    """HTTP API形式ごとの最小契約。"""

    provider: str
    model: str
    protocol: LLMProtocol

    @abstractmethod
    async def complete(self, request: LLMRequest) -> LLMResponse:
        """一回の物理リクエストを実行する。"""

    @abstractmethod
    async def health(self) -> bool:
        """接続先が応答可能か確認する。"""

    async def count_tokens(self, text: str) -> int | None:
        """Provider側count endpointがなければNoneを返す。"""

        return None

    async def close(self) -> None:
        """Transportが所有する資源を閉じる。"""


class LLMBackend(ABC):
    """既存feature APIを保つ高水準Backend契約。"""

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
        task: str = "generic",
    ) -> str:
        """テキストを生成する。"""

    async def generate_json(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.1,
        task: str = "generic",
        json_schema: dict | None = None,
        max_tokens: int = 2048,
    ) -> list | dict:
        """JSON生成結果をパースする。"""

        response = await self.generate(
            prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            task=task,
        )
        return extract_json(response)

    @abstractmethod
    async def is_available(self) -> bool:
        """TTL付きの可用性状態を返す。"""

    def effective_output_limit(self, task: str, requested: int = 4096) -> int:
        """route を持たない backend は要求値をそのまま出力上限とする。"""

        return requested

    def analysis_identity(self) -> dict:
        """解析 identity を持たない backend は空の identity を返す。"""

        return {}

    @asynccontextmanager
    async def ensure_job_scope(self, job_id: str) -> AsyncIterator[None]:
        """job 予算を持たない backend では何もしない。"""

        yield

    def context_budget(self, task: str, *, max_items: int = 100) -> TokenBudget:
        """provider の context を知らない backend は既定の予算を返す。"""

        return TokenBudget(max_items=max_items)

    async def romanize(self, text: str) -> str:
        """英字語句を読み仮名へ変換する（BND-003 で読み補正側へ移設）。"""

        return await romanize_with_generate(self, text)

    async def romanize_many(self, texts: list[str]) -> list[str]:
        """複数文を集約してローマ字化する既定実装。"""

        return [await self.romanize(text) for text in texts]

    async def close(self) -> None:
        """所有資源を閉じる。"""

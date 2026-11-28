"""LLM Mount（接続層）の port（ADR-0004）。

読み補正・演出などの消費者は具象 ``LLMService`` ではなく ``StructuredLLM`` に依存する。
接続層はタスク非依存の構造化生成・予算・identity・job scope だけを提供し、プロンプトや
検証規則などのドメイン知識は持たない。テキスト生成（``generate``）と ``close`` は port に
含めない。``close`` は composition root が ``unwrap_llm`` で元の backend に対して行う。
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, AsyncContextManager, Protocol, runtime_checkable


@dataclass(frozen=True)
class TokenBudget:
    """モデル context・安全率・項目数から窓分割の上限を決める値。"""

    context_tokens: int = 32_768
    safety_ratio: float = 0.8
    max_items: int = 100

    def input_limit(self, *, output_tokens: int, overhead_tokens: int = 512) -> int:
        safe_context = int(self.context_tokens * self.safety_ratio)
        return max(1, safe_context - output_tokens - overhead_tokens)


@runtime_checkable
class StructuredLLM(Protocol):
    """消費者が LLM 接続層に求める最小契約。"""

    async def generate_json(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.1,
        task: str = "generic",
        json_schema: dict | None = None,
        max_tokens: int = 2048,
    ) -> list | dict: ...

    def effective_output_limit(self, task: str, requested: int = 4096) -> int: ...

    def analysis_identity(self) -> dict: ...

    def ensure_job_scope(self, job_id: str) -> AsyncContextManager[None]: ...

    def context_budget(self, task: str, *, max_items: int = 100) -> TokenBudget: ...

    async def is_available(self) -> bool: ...


_PORT_METHODS = (
    "generate_json",
    "effective_output_limit",
    "analysis_identity",
    "ensure_job_scope",
    "context_budget",
    "is_available",
)


class _LegacyStructuredLLM:
    """``generate_json`` だけを持つ旧 duck-typed backend を port に揃える互換 wrapper。

    元 backend が持つメソッドは委譲し、無いものは「出力上限なし・identity なし・job scope
    なし・既定 context・利用可能」とする。BND-001 以前の ``getattr`` による分岐と同じ挙動。
    """

    def __init__(self, backend: Any) -> None:
        self.backend = backend

    def _method(self, name: str) -> Any:
        method = getattr(self.backend, name, None)
        return method if callable(method) else None

    async def generate_json(self, prompt: str, **kwargs: Any) -> list | dict:
        return await self.backend.generate_json(prompt, **kwargs)

    def effective_output_limit(self, task: str, requested: int = 4096) -> int:
        method = self._method("effective_output_limit")
        return method(task, requested) if method else requested

    def analysis_identity(self) -> dict:
        method = self._method("analysis_identity")
        return method() if method else {}

    def ensure_job_scope(self, job_id: str) -> AsyncContextManager[None]:
        method = self._method("ensure_job_scope")
        return method(job_id) if method else nullcontext()

    def context_budget(self, task: str, *, max_items: int = 100) -> TokenBudget:
        method = self._method("context_budget")
        return method(task, max_items=max_items) if method else TokenBudget(max_items=max_items)

    async def is_available(self) -> bool:
        method = self._method("is_available")
        return bool(await method()) if method else True


def as_structured_llm(value: Any, *, consumer: str) -> StructuredLLM:
    """消費者の構築時に backend を ``StructuredLLM`` へ揃える。

    port を満たすものはそのまま返し、``generate_json`` だけを持つ旧 backend は互換 wrapper で
    包む。``generate_json`` も無いものは実行時まで遅らせず ``TypeError`` にする。
    """

    if isinstance(value, _LegacyStructuredLLM):
        return value
    if all(callable(getattr(value, name, None)) for name in _PORT_METHODS):
        return value
    if not callable(getattr(value, "generate_json", None)):
        raise TypeError(
            f"{consumer} requires a StructuredLLM; {type(value).__name__} has no generate_json"
        )
    return _LegacyStructuredLLM(value)


def unwrap_llm(value: StructuredLLM | None) -> Any:
    """互換 wrapper を外し、``close`` など接続層固有の操作に使う元 backend を返す。"""

    return value.backend if isinstance(value, _LegacyStructuredLLM) else value


__all__ = ["StructuredLLM", "TokenBudget", "as_structured_llm", "unwrap_llm"]

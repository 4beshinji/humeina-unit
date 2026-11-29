"""演出（Expression）の port（ADR-0004 §3.4）。

話者・場面・感情の LLM 分析器の契約。既存 ``nlp.scene_analyzer.SceneAnalyzer`` がそのまま満たす。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

from .llm import StructuredLLM


@runtime_checkable
class UtteranceAnalyst(Protocol):
    """選ばれた発話だけを窓分析し、同じ ``index`` の分析結果を返す。"""

    @property
    def llm(self) -> StructuredLLM: ...

    @property
    def fallback_used(self) -> bool: ...

    async def analyze_batch(
        self,
        segments: Sequence[Any],
        known_characters: list[str] | None = None,
        *,
        context: str = "",
    ) -> Sequence[Any]: ...


__all__ = ["UtteranceAnalyst"]

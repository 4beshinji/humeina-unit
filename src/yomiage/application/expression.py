"""演出（Expression）の use case（ADR-0004 §4.4）。

構造分類・根拠のある話者確定（規則）と、``policy`` で範囲を絞った LLM 場面・感情分析を行う。
読み（Pronunciation）は扱わず、読みを確定した ``TextDocument`` を入力に受け取る。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from ..core.text import TextDocument
from ..nlp.classifier import SegmentType
from ..nlp.scene_analyzer import AnalyzedSegment
from ..ports.expression import UtteranceAnalyst
from ..ports.llm import StructuredLLM

if TYPE_CHECKING:
    from ..nlp.classifier import TextClassifier, TextSegment
    from ..nlp.speaker import SpeakerExtractor

ExpressionPolicy = Literal["off", "selective", "full"]
_SELECTIVE_CONTEXT_CHARS = 200


class ExpressionService:
    """分類 → 話者抽出 → 方針に応じた LLM 分析。"""

    def __init__(
        self,
        *,
        classifier: TextClassifier,
        speaker_extractor: SpeakerExtractor,
        analyst: UtteranceAnalyst | None = None,
        policy: ExpressionPolicy = "full",
    ) -> None:
        if policy not in ("off", "selective", "full"):
            raise ValueError(f"unknown expression policy: {policy}")
        self.classifier = classifier
        self.speaker_extractor = speaker_extractor
        self.policy: ExpressionPolicy = policy
        self.analyst = analyst if policy != "off" else None

    @property
    def llm(self) -> StructuredLLM | None:
        return self.analyst.llm if self.analyst is not None else None

    @property
    def fallback_used(self) -> bool:
        return bool(self.analyst is not None and self.analyst.fallback_used)

    async def analyze(
        self,
        document: TextDocument,
        *,
        known_characters: list[str] | None = None,
    ) -> list[AnalyzedSegment]:
        """読み確定済みの文書を発話単位に分け、話者・場面・感情を付ける。"""

        segments = self.classifier.classify(document.text)
        segments = self.speaker_extractor.extract(segments, known_characters)
        for seg in segments:
            if seg.type == SegmentType.SCENE_BREAK:
                continue
            a, b = seg.metadata["normalized_start"], seg.metadata["normalized_end"]
            seg.metadata.update(
                text_content=document.slice(a, b),
                source_ref={
                    "start": document.source_map[a][0],
                    "end": document.source_map[b - 1][1],
                },
            )
        analyzed = [
            AnalyzedSegment.from_segment(seg, speaker=seg.metadata.get("speaker"))
            for seg in segments
        ]
        if self.analyst is None:
            return analyzed
        selected = self._select(segments)
        if not selected:
            return analyzed
        updates = await self.analyst.analyze_batch(selected, known_characters=known_characters)
        by_id = {seg.index: seg for seg in updates}
        return [by_id.get(seg.index, seg) for seg in analyzed]

    def _select(self, segments: list[TextSegment]) -> list[TextSegment]:
        selected = [
            seg
            for seg in segments
            if seg.type != SegmentType.SCENE_BREAK
            and (
                self.policy == "full"
                or (
                    seg.type in {SegmentType.DIALOGUE, SegmentType.THOUGHT}
                    and not seg.metadata.get("speaker")
                )
            )
        ]
        if self.policy == "selective":
            for seg in selected:
                before = (
                    segments[seg.index - 1].text[-_SELECTIVE_CONTEXT_CHARS:] if seg.index else ""
                )
                after = (
                    segments[seg.index + 1].text[:_SELECTIVE_CONTEXT_CHARS]
                    if seg.index + 1 < len(segments)
                    else ""
                )
                seg.metadata["analysis_context"] = before + "\n" + after
        return selected


__all__ = ["ExpressionPolicy", "ExpressionService"]

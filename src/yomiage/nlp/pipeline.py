"""統一 NLP パイプライン.

TextProcessor → TextSplitter → TextClassifier → SpeakerExtractor → SceneAnalyzer
の流れを単一クラスに集約し、reader / api / batch から再利用できるようにする.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ..adapters.persistence.pronunciation import PronunciationDictionary
from ..adapters.pronunciation import (
    ChainedDictionary,
    ExplicitTargetDetector,
    HomographDetector,
    HomographRuleDictionary,
    LatinTargetDetector,
    LLMReadingProposer,
    RareKanjiDetector,
    RubyPropagationDetector,
)
from ..adapters.pronunciation.answer_store import SQLiteAnswerStore
from ..adapters.pronunciation.lexicon import packaged_homographs, packaged_joyo
from ..application.expression import ExpressionService
from ..application.pronunciation import PronunciationService
from ..core.models import PlanWarning
from ..core.text import TextDocument
from ..llm.budgeting import TokenBudget
from ..ports.llm import StructuredLLM
from ..ports.pronunciation import PronunciationContext, ProposalBudget, ReadingProbe
from ..settings import AnalysisSettings, SpeechSettings
from .classifier import SegmentType, TextClassifier
from .scene_analyzer import AnalyzedSegment, SceneAnalyzer
from .speaker import SpeakerExtractor
from .splitter import Chunk, TextSplitter
from .text_processor import TextProcessor

if TYPE_CHECKING:
    from ..llm import LLMBackend
    from ..reader.character_db import CharacterDB


@dataclass
class ChunkAnalysis:
    """1チャンク分の分析結果."""

    chunk: Chunk
    segments: list[AnalyzedSegment]


class PlanAnalysis(list[AnalyzedSegment]):
    """同時実行でも結果と入力文書の対応を失わない解析結果。"""

    def __init__(
        self,
        segments,
        document: TextDocument,
        warnings: tuple[PlanWarning, ...] = (),
    ):
        super().__init__(segments)
        self.document = document
        self.warnings = tuple(warnings)


class NLPAnalyzer:
    """テキスト前処理から話者・シーン・感情分析までの統合パイプライン.

    Usage::

        analyzer = NLPAnalyzer(llm=backend, max_chunk_chars=200)
        results = await analyzer.analyze_text(text, character_db=db)
    """

    def __init__(
        self,
        llm: LLMBackend | None = None,
        max_chunk_chars: int = 200,
        text_processor: TextProcessor | None = None,
        splitter: TextSplitter | None = None,
        classifier: TextClassifier | None = None,
        speaker_extractor: SpeakerExtractor | None = None,
        scene_analyzer: SceneAnalyzer | None = None,
        math_dict_path: Path | None = None,
        analysis_settings: AnalysisSettings | None = None,
        pronunciation: PronunciationService | None = None,
        expression: ExpressionService | None = None,
        speech_settings: SpeechSettings | None = None,
        reading_probes: Mapping[str, ReadingProbe] | None = None,
    ):
        explicit_settings = speech_settings is not None or analysis_settings is not None
        if speech_settings is None:
            # 旧入口: 設定なしで LLM を渡した呼び出しは旧既定（full）として扱う。
            analysis_settings = analysis_settings or AnalysisSettings(
                llm_policy="full" if (llm is not None or scene_analyzer is not None) else "off"
            )
            speech_settings = SpeechSettings.from_analysis(analysis_settings)
        self.speech_settings = speech_settings
        #: 非推奨の互換 view（BND-008 で削除）。新コードは ``speech_settings`` を使う。
        self.settings = analysis_settings or AnalysisSettings.from_speech(speech_settings)
        pronunciation_settings = speech_settings.pronunciation
        expression_settings = speech_settings.expression
        store_dir = pronunciation_settings.resolved_store_dir()
        self._dictionary = PronunciationDictionary(
            pronunciation_settings.dictionaries.common or store_dir / "common.yaml",
            pronunciation_settings.dictionaries.work,
            work_dir=store_dir / "works",
        )
        self._processor = text_processor or TextProcessor(math_dict_path=math_dict_path)
        self._splitter = splitter or TextSplitter(max_chars=max_chunk_chars)
        self._classifier = classifier or TextClassifier(expression_settings.content_kind)
        self._speaker_extractor = speaker_extractor or SpeakerExtractor()
        self._scene_analyzer = None
        if expression_settings.policy != "off":
            self._scene_analyzer = scene_analyzer
            if self._scene_analyzer is None and llm is not None:
                self._scene_analyzer = SceneAnalyzer(llm)
            if self._scene_analyzer is not None and (explicit_settings or scene_analyzer is None):
                # 窓の context は LLM provider の設定が正（ADR-0004 §7.1）。
                self._scene_analyzer.budget = self._scene_analyzer.llm.context_budget(
                    "scene_analysis", max_items=expression_settings.max_items
                )
                self._scene_analyzer.max_requests = expression_settings.max_requests

        mount = None
        if pronunciation_settings.llm != "off":
            mount = llm if llm is not None else getattr(scene_analyzer, "llm", None)
        self._reading_probes = dict(reading_probes or {})
        self.pronunciation = pronunciation or self._default_pronunciation(mount)
        self.expression = expression or ExpressionService(
            classifier=self._classifier,
            speaker_extractor=self._speaker_extractor,
            analyst=self._scene_analyzer,
            policy=expression_settings.policy,
        )
        if expression is not None:
            self._scene_analyzer = expression.analyst

    def _default_pronunciation(self, mount: object | None) -> PronunciationService:
        """``pronunciation.*`` 設定から読み補正を組む。

        読みの LLM 提案は SceneAnalyzer の有無に依存しない。LLM は明示の ``llm``、無ければ
        注入された SceneAnalyzer の LLM を使う。``llm: propose`` で LLM が無ければ、規則だけで
        読みを決め、問い合わせ候補が残ったことを plan warning にする。
        """
        settings = self.speech_settings.pronunciation
        lexicon = packaged_homographs()  # 壊れた同梱資源はここで ReadingResourceError
        detectors = {
            "explicit": ExplicitTargetDetector,
            "latin": LatinTargetDetector,
            "homograph": lambda: HomographDetector(lexicon, kind="homograph"),
            "numeric_unit": lambda: HomographDetector(lexicon, kind="numeric_unit"),
            "rare_kanji": lambda: RareKanjiDetector(packaged_joyo()),
            "ruby": RubyPropagationDetector,
        }
        proposer = LLMReadingProposer(mount) if mount is not None else None
        budget = ProposalBudget(
            (
                proposer.llm.context_budget(proposer.task, max_items=settings.max_items)
                if proposer is not None
                else TokenBudget(max_items=settings.max_items)
            ),
            max_requests=settings.max_requests,
        )
        return PronunciationService(
            processor=self._processor,
            # 同形異音語の確定規則は組み込み辞書として、利用者の辞書の後に適用する。
            dictionary=ChainedDictionary(self._dictionary, HomographRuleDictionary(lexicon)),
            detectors=[detectors[name]() for name in dict.fromkeys(settings.detect)],
            proposer=proposer,
            budget=budget,
            store=SQLiteAnswerStore(settings.resolved_store_dir() / "answers.sqlite3"),
            apply_unconfirmed=settings.apply_unconfirmed,
            proposer_expected=settings.llm != "off",
            max_targets=settings.max_targets,
            ruby_readings=RubyPropagationDetector.ruby_readings,
            probes=self._reading_probes,
            probe_policy=settings.probe,
        )

    @property
    def scene_analyzer(self) -> SceneAnalyzer | None:
        """使用している SceneAnalyzer を返す."""
        return self._scene_analyzer

    @property
    def llm(self) -> StructuredLLM | None:
        """解析に使う LLM Mount（演出、無ければ読み補正の LLM）。未装備なら ``None``."""
        if self.expression.llm is not None:
            return self.expression.llm
        mount = getattr(self.pronunciation.proposer, "llm", None)
        return mount if isinstance(mount, StructuredLLM) else None

    @classmethod
    def rule_based(
        cls,
        max_chunk_chars: int = 200,
        text_processor: TextProcessor | None = None,
        splitter: TextSplitter | None = None,
        classifier: TextClassifier | None = None,
        speaker_extractor: SpeakerExtractor | None = None,
    ) -> "NLPAnalyzer":
        """LLMなしのルールベースパイプラインを作成."""
        return cls(
            llm=None,
            max_chunk_chars=max_chunk_chars,
            text_processor=text_processor,
            splitter=splitter,
            classifier=classifier,
            speaker_extractor=speaker_extractor,
        )

    def preprocess(self, text: str) -> str:
        """テキスト前処理（正規化、HTMLクリーンアップ）."""
        return self._processor.process(text)

    def split(self, text: str) -> list[Chunk]:
        """テキストをチャンクに分割."""
        return self._splitter.split(self._processor.process(text))

    def classify(self, text: str) -> list[AnalyzedSegment]:
        """ルールベース分類 + 話者抽出のみ（LLM不要）."""
        segments = self._classifier.classify(text)
        segments = self._speaker_extractor.extract(segments)
        return [
            AnalyzedSegment.from_segment(
                seg,
                speaker=seg.metadata.get("speaker"),
            )
            for seg in segments
        ]

    async def analyze_chunk(
        self,
        chunk: Chunk,
        *,
        known_characters: list[str] | None = None,
        character_db: CharacterDB | None = None,
    ) -> list[AnalyzedSegment]:
        """単一チャンクを完全分析.

        Args:
            chunk: 分析対象チャンク
            known_characters: 既知キャラクター名リスト
            character_db: 新キャラ検出時に更新する CharacterDB
        """
        return await self.analyze_for_plan(
            chunk.text,
            known_characters=known_characters,
            character_db=character_db,
        )

    async def analyze_text(
        self,
        text: str,
        *,
        known_characters: list[str] | None = None,
        character_db: CharacterDB | None = None,
    ) -> list[ChunkAnalysis]:
        """テキスト全体を前処理・分割・分析.

        Returns:
            チャンクごとの分析結果リスト
        """
        analyzed = await self.analyze_for_plan(
            text,
            known_characters=known_characters,
            character_db=character_db,
        )
        results: list[ChunkAnalysis] = []
        for seg in analyzed:
            if seg.type == SegmentType.SCENE_BREAK:
                continue
            # 分類と話者は全文構造から確定済み。後段分割で再分類しない。
            for chunk in self._splitter.split(seg.text):
                chunk.index = len(results)
                results.append(ChunkAnalysis(chunk, [replace(seg, text=chunk.text)]))
        return results

    async def analyze_for_plan(
        self,
        text: str,
        *,
        known_characters: list[str] | None = None,
        character_db: CharacterDB | None = None,
        pronunciation_context: PronunciationContext | None = None,
    ) -> list[AnalyzedSegment]:
        """原文・辞書・構造を先に確定し、方針に応じて必要な対象だけを窓分析する。

        TTS文字数分割はこの後で行う。本文照合や再分類で話者境界を復元しない。
        """

        if not isinstance(text, (str, TextDocument)):
            raise TypeError("text must be a string or TextDocument")
        resolved = await self.pronunciation.resolve(text, pronunciation_context)
        document = resolved.document
        if not document.text:
            return PlanAnalysis([], document, resolved.warnings)
        analyzed = await self.expression.analyze(document, known_characters=known_characters)
        if character_db is not None:
            self._update_character_db(character_db, analyzed)
        return PlanAnalysis(analyzed, document, resolved.warnings)

    # Descriptive aliases keep the migration boundary discoverable to callers that do not know
    # whether the input is a Reader chunk stream or a plan-level analysis.
    analyze_unsplit = analyze_for_plan
    analyze_plan = analyze_for_plan

    @staticmethod
    def _update_character_db(
        character_db: CharacterDB,
        analyzed: list[AnalyzedSegment],
    ) -> None:
        """分析結果から新キャラクターを CharacterDB に反映."""
        for seg in analyzed:
            if seg.new_character:
                character_db.get_or_create(
                    seg.new_character.get("name", ""),
                    profile_hint=seg.new_character,
                )
            if seg.speaker:
                character_db.get_or_create(seg.speaker)

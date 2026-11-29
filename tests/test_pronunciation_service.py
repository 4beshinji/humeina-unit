"""読み補正（Pronunciation）の分離（ADR-0004 / BND-003）の契約テスト。"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from yomiage.adapters.pronunciation import LatinTargetDetector, LLMReadingProposer
from yomiage.application.expression import ExpressionService
from yomiage.application.planning import UtterancePlanner
from yomiage.application.pronunciation import (
    READING_PROPOSAL_INCOMPLETE,
    PronunciationService,
    romanize_texts,
)
from yomiage.core.pronunciation import ReadingAnswer, ReadingTarget, TargetReason
from yomiage.core.text import TextDocument
from yomiage.llm.budgeting import TokenBudget
from yomiage.nlp.classifier import TextClassifier
from yomiage.nlp.pipeline import NLPAnalyzer
from yomiage.nlp.speaker import SpeakerExtractor
from yomiage.ports.pronunciation import ProposalBudget
from yomiage.settings import AnalysisSettings


class TaskRecorder:
    """task ごとの要求を記録し、読み提案には各 ID の範囲どおりに答える backend。"""

    def __init__(self, readings: dict[str, str] | None = None, fail_calls: set[int] = set()):
        self.readings = readings or {}
        self.fail_calls = fail_calls
        self.calls: list[tuple[str, str]] = []

    async def generate_json(self, prompt, **kwargs):
        task = kwargs.get("task")
        self.calls.append((task, prompt))
        if len(self.calls) in self.fail_calls:
            raise RuntimeError("provider down")
        if task != "reading_proposal":
            return []
        rows = []
        for line in prompt.splitlines():
            if not line.startswith('{"id"'):
                continue
            item = json.loads(line)
            surface = item["surface"]
            row = {"id": item["id"], "start": item["start"], "end": item["end"]}
            if surface in self.readings:
                row.update(status="resolved", reading=self.readings[surface])
            else:
                row.update(status="deferred")
            rows.append(row)
        return rows

    def tasks(self) -> list[str]:
        return [task for task, _ in self.calls]


def _expression_off() -> ExpressionService:
    return ExpressionService(
        classifier=TextClassifier("plain"), speaker_extractor=SpeakerExtractor(), policy="off"
    )


async def test_expression_off_still_runs_reading_proposals_only():
    """受入: 演出を off にした内部設定でも読み提案だけが呼ばれる。"""

    backend = TaskRecorder({"OpenAI": "オープンエーアイ"})
    settings = AnalysisSettings(llm_policy="full", suggest_readings=True, content_kind="plain")
    analyzer = NLPAnalyzer(llm=backend, analysis_settings=settings, expression=_expression_off())
    assert analyzer.scene_analyzer is None
    plan = await UtterancePlanner(analyzer).from_text("OpenAIの話。")
    assert backend.tasks() == ["reading_proposal"]
    assert plan.utterances[0].synthesis_text == "オープンエーアイの話。"


async def test_reading_proposals_do_not_depend_on_scene_analyzer_existence():
    backend = TaskRecorder({"小鳥遊": "たかなし"})
    document = replace(TextDocument.plain("小鳥遊さん"), reading_targets=((0, 3),))
    full = NLPAnalyzer(llm=backend, analysis_settings=AnalysisSettings(content_kind="plain"))
    assert full.scene_analyzer is not None
    plan = await UtterancePlanner(full).from_text(document)
    assert backend.tasks()[0] == "reading_proposal" and "scene_analysis" in backend.tasks()
    assert plan.utterances[0].synthesis_text == "たかなしさん"


async def test_off_policy_never_proposes():
    backend = TaskRecorder({"小鳥遊": "たかなし"})
    document = replace(TextDocument.plain("小鳥遊さん"), reading_targets=((0, 3),))
    analyzer = NLPAnalyzer(llm=backend, analysis_settings=AnalysisSettings(llm_policy="off"))
    assert analyzer.llm is None
    await UtterancePlanner(analyzer).from_text(document)
    assert backend.calls == []


async def test_same_surface_latin_terms_are_asked_once_and_applied_everywhere():
    backend = TaskRecorder({"OpenAI": "オープンエーアイ"})
    document = TextDocument.plain("OpenAIとOpenAI")
    service = PronunciationService(
        processor=_Identity(),
        dictionary=_Identity(),
        detectors=[LatinTargetDetector()],
        proposer=LLMReadingProposer(backend),
    )
    result = await service.resolve(document)
    assert len(backend.calls) == 1
    assert backend.calls[0][1].count('"surface": "OpenAI"') == 1
    assert [r.reading for r in result.document.readings] == ["オープンエーアイ"] * 2
    assert result.warnings == ()


async def test_failed_window_does_not_stop_the_rest_and_is_reported():
    """失敗系: 途中の窓が失敗しても残りを処理し、未解決が plan warning に載る。"""

    backend = TaskRecorder({"甲": "こう", "乙": "おつ"}, fail_calls={1})
    document = replace(TextDocument.plain("甲と乙"), reading_targets=((0, 1), (2, 3)))
    settings = AnalysisSettings(llm_policy="full", content_kind="plain", max_items=1)
    analyzer = NLPAnalyzer(llm=backend, analysis_settings=settings, expression=_expression_off())
    plan = await UtterancePlanner(analyzer).from_text(document)
    assert backend.tasks() == ["reading_proposal", "reading_proposal"]
    assert [r.surface for r in plan.source_documents[0].readings] == ["乙"]
    warning = next(w for w in plan.warnings if w.code == READING_PROPOSAL_INCOMPLETE)
    assert "1 reading target" in warning.message
    assert "甲" not in warning.message


async def test_requests_beyond_budget_are_unresolved_not_silently_dropped():
    backend = TaskRecorder({"甲": "こう", "乙": "おつ"})
    document = replace(TextDocument.plain("甲と乙"), reading_targets=((0, 1), (2, 3)))
    service = PronunciationService(
        processor=_Identity(),
        dictionary=_Identity(),
        detectors=[_Explicit()],
        proposer=LLMReadingProposer(backend),
        budget=ProposalBudget(TokenBudget(max_items=1), max_requests=1),
    )
    result = await service.resolve(document)
    assert len(backend.calls) == 1
    assert [w.code for w in result.warnings] == [READING_PROPOSAL_INCOMPLETE]


@pytest.mark.parametrize(
    "rows",
    [
        # ID の重複
        [
            {"id": 0, "start": 0, "end": 3, "status": "resolved", "reading": "たかなし"},
            {"id": 0, "start": 0, "end": 3, "status": "resolved", "reading": "ことり"},
        ],
        # 範囲の不一致
        [{"id": 0, "start": 0, "end": 2, "status": "resolved", "reading": "たかなし"}],
        # かな以外
        [{"id": 0, "start": 0, "end": 3, "status": "resolved", "reading": "taka<nashi>"}],
        # 存在しない ID
        [{"id": 9, "start": 0, "end": 3, "status": "resolved", "reading": "たかなし"}],
    ],
)
async def test_invalid_llm_rows_are_not_adopted(rows):
    class Backend:
        async def generate_json(self, prompt, **kwargs):
            return rows

    proposer = LLMReadingProposer(Backend())
    target = ReadingTarget.at("小鳥遊", 0, 3, (TargetReason.EXPLICIT,))
    outcome = await proposer.propose(
        TextDocument.plain("小鳥遊"), [target], budget=ProposalBudget()
    )
    assert outcome.answers == ()
    assert outcome.unresolved == (target.key,)


async def test_homograph_candidates_restrict_the_reading():
    class Backend:
        async def generate_json(self, prompt, **kwargs):
            return [{"id": 0, "start": 0, "end": 2, "status": "resolved", "reading": "いちじつ"}]

    target = ReadingTarget.at(
        "一日", 0, 2, (TargetReason.HOMOGRAPH,), candidates=("ついたち", "いちにち")
    )
    outcome = await LLMReadingProposer(Backend()).propose(
        TextDocument.plain("一日"), [target], budget=ProposalBudget()
    )
    assert outcome.answers == ()


async def test_deferred_answer_is_recorded_but_not_applied():
    backend = TaskRecorder({})
    document = replace(TextDocument.plain("謎語"), reading_targets=((0, 2),))
    service = PronunciationService(
        processor=_Identity(),
        dictionary=_Identity(),
        detectors=[_Explicit()],
        proposer=LLMReadingProposer(backend),
    )
    result = await service.resolve(document)
    assert result.document.readings == () and result.warnings == ()


def test_target_scope_and_reuse_key_follow_reasons():
    original = "四月一日と一日中"
    first = ReadingTarget.at(original, 2, 4, (TargetReason.HOMOGRAPH,))
    second = ReadingTarget.at(original, 5, 7, (TargetReason.HOMOGRAPH,))
    assert first.scope == "occurrence" and first.before == "四月"
    assert first.key != second.key
    latin_a = ReadingTarget.at("AIとAI", 0, 2, (TargetReason.LATIN,))
    latin_b = ReadingTarget.at("AIとAI", 3, 5, (TargetReason.LATIN,))
    assert latin_a.scope == "surface" and latin_a.key == latin_b.key
    merged = latin_a.merged(ReadingTarget.at("AIとAI", 0, 2, (TargetReason.EXPLICIT,)))
    assert merged.scope == "occurrence" and merged.reasons == {
        TargetReason.LATIN,
        TargetReason.EXPLICIT,
    }


def test_answer_status_rules():
    with pytest.raises(ValueError):
        ReadingAnswer("k", "resolved")
    with pytest.raises(ValueError):
        ReadingAnswer("k", "deferred", "よみ")
    with pytest.raises(ValueError):
        ReadingAnswer("k", "keep_engine")  # type: ignore[arg-type]


async def test_romanize_texts_deduplicates_and_reuses_memo():
    class Backend:
        def __init__(self):
            self.prompts = []

        async def generate_json(self, prompt, **kwargs):
            self.prompts.append((prompt, kwargs["task"]))
            return [{"id": 0, "reading": "オープンエーアイ"}]

    backend, memo = Backend(), {}
    converted = await romanize_texts(backend, ["OpenAIを使う。", "OpenAIと連携。"], memo=memo)
    assert converted == ["オープンエーアイを使う。", "オープンエーアイと連携。"]
    assert await romanize_texts(backend, ["OpenAIだけ"], memo=memo) == ["オープンエーアイだけ"]
    assert len(backend.prompts) == 1 and backend.prompts[0][1] == "reading_proposal"


async def test_romanize_texts_without_llm_keeps_unknown_terms():
    assert await romanize_texts(None, ["Zyxwvの件"]) == ["Zyxwvの件"]


class _Identity:
    def process_document(self, text):
        return text if isinstance(text, TextDocument) else TextDocument.plain(text)

    def apply(self, document, *, work_key=None):
        return document


class _Explicit:
    reason = TargetReason.EXPLICIT

    def detect(self, document):
        return [
            ReadingTarget.at(document.original, a, b, (self.reason,))
            for a, b in document.reading_targets
        ]

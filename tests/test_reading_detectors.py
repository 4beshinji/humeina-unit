"""同形異音語・数字単位・難読漢字・ルビ伝播の検出器と同梱資源（ADR-0004 / BND-004）。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from yomiage.adapters.pronunciation.answer_store import SQLiteAnswerStore
from yomiage.adapters.pronunciation.lexicon import (
    ReadingResourceError,
    packaged_homographs,
    packaged_joyo,
    parse_homographs,
    parse_joyo,
)
from yomiage.application.pronunciation import READING_TARGETS_TRUNCATED
from yomiage.core.pronunciation import TargetReason
from yomiage.core.text import TextDocument
from yomiage.nlp.pipeline import NLPAnalyzer
from yomiage.nlp.text_processor import extract_html_document
from yomiage.ports.pronunciation import PronunciationContext
from yomiage.settings import SpeechSettings

CASES = json.loads(
    (Path(__file__).parent / "fixtures/pronunciation/detection.json").read_text(encoding="utf-8")
)


class Recorder:
    def __init__(self, readings: dict[str, str] | None = None):
        self.readings = readings or {}
        self.surfaces: list[list[str]] = []

    async def generate_json(self, prompt, **kwargs):
        rows, asked = [], []
        for line in prompt.splitlines():
            if line.startswith('{"id"'):
                item = json.loads(line)
                asked.append(item["surface"])
                row = {"id": item["id"], "start": item["start"], "end": item["end"]}
                reading = self.readings.get(item["surface"])
                row.update(status="resolved", reading=reading) if reading else row.update(
                    status="deferred"
                )
                rows.append(row)
        self.surfaces.append(asked)
        return rows


def _speech(tmp_path=None, **pronunciation) -> SpeechSettings:
    values = {"llm": "propose", **pronunciation}
    if tmp_path is not None:
        values["store_dir"] = str(tmp_path / "pron")
    return SpeechSettings.model_validate(
        {"pronunciation": values, "expression": {"policy": "off", "content_kind": "plain"}}
    )


def _document(case) -> TextDocument:
    if "html" in case:
        return extract_html_document(case["html"])
    return TextDocument.plain(case["text"])


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_detection_fixture_is_stable(case):
    """受入: fixture で検出件数・理由が固定される（確定規則で決まる箇所は target にしない）。"""

    service = NLPAnalyzer(speech_settings=_speech()).pronunciation
    document = service.dictionary.apply(service.processor.process_document(_document(case)))
    targets = [
        [t.surface, sorted(str(r) for r in t.reasons)]
        for t in sorted(service.targets(document), key=lambda t: t.start)
    ]
    assert targets == case["targets"]
    readings = [[r.surface, r.reading] for r in document.readings if r.origin != "explicit"]
    for expected in case["readings"]:
        assert expected in readings


async def test_rare_kanji_is_not_asked_without_a_probe_and_homograph_candidates_apply():
    """受入: probe の無い実行で rare_kanji は問い合わせ対象にならず、候補外の読みは採用しない。"""

    backend = Recorder({"博士": "はくし", "今日": "けふ"})  # けふ は候補外
    analyzer = NLPAnalyzer(llm=backend, speech_settings=_speech())
    # 「今日来た」の今日は後ろが漢字なので複合語として扱われる。「今日も」は対象。
    result = await analyzer.pronunciation.resolve("彼は呟いた。博士は今日も来た。")
    assert backend.surfaces == [["博士", "今日"]]
    assert [(r.surface, r.reading) for r in result.document.readings] == [("博士", "はくし")]


async def test_surface_scoped_targets_are_asked_once_when_a_probe_exists():
    backend = Recorder()
    analyzer = NLPAnalyzer(llm=backend, speech_settings=_speech())
    analyzer.pronunciation.probe_available = True
    await analyzer.pronunciation.resolve("彼は呟いた。また呟いた。博士と博士。")
    (asked,) = backend.surfaces
    assert asked.count("呟") == 1  # surface scope は表層で 1 回
    assert asked.count("博士") == 2  # 同形異音語は出現ごと（前後文脈が違う）


async def test_target_limit_keeps_priority_and_reports_truncation():
    backend = Recorder()
    analyzer = NLPAnalyzer(llm=backend, speech_settings=_speech(max_targets=2))
    text = "OpenAIとGoogleの博士が今日も来た。"
    start = text.index("来")
    document = replace(TextDocument.plain(text), reading_targets=((start, start + 1),))
    result = await analyzer.pronunciation.resolve(document)
    # explicit > homograph > latin の順で 2 件だけ問い合わせる。
    assert backend.surfaces == [["来", "博士"]]
    assert [w.code for w in result.warnings] == [READING_TARGETS_TRUNCATED]
    assert "3 reading target" in result.warnings[0].message


async def test_ruby_propagation_is_recorded_for_review_and_not_applied(tmp_path):
    backend = Recorder({"小鳥遊": "ことりあそび"})
    analyzer = NLPAnalyzer(llm=backend, speech_settings=_speech(tmp_path))
    document = extract_html_document("<ruby>小鳥遊<rt>たかなし</rt></ruby>さんと小鳥遊くん")
    context = PronunciationContext(work_key="work_r")
    result = await analyzer.pronunciation.resolve(document, context)
    assert backend.surfaces == []  # ルビの伝播は LLM に聞かない
    assert [r.reading for r in result.document.readings] == ["たかなし"]  # 2 つ目は未適用
    store = SQLiteAnswerStore(tmp_path / "pron" / "answers.sqlite3")
    (row,) = store.answers("work_r")
    assert row.proposer["kind"] == "ruby" and row.reading == "たかなし"
    again = await analyzer.pronunciation.resolve(document, context)
    assert store.answers("work_r")[0].occurrences == 1  # 再実行で二重に記録しない
    assert len(again.document.readings) == 1
    store.decide("work_r", [row.target_key], "accepted")
    accepted = await analyzer.pronunciation.resolve(document, context)
    assert [r.reading for r in accepted.document.readings] == ["たかなし", "たかなし"]


def test_packaged_resources_are_valid():
    joyo = packaged_joyo()
    assert len(joyo) == 2136 + 4  # 告示の 2,136 字と通用字形 4 字
    assert {"𠮟", "叱", "塡", "填"} <= joyo and not {"勺", "匁", "脹", "銑", "錘"} & joyo
    lexicon = packaged_homographs()
    kinds = {entry.kind for entry in lexicon.entries}
    assert kinds == {"homograph", "numeric_unit"}
    one_day = next(entry for entry in lexicon.entries if entry.surface == "一日")
    assert one_day.rules and one_day.rules[0].reading == "ついたち"


@pytest.mark.parametrize(
    "text",
    [
        "{not yaml",
        "schema_version: 2\nentries: []\n",
        "schema_version: 1\nentries: []\n",
        "schema_version: 1\nentries:\n- {surface: 今日, kind: homograph, candidates: [きょう]}\n",
        "schema_version: 1\nentries:\n- {surface: 今日, kind: other, candidates: [a, b]}\n",
        "schema_version: 1\nentries:\n- {surface: 今日, kind: homograph, "
        "candidates: [きょう, こんにち], rules: [{reading: きょう, before: '('}]}\n",
    ],
)
def test_broken_homograph_resource_fails_loudly(text):
    """失敗系: 壊れた homographs.yaml は明確なエラー（黙って空リストにしない）。"""

    with pytest.raises(ReadingResourceError):
        parse_homographs(text)


def test_broken_packaged_resource_stops_analyzer_construction(monkeypatch):
    from yomiage.adapters.pronunciation import lexicon

    lexicon.packaged_homographs.cache_clear()
    monkeypatch.setattr(lexicon, "packaged_config_text", lambda name: "schema_version: 9\n")
    try:
        with pytest.raises(ReadingResourceError, match="schema_version"):
            NLPAnalyzer(speech_settings=_speech())
    finally:
        lexicon.packaged_homographs.cache_clear()


def test_broken_joyo_resource_fails_loudly():
    with pytest.raises(ReadingResourceError, match="2136"):
        parse_joyo("亜\n哀\n")
    assert TargetReason.RUBY.value == "ruby"

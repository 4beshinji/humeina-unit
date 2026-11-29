"""実 VOICEVOX でのエンジンの読みの probe・照合・辞書同期（ADR-0004 §6 / BND-006）。

VOICEVOX が起動していなければ skip する。辞書同期のテストは自分が登録した語だけを消し、
エンジンのユーザー辞書を元の状態に戻す。
"""

from __future__ import annotations

import pytest

from yomiage.adapters.pronunciation.voicevox_probe import (
    ProbeCache,
    VoicevoxDictionary,
    VoicevoxReadingProbe,
    voicevox_client,
)
from yomiage.application.engine_dictionary import DesiredWord, apply_sync, plan_sync
from yomiage.application.speech_text import render_speech_text
from yomiage.application.synthesis import SynthesisRequest, SynthesisService
from yomiage.bootstrap import create_tts_provider
from yomiage.core.text import ReadingSpan, TextDocument
from yomiage.ports.pronunciation import PronunciationContext
from yomiage.settings import SpeechSettings

pytestmark = [pytest.mark.e2e]


@pytest.mark.asyncio
async def test_voicevox_probe_and_synthesis_match(config, require_voicevox, tmp_path):
    from yomiage.adapters.tts import LegacyTTSProviderAdapter
    from yomiage.nlp.pipeline import NLPAnalyzer

    probe = VoicevoxReadingProbe(voicevox_client(config), ProbeCache(tmp_path / "p.sqlite3"))
    text = "午後、市場へ行き、博士と会った。彼は小さく呟いた。"
    spans = [(text.index(s), text.index(s) + len(s)) for s in ("市場", "博士", "呟")]
    readings = await probe.readings(text, spans)
    assert [readings[span] for span in spans] == ["シジョオ", "ハカセ", "ツブヤ"]

    # 分析（batch）で probe した cache を、合成時の照合が引く。
    speech = SpeechSettings.model_validate(
        {
            "pronunciation": {"store_dir": str(tmp_path / "pron")},
            "expression": {"policy": "off", "content_kind": "plain"},
        }
    )
    analyzer = NLPAnalyzer(speech_settings=speech, reading_probes={"voicevox": probe})
    context = PronunciationContext(work_key="e2e", provider="voicevox", mode="batch")
    await analyzer.pronunciation.resolve(text, context)
    document = TextDocument.plain(
        text,
        (
            ReadingSpan(spans[0][0], spans[0][1], "市場", "いちば", "llm"),
            ReadingSpan(spans[1][0], spans[1][1], "博士", "はかせ", "llm"),
        ),
    )
    provider = LegacyTTSProviderAdapter(create_tts_provider(config, "voicevox"), name="voicevox")
    service = SynthesisService({"voicevox": provider}, reading_probes={"voicevox": probe})
    try:
        result = await service.synthesize(
            SynthesisRequest(text=render_speech_text(document), speech=document)
        )
    finally:
        await service.close()
    assert result.audio_data
    assert result.metadata["reading_match"] == {"kept": 1, "substituted": 1}


@pytest.mark.asyncio
async def test_voicevox_dictionary_sync_round_trip(config, require_voicevox, tmp_path):
    dictionary = VoicevoxDictionary(voicevox_client(config))
    before = {word.word_id for word in await dictionary.words()}
    word = DesiredWord("小鳥遊", "タカナシ")
    state = await apply_sync(dictionary, plan_sync([word], {}, {}), {})
    try:
        engine = {w.word_id: w.pronunciation for w in await dictionary.words()}
        assert engine[state["小鳥遊"]["id"]] == "タカナシ"
        assert before <= set(engine)
        probe = VoicevoxReadingProbe(voicevox_client(config), ProbeCache(tmp_path / "p.sqlite3"))
        reading = await probe.readings("小鳥遊さんが来た。", [(0, 3)], cached_only=False)
        assert reading[(0, 3)] == "タカナシ"
    finally:
        engine = {w.word_id: w.pronunciation for w in await dictionary.words()}
        state = await apply_sync(dictionary, plan_sync([], state, engine), state)
    assert state == {}
    assert {word.word_id for word in await dictionary.words()} == before

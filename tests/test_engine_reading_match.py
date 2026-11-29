"""エンジンの読みの probe・合成時の照合・辞書同期（ADR-0004 §4.3 / §6 / BND-006）。"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from yomiage.adapters.persistence.pronunciation import DictionaryEntry, PronunciationDictionary
from yomiage.adapters.pronunciation.answer_store import SQLiteAnswerStore
from yomiage.adapters.pronunciation.voicevox_probe import (
    ProbeCache,
    VoicevoxClient,
    VoicevoxReadingProbe,
)
from yomiage.application.engine_dictionary import (
    DesiredWord,
    apply_sync,
    desired_words,
    katakana,
    plan_sync,
)
from yomiage.application.pronunciation import READING_PROBE_FAILED
from yomiage.application.speech_text import render_keeping
from yomiage.application.synthesis import SynthesisRequest, SynthesisService
from yomiage.cli import app
from yomiage.core.pronunciation import TargetReason, kana_key, sentence_bounds
from yomiage.core.text import ReadingSpan, TextDocument
from yomiage.nlp.pipeline import NLPAnalyzer
from yomiage.nlp.text_processor import extract_html_document
from yomiage.ports.pronunciation import EngineWord, ProbeError, PronunciationContext
from yomiage.settings import SpeechSettings

from .test_synthesis_service import FakeProvider

BATCH = PronunciationContext(work_key="w", provider="voicevox", mode="batch")


class FakeProbe:
    """表層 → エンジンの読み。``fail`` なら ProbeError。呼び出しを記録する。"""

    provider = "voicevox"

    def __init__(self, engine: dict[str, str] | None = None, *, fail: bool = False):
        self.engine = engine or {}
        self.fail = fail
        self.calls: list[tuple[bool, list[str]]] = []

    async def readings(self, text, spans, *, cached_only=False):
        self.calls.append((cached_only, [text[s:e] for s, e in spans]))
        if self.fail:
            raise ProbeError("engine is down")
        return {(s, e): self.engine.get(text[s:e]) for s, e in spans}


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


def _analyzer(tmp_path, probe, *, llm=None, probe_policy="batch") -> NLPAnalyzer:
    speech = SpeechSettings.model_validate(
        {
            "pronunciation": {
                "llm": "propose",
                "probe": probe_policy,
                "store_dir": str(tmp_path / "pron"),
            },
            "expression": {"policy": "off", "content_kind": "plain"},
        }
    )
    return NLPAnalyzer(
        llm=llm or Recorder(), speech_settings=speech, reading_probes={"voicevox": probe}
    )


# --- 正規化と文の区切り -----------------------------------------------------------------


def test_kana_key_absorbs_engine_spelling():
    assert kana_key("はなぢ") == kana_key("ハナジ")
    assert kana_key("みかづき") == kana_key("ミカズキ")
    assert kana_key("ヴァイオリン") == kana_key("バイオリン")
    assert kana_key("じょうず") == kana_key("ジョオズ")
    assert kana_key("いちば") != kana_key("シジョオ")


def test_sentence_bounds_split_on_quotes():
    text = "助手に「夕方まで降る」と言った。"
    start = text.index("夕方")
    assert text[slice(*sentence_bounds(text, start, start + 2))] == "夕方まで降る"


# --- 分析時の probe ---------------------------------------------------------------------


async def test_probe_attaches_engine_readings_and_asks_rare_kanji(tmp_path):
    probe = FakeProbe({"博士": "ハカセ", "呟": "ツブヤ"})
    backend = Recorder()
    analyzer = _analyzer(tmp_path, probe, llm=backend)
    result = await analyzer.pronunciation.resolve("彼は呟いた。博士も来た。", BATCH)
    assert probe.calls and probe.calls[0][0] is False
    assert set(backend.surfaces[0]) == {"呟", "博士"}  # probe がある実行では難読漢字も聞く
    engine = {t.surface: t.engine_reading for t in result.targets}
    assert engine == {"呟": "ツブヤ", "博士": "ハカセ"}


async def test_probe_is_not_used_for_interactive_runs_unless_always(tmp_path):
    probe = FakeProbe({"博士": "ハカセ"})
    interactive = PronunciationContext(work_key="w", provider="voicevox", mode="interactive")
    await _analyzer(tmp_path, probe).pronunciation.resolve("博士も来た。", interactive)
    assert probe.calls == []
    always = _analyzer(tmp_path, probe, probe_policy="always").pronunciation
    await always.resolve("博士も来た。", interactive)
    assert len(probe.calls) == 1
    off = _analyzer(tmp_path, probe, probe_policy="off").pronunciation
    await off.resolve("博士も来た。", BATCH)
    assert len(probe.calls) == 1


async def test_ruby_recurrence_is_dropped_when_the_engine_reads_it_right(tmp_path):
    html = "<ruby>小鳥遊<rt>たかなし</rt></ruby>さんと小鳥遊くん"
    right = _analyzer(tmp_path / "a", FakeProbe({"小鳥遊": "タカナシ"}))
    result = await right.pronunciation.resolve(extract_html_document(html), BATCH)
    assert result.targets == ()
    assert SQLiteAnswerStore(tmp_path / "a" / "pron" / "answers.sqlite3").answers("w") == []

    wrong = _analyzer(tmp_path / "b", FakeProbe({"小鳥遊": "コトリアソビ"}))
    result = await wrong.pronunciation.resolve(extract_html_document(html), BATCH)
    (target,) = result.targets
    assert target.reasons == {TargetReason.RUBY, TargetReason.ENGINE_MISMATCH}
    assert target.engine_reading == "コトリアソビ"
    (row,) = SQLiteAnswerStore(tmp_path / "b" / "pron" / "answers.sqlite3").answers("w")
    assert row.proposer["kind"] == "ruby"  # 食い違っても LLM には聞かず確認対象にする


async def test_probe_failure_warns_and_falls_back_to_rules(tmp_path):
    """失敗系: probe が失敗しても読み解決は完了し、難読漢字は probe 無しと同じく聞かない。"""

    backend = Recorder({"博士": "はかせ"})
    analyzer = _analyzer(tmp_path, FakeProbe(fail=True), llm=backend)
    result = await analyzer.pronunciation.resolve("彼は呟いた。博士も来た。", BATCH)
    assert backend.surfaces == [["博士"]]
    assert [w.code for w in result.warnings] == [READING_PROBE_FAILED]
    assert [(r.surface, r.reading) for r in result.document.readings] == [("博士", "はかせ")]


# --- 合成時の照合 -----------------------------------------------------------------------


def _document(*readings: tuple[str, str, str]) -> TextDocument:
    text = "午後、市場へ行き、博士と会った。"
    spans = tuple(
        ReadingSpan(text.index(s), text.index(s) + len(s), s, reading, origin)
        for s, reading, origin in readings
    )
    return TextDocument.plain(text, spans)


def _request(document: TextDocument) -> SynthesisRequest:
    from yomiage.application.speech_text import render_speech_text

    return SynthesisRequest(text=render_speech_text(document), speech=document)


async def test_matching_llm_reading_is_not_substituted_and_mismatch_is():
    """受入: エンジンの読みと一致する LLM 回答は置換せず、食い違う回答は置換する。"""

    probe = FakeProbe({"市場": "シジョオ", "博士": "ハカセ"})
    provider = FakeProvider("voicevox")
    service = SynthesisService({"voicevox": provider}, reading_probes={"voicevox": probe})
    document = _document(("市場", "いちば", "llm"), ("博士", "はかせ", "llm"))
    result = await service.synthesize(_request(document))
    assert provider.calls[0].text == "午後、いちばへ行き、博士と会った。"
    assert result.metadata["reading_match"] == {"kept": 1, "substituted": 1}
    assert probe.calls == [(True, ["市場", "博士"])]  # 合成時は cache だけを引く


async def test_explicit_and_ruby_readings_are_always_substituted():
    probe = FakeProbe({"博士": "ハカセ"})
    provider = FakeProvider("voicevox")
    service = SynthesisService({"voicevox": provider}, reading_probes={"voicevox": probe})
    await service.synthesize(_request(_document(("博士", "はかせ", "ruby"))))
    assert provider.calls[0].text == "午後、市場へ行き、はかせと会った。"
    assert probe.calls == []


async def test_fallback_provider_redoes_the_match():
    """受入: fallback provider ではその provider について照合をやり直す。"""

    primary = FakeProvider("voicevox", failures=1)
    fallback = FakeProvider("voicepeak")
    service = SynthesisService(
        {"voicevox": primary, "voicepeak": fallback},
        primary="voicevox",
        fallback="voicepeak",
        reading_probes={"voicevox": FakeProbe({"博士": "ハカセ"})},
    )
    result = await service.synthesize(_request(_document(("博士", "はかせ", "llm"))))
    assert primary.calls[0].text == "午後、市場へ行き、博士と会った。"
    assert fallback.calls[0].text == "午後、市場へ行き、はかせと会った。"  # probe の無い provider
    assert result.provider == "voicepeak" and "reading_match" not in result.metadata


async def test_probe_failure_at_synthesis_substitutes_and_succeeds():
    """失敗系: probe 失敗時は置換ありで合成が成功する。"""

    provider = FakeProvider("voicevox")
    service = SynthesisService(
        {"voicevox": provider}, reading_probes={"voicevox": FakeProbe(fail=True)}
    )
    result = await service.synthesize(_request(_document(("博士", "はかせ", "llm"))))
    assert provider.calls[0].text == "午後、市場へ行き、はかせと会った。"
    assert result.metadata["reading_match"]["probe_error"] is True


async def test_segmentwise_math_mismatch_falls_back_to_kana_substitution():
    """失敗系: 区間ごとの数式処理が全体の処理と一致しない発話は KANA_SUBSTITUTION になる。"""

    text = "式\\(市場 \\times 2\\)を見る。"
    document = TextDocument.plain(text, (ReadingSpan(3, 5, "市場", "いちば", "llm"),))
    assert render_keeping(document, document.readings) is None
    provider = FakeProvider("voicevox")
    service = SynthesisService(
        {"voicevox": provider}, reading_probes={"voicevox": FakeProbe({"市場": "イチバ"})}
    )
    result = await service.synthesize(_request(document))
    assert "いちば" in provider.calls[0].text
    assert result.metadata["reading_match"]["fallback"] == "kana_substitution"


# --- VOICEVOX adapter -------------------------------------------------------------------


class FakeEngine:
    """``/accent_phrases`` を表層 → mora の対応表で返す最小の VOICEVOX。"""

    WORDS = {"市場": "シジョオ", "へ": "エ", "行き": "イキ", "午後": "ゴゴ", "、": ""}

    def __init__(self, *, down: bool = False):
        self.down = down
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, method, path, params):
        self.calls.append((method, path))
        if self.down:
            raise ProbeError("connection refused")
        if path == "/version":
            return "0.25.2"
        text = params["text"]
        moras, rest = [], text
        while rest:
            word = next((w for w in sorted(self.WORDS, key=len, reverse=True)
                         if rest.startswith(w)), rest[0])
            moras.extend({"text": m} for m in self.WORDS.get(word, "?"))
            rest = rest[len(word):]
        return [{"moras": moras, "accent": 1}]


async def test_voicevox_probe_extracts_with_context_and_caches(tmp_path):
    engine = FakeEngine()
    probe = VoicevoxReadingProbe(
        VoicevoxClient(transport=engine), ProbeCache(tmp_path / "probe.sqlite3")
    )
    text = "午後、市場へ行き。"
    span = (3, 5)
    assert await probe.readings(text, [span]) == {span: "シジョオ"}
    measured = len(engine.calls)
    again = VoicevoxReadingProbe(
        VoicevoxClient(transport=engine), ProbeCache(tmp_path / "probe.sqlite3")
    )
    assert await again.readings(text, [span], cached_only=True) == {span: "シジョオ"}
    assert engine.calls[measured:] == [("GET", "/version")]  # cache から読み、mora は取らない
    assert await again.readings("市場が開く。", [(0, 2)], cached_only=True) == {(0, 2): None}


async def test_voicevox_probe_failure_is_reported_and_not_retried_at_once(tmp_path):
    engine = FakeEngine(down=True)
    probe = VoicevoxReadingProbe(
        VoicevoxClient(transport=engine), ProbeCache(tmp_path / "probe.sqlite3")
    )
    with pytest.raises(ProbeError):
        await probe.readings("市場へ。", [(0, 2)])
    with pytest.raises(ProbeError, match="recent failure"):
        await probe.readings("市場へ。", [(0, 2)], cached_only=True)
    assert len(engine.calls) == 1  # 直後の発話ではエンジンを待たない


# --- 辞書同期 ---------------------------------------------------------------------------


class FakeDictionary:
    provider = "voicevox"

    def __init__(self, words: dict[str, tuple[str, str]], *, fail_on: str | None = None):
        self.words_by_id = dict(words)
        self.fail_on = fail_on
        self.counter = 0

    async def words(self):
        return [EngineWord(i, s, p) for i, (s, p) in self.words_by_id.items()]

    async def add(self, surface, pronunciation, accent=None):
        if surface == self.fail_on:
            raise ProbeError("HTTP 422")
        self.counter += 1
        word_id = f"id-{self.counter}"
        self.words_by_id[word_id] = (surface, pronunciation)
        return word_id

    async def update(self, word_id, surface, pronunciation, accent=None):
        self.words_by_id[word_id] = (surface, pronunciation)

    async def delete(self, word_id):
        del self.words_by_id[word_id]


def test_desired_words_skip_conditional_and_non_kana_entries():
    entries = [
        DictionaryEntry("a", "小鳥遊", "たかなし"),
        DictionaryEntry("b", "一日", "ついたち", before="四月"),
        DictionaryEntry("c", "某", "X"),
    ]
    words, skipped = desired_words(entries)
    assert words == [DesiredWord("小鳥遊", "タカナシ")]
    assert skipped == [("一日", "conditional"), ("某", "not kana")]
    assert katakana("ゔぁいおりん") == "ヴァイオリン"


async def test_sync_never_touches_words_it_did_not_register():
    """失敗系: dict sync が自分の登録していない語を消さない。"""

    engine = FakeDictionary({"gui-1": ("猫", "ネコ"), "ours": ("小鳥遊", "タカナシ")})
    state = {"小鳥遊": {"id": "ours", "pronunciation": "タカナシ", "accent": None}}
    words = {w.word_id: w.pronunciation for w in await engine.words()}
    plan = plan_sync([DesiredWord("一言", "ヒトコト")], state, words)
    assert [w.surface for w in plan.add] == ["一言"] and plan.delete == [("ours", "小鳥遊")]
    new_state = await apply_sync(engine, plan, state)
    assert set(new_state) == {"一言"}
    assert ("猫", "ネコ") in engine.words_by_id.values()  # GUI で登録した語は残る
    # 記録はあるがエンジンから消えている語は、記録から外すだけ（他の語を消さない）。
    gone = plan_sync([], {"x": {"id": "missing"}}, {"gui-1": "ネコ"})
    assert gone.delete == [] and gone.forgotten == ["x"]


async def test_sync_failure_keeps_ids_registered_before_the_error():
    engine = FakeDictionary({})
    plan = plan_sync([DesiredWord("一言", "ヒトコト"), DesiredWord("某", "ボウ")], {}, {})
    engine.fail_on = "某"
    with pytest.raises(ProbeError) as raised:
        await apply_sync(engine, plan, {})
    assert set(raised.value.partial_state) == {"一言"}


def test_cli_sync_dry_run_and_apply(tmp_path, monkeypatch):
    monkeypatch.setenv("YOMIAGE_DATA_DIR", str(tmp_path))
    PronunciationDictionary.save(
        tmp_path / "pronunciation" / "common.yaml", [DictionaryEntry("a", "小鳥遊", "たかなし")]
    )
    engine = FakeDictionary({"gui-1": ("猫", "ネコ")})
    monkeypatch.setattr(
        "yomiage.adapters.pronunciation.voicevox_probe.VoicevoxDictionary",
        lambda client: engine,
    )
    runner = CliRunner()
    dry = runner.invoke(app, ["dict", "sync", "--provider", "voicevox", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "+ 小鳥遊 -> タカナシ" in dry.output and len(engine.words_by_id) == 1
    applied = runner.invoke(app, ["dict", "sync", "--provider", "voicevox"])
    assert applied.exit_code == 0, applied.output
    record = json.loads(
        (tmp_path / "pronunciation" / "sync" / "voicevox.json").read_text(encoding="utf-8")
    )
    assert list(record["words"]) == ["小鳥遊"]
    bad = runner.invoke(app, ["dict", "sync", "--provider", "voisona"])
    assert bad.exit_code != 0

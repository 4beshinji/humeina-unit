"""読み回答ストアと dict CLI（ADR-0004 / BND-005）。"""

from __future__ import annotations

import json
import multiprocessing
import sqlite3
from dataclasses import replace

import pytest
import yaml
from typer.testing import CliRunner

from yomiage.adapters.persistence.pronunciation import DictionaryEntry, PronunciationDictionary
from yomiage.adapters.pronunciation.answer_store import SQLiteAnswerStore
from yomiage.application.pronunciation import READING_ANSWER_CONFLICT, proposer_key
from yomiage.cli import app
from yomiage.core.pronunciation import ReadingAnswer, ReadingTarget, TargetReason
from yomiage.core.text import TextDocument
from yomiage.nlp.pipeline import NLPAnalyzer
from yomiage.ports.pronunciation import PronunciationContext
from yomiage.settings import SpeechSettings

TEXT = "昔、小鳥遊という家があった。小鳥遊の庭でOpenAIの話をした。"


class Answering:
    """読み提案に、表層ごとの決まった読み（無ければ deferred）で答える LLM。"""

    def __init__(self, readings: dict[str, str]):
        self.readings = readings
        self.requests = 0

    async def generate_json(self, prompt, **kwargs):
        self.requests += 1
        rows = []
        for line in prompt.splitlines():
            if line.startswith('{"id"'):
                item = json.loads(line)
                reading = self.readings.get(item["surface"])
                row = {"id": item["id"], "start": item["start"], "end": item["end"]}
                if reading:
                    row.update(status="resolved", reading=reading)
                else:
                    row.update(status="deferred")
                rows.append(row)
        return rows

    async def is_available(self):
        return True


def _speech(tmp_path, *, llm="propose") -> SpeechSettings:
    return SpeechSettings.model_validate(
        {
            "pronunciation": {"llm": llm, "store_dir": str(tmp_path / "pron")},
            "expression": {"policy": "off", "content_kind": "plain"},
        }
    )


def _document() -> TextDocument:
    start = TEXT.index("小鳥遊")
    second = TEXT.index("小鳥遊", start + 1)
    return replace(
        TextDocument.plain(TEXT), reading_targets=((start, start + 3), (second, second + 3))
    )


async def _resolve(tmp_path, backend, *, work_key="work_a", llm="propose"):
    analyzer = NLPAnalyzer(llm=backend, speech_settings=_speech(tmp_path, llm=llm))
    return await analyzer.pronunciation.resolve(
        _document(), PronunciationContext(work_key=work_key)
    )


async def test_second_resolve_of_the_same_work_makes_no_requests(tmp_path):
    """受入: 2 回目の resolve は、レビューの有無にかかわらず要求 0（resolved も deferred も）。"""

    first = Answering({"OpenAI": "オープンエーアイ"})  # 小鳥遊 は deferred
    result = await _resolve(tmp_path, first)
    assert first.requests == 1
    assert [r.reading for r in result.document.readings] == ["オープンエーアイ"]
    second = Answering({"OpenAI": "ちがう", "小鳥遊": "たかなし"})
    again = await _resolve(tmp_path, second)
    assert second.requests == 0
    assert [r.reading for r in again.document.readings] == ["オープンエーアイ"]
    # 作品キーが違えば別の作品として問い合わせる。
    other = Answering({})
    await _resolve(tmp_path, other, work_key="work_b")
    assert other.requests == 1


async def test_store_keeps_only_short_context(tmp_path):
    await _resolve(tmp_path, Answering({"小鳥遊": "たかなし"}))
    connection = sqlite3.connect(tmp_path / "pron" / "answers.sqlite3")
    rows = connection.execute("SELECT surface, before, after FROM reading_answers").fetchall()
    connection.close()
    assert rows and all(len(before) <= 8 and len(after) <= 8 for _, before, after in rows)
    assert not any("庭でOpenAIの話" in before + after for _, before, after in rows)


async def test_decisions_control_reuse_without_llm(tmp_path):
    await _resolve(tmp_path, Answering({"小鳥遊": "たかなし", "OpenAI": "オープンエーアイ"}))
    store = SQLiteAnswerStore(tmp_path / "pron" / "answers.sqlite3")
    rows = {row.surface: row for row in store.answers("work_a")}
    store.decide("work_a", [rows["OpenAI"].target_key], "rejected")
    # LLM 無し（llm: off）でも、未確認の resolved は当該 run に適用され、却下は適用しない。
    result = await _resolve(tmp_path, None, llm="off")
    assert sorted(r.reading for r in result.document.readings) == ["たかなし", "たかなし"]
    asked = Answering({"OpenAI": "オープンエーアイ"})
    await _resolve(tmp_path, asked)
    assert asked.requests == 0  # 却下済みは再問い合わせしない


async def test_conflicting_unconfirmed_answers_are_not_applied(tmp_path):
    store = SQLiteAnswerStore(tmp_path / "pron" / "answers.sqlite3")
    target = ReadingTarget.at(TEXT, TEXT.index("OpenAI"), TEXT.index("OpenAI") + 6, ("latin",))
    for key, reading in (("p:one", "オープンエーアイ"), ("p:two", "オペナイ")):
        store.record(
            "work_a",
            [target],
            [ReadingAnswer(target.key, "resolved", reading, {"kind": "llm"})],
            proposer_key=key,
        )
    result = await _resolve(tmp_path, Answering({}), llm="propose")
    assert "OpenAI" not in {r.surface for r in result.document.readings}
    assert READING_ANSWER_CONFLICT in {w.code for w in result.warnings}


async def test_deferred_is_asked_again_only_by_a_different_proposer(tmp_path):
    await _resolve(tmp_path, Answering({}))
    same = Answering({"小鳥遊": "たかなし"})
    await _resolve(tmp_path, same)
    assert same.requests == 0

    class OtherModel(Answering):
        def analysis_identity(self):
            return {"models": {"other": {"model": "bigger"}}}

    other = OtherModel({"小鳥遊": "たかなし"})
    result = await _resolve(tmp_path, other)
    assert other.requests == 1
    assert {r.reading for r in result.document.readings} >= {"たかなし"}


def _record_many(path: str, worker: int) -> None:
    store = SQLiteAnswerStore(path)
    original = "あ" * 200
    for index in range(40):
        target = ReadingTarget.at(original, index, index + 1, ("explicit",))
        shared = ReadingTarget.at(original, 199, 200, ("explicit",))
        store.record(
            "work_a",
            [target, shared],
            [
                ReadingAnswer(target.key, "resolved", "あ", {"kind": "llm"}),
                ReadingAnswer(shared.key, "deferred", None, {"kind": "llm"}),
            ],
            proposer_key=f"p:{worker}",
        )


def test_concurrent_processes_do_not_lose_answers(tmp_path):
    """失敗系: 二つのプロセスが同じ作品へ同時に record しても回答が失われない。"""

    path = str(tmp_path / "answers.sqlite3")
    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=_record_many, args=(path, n)) for n in (1, 2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert worker.exitcode == 0
    rows = SQLiteAnswerStore(path).answers("work_a")
    # 各プロセスの 40 回の UPSERT が、両 proposer の行と件数にすべて残る。
    assert {row.proposer_key for row in rows} == {"p:1", "p:2"}
    assert sum(row.occurrences for row in rows if row.status == "resolved") == 80
    shared = [row for row in rows if row.status == "deferred"]
    assert len(shared) == 2 and all(row.occurrences == 40 for row in shared)


def test_v1_dictionary_is_read_and_append_rejects_duplicates_without_writing(tmp_path):
    path = tmp_path / "work.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "status": "confirmed",
                "entries": [{"id": "a", "surface": "小鳥遊", "reading": "たかなし"}],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (entry,) = PronunciationDictionary.load(path)
    assert entry.origin == "manual" and entry.accent is None
    before = path.read_bytes()
    with pytest.raises(ValueError, match="duplicate"):
        PronunciationDictionary.append(path, [DictionaryEntry("a", "x", "えっくす")])
    assert path.read_bytes() == before
    PronunciationDictionary.append(path, [DictionaryEntry("b", "x", "えっくす", origin="proposal")])
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 2 and raw["entries"][1]["origin"] == "proposal"


def test_append_to_unconfirmed_file_is_rejected(tmp_path):
    path = tmp_path / "proposed.yaml"
    PronunciationDictionary.save(path, [DictionaryEntry("a", "x", "えっくす")], confirmed=False)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="unconfirmed"):
        PronunciationDictionary.append(path, [DictionaryEntry("b", "y", "わい")])
    assert path.read_bytes() == before


def test_cli_scan_review_promote_then_dictionary_only(tmp_path, monkeypatch):
    """受入: scan → review → promote 後は、LLM と回答ストア無しでも辞書だけで同じ読みになる。"""

    source = tmp_path / "novel.txt"
    source.write_text("OpenAIの話。OpenAIの件。", encoding="utf-8")
    backend = Answering({"OpenAI": "オープンエーアイ"})
    monkeypatch.setattr("yomiage.llm.factory.create_llm_service", lambda *a, **k: backend)
    runner = CliRunner()
    scanned = runner.invoke(app, ["dict", "scan", str(source), "--llm"])
    assert scanned.exit_code == 0, scanned.output
    assert "latin: 2" in scanned.output and backend.requests == 1
    listed = runner.invoke(app, ["dict", "review", "--source", str(source)])
    key = next(line.split()[0] for line in listed.output.splitlines() if "OpenAI" in line)
    reviewed = runner.invoke(app, ["dict", "review", "--source", str(source), "--accept", key])
    assert reviewed.exit_code == 0 and "updated: 1" in reviewed.output
    promoted = runner.invoke(app, ["dict", "promote", "--source", str(source), "--to", "common"])
    assert promoted.exit_code == 0, promoted.output
    again = runner.invoke(app, ["dict", "promote", "--source", str(source)])
    assert "nothing to promote" in again.output
    rescan = runner.invoke(app, ["dict", "scan", str(source), "--llm"])
    assert rescan.exit_code == 0 and backend.requests == 1  # 再 scan で要求 0
    shown = runner.invoke(app, ["dict", "show", "--source", str(source)])
    assert "[OpenAI] -> オープンエーアイ  (proposal)" in shown.output
    assert runner.invoke(app, ["dict", "diff", "--source", str(source)]).output.strip() == (
        "no differences"
    )

    from yomiage.config import load_config

    speech = SpeechSettings.from_config(load_config())
    fresh = speech.model_copy(
        update={
            "pronunciation": speech.pronunciation.model_copy(
                update={"store_dir": speech.pronunciation.store_dir}
            )
        }
    )
    analyzer = NLPAnalyzer(speech_settings=fresh)
    document = analyzer.pronunciation.dictionary.apply(
        analyzer.pronunciation.processor.process_document("OpenAIの話。")
    )
    assert [(r.reading, r.origin) for r in document.readings] == [
        ("オープンエーアイ", "common_dictionary")
    ]


def test_cli_rejects_occurrence_answers_for_the_common_dictionary(tmp_path):
    """失敗系: occurrence scope の回答は --to common を拒否し、辞書を作らない。"""

    from yomiage.config import load_config

    speech = SpeechSettings.from_config(load_config())
    store_dir = speech.pronunciation.resolved_store_dir()
    store = SQLiteAnswerStore(store_dir / "answers.sqlite3")
    target = ReadingTarget.at("四月一日です", 2, 4, (TargetReason.HOMOGRAPH,))
    store.record(
        "work_x",
        [target],
        [ReadingAnswer(target.key, "resolved", "ついたち", {"kind": "llm"})],
        proposer_key=proposer_key({"kind": "llm"}),
    )
    store.decide("work_x", [target.key], "accepted")
    runner = CliRunner()
    result = runner.invoke(app, ["dict", "promote", "--work-id", "work_x", "--to", "common"])
    assert result.exit_code == 1 and "occurrence-scoped" in result.output
    assert not (store_dir / "common.yaml").exists()
    ok = runner.invoke(app, ["dict", "promote", "--work-id", "work_x"])
    assert ok.exit_code == 0, ok.output
    (entry,) = PronunciationDictionary.load(store_dir / "works" / "work_x.yaml")
    assert (entry.before, entry.surface, entry.after) == ("四月", "一日", "です")
    # 未知の key の承認は何も変えずに失敗する。
    bad = runner.invoke(app, ["dict", "review", "--work-id", "work_x", "--accept", "o:nope"])
    assert bad.exit_code == 1

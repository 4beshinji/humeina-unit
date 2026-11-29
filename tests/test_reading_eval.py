"""読み補正の provider 比較（ADR-0004 / BND-010）の集計テスト。実 LLM は呼ばない。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from yomiage.application.reading_eval import evaluate, load_eval_fixture, phonetic_key
from yomiage.cli import app
from yomiage.nlp.pipeline import NLPAnalyzer
from yomiage.settings import SpeechSettings

FIXTURE = Path(__file__).parent / "fixtures/pronunciation/eval_stories.json"
DOCUMENTS = load_eval_fixture(json.loads(FIXTURE.read_text(encoding="utf-8")))


class Fake:
    """``oracle`` は正解を、``contrary`` は候補のうち正解でない読みを、``defer`` は保留を返す。"""

    def __init__(self, mode: str):
        self.mode = mode

    async def generate_json(self, prompt, **kwargs):
        rows = []
        for line in prompt.splitlines():
            if not line.startswith('{"id"'):
                continue
            item = json.loads(line)
            gold = next(
                (
                    g
                    for doc in DOCUMENTS
                    for g in doc.gold
                    if (g.start, g.surface) == (item["start"], item["surface"])
                ),
                None,
            )
            reading = None
            if self.mode == "oracle" and gold:
                reading = gold.readings[0]
            elif self.mode == "contrary" and gold and gold.surface == "博士":
                reading = "はくし"
            row = {"id": item["id"], "start": item["start"], "end": item["end"]}
            row.update(status="resolved", reading=reading) if reading else row.update(
                status="deferred"
            )
            rows.append(row)
        return rows


def _speech(llm: str) -> SpeechSettings:
    return SpeechSettings.model_validate(
        {"pronunciation": {"llm": llm}, "expression": {"policy": "off"}}
    )


async def _report(mode: str, *, probe: bool = False):
    service = NLPAnalyzer(llm=Fake(mode), speech_settings=_speech("propose")).pronunciation
    service.probe_available = probe
    baseline = NLPAnalyzer(speech_settings=_speech("off")).pronunciation
    return (await evaluate(mode, DOCUMENTS, baseline_service=baseline, service=service)).summary()


async def test_mock_providers_give_fixed_counts():
    """受入: モック provider で、直した数・壊した数・保留率が固定値になる。"""

    oracle = await _report("oracle")
    assert {k: oracle[k] for k in ("items", "asked", "baseline_correct", "fixed", "broken")} == {
        "items": 32,
        "asked": 27,  # 難読漢字 3・複合語の「根本的」・規則で決まる「四月一日」は聞かない
        "baseline_correct": 24,  # VOICEVOX 0.25 の実測（engine）と規則
        "fixed": 8,
        "broken": 0,
    }
    assert oracle["final_correct"] == 32 and oracle["requests"] == 5
    contrary = await _report("contrary")
    assert (contrary["fixed"], contrary["broken"]) == (0, 2)  # 博士 2 箇所を壊す
    deferring = await _report("defer")
    assert (deferring["fixed"], deferring["broken"], deferring["deferred_rate"]) == (0, 0, 1.0)
    assert (await _report("oracle", probe=True))["asked"] == 30


def test_fixture_rows_must_match_the_text():
    """失敗系: 正解と表層が一致しない fixture 行を拒否する。"""

    bad = {
        "schema_version": 1,
        "documents": [
            {"id": "x", "text": "今日は晴れ。", "gold": [{"surface": "明日", "readings": ["あす"]}]}
        ],
    }
    with pytest.raises(ValueError, match="明日 occurrence 1 is not in the text"):
        load_eval_fixture(bad)
    second = {
        "schema_version": 1,
        "documents": [
            {
                "id": "x",
                "text": "今日は晴れ。",
                "gold": [{"surface": "今日", "occurrence": 2, "readings": ["きょう"]}],
            }
        ],
    }
    with pytest.raises(ValueError, match="occurrence 2"):
        load_eval_fixture(second)


def test_phonetic_key_absorbs_spelling_but_not_different_readings():
    assert phonetic_key("きょう") == phonetic_key("キョオ") == phonetic_key("キョー")
    assert phonetic_key("いってい") == phonetic_key("イッテエ")
    assert phonetic_key("おおや") == phonetic_key("オーヤ")
    assert phonetic_key("いちば") != phonetic_key("シジョオ")


def test_cli_eval_reports_and_writes_json(tmp_path, monkeypatch):
    created: list[dict] = []

    def fake_service(config, **kwargs):
        created.append(kwargs["route_overrides"])
        mount = Fake("oracle")

        async def close():
            return None

        mount.close = close
        return mount

    monkeypatch.setattr("yomiage.llm.factory.create_llm_service", fake_service)
    out = tmp_path / "summary.json"
    result = CliRunner().invoke(
        app,
        [
            "dict", "eval", "--fixture", str(FIXTURE),
            "--llm-provider", "opencode_go=deepseek-v4-flash", "--llm-provider", "claude_cli",
            "--json", str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    assert created == [{"reading_proposal": "opencode_go"}, {"reading_proposal": "claude_cli"}]
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert [p["fixed"] for p in payload["providers"]] == [8, 8]
    assert payload["agreement"]["agreement_rate"] == 1.0
    bad = tmp_path / "bad.json"
    bad.write_text('{"schema_version": 1, "documents": [{"id": "x", "text": "a", "gold": '
                   '[{"surface": "b", "readings": ["び"]}]}]}', encoding="utf-8")
    failed = CliRunner().invoke(
        app, ["dict", "eval", "--fixture", str(bad), "--llm-provider", "claude_cli"]
    )
    assert failed.exit_code == 1 and "invalid fixture" in failed.output

"""読み補正・演出の設定分割と旧 ``analysis.*`` の変換（ADR-0004 / BND-002）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from yomiage import settings as settings_module
from yomiage.application.planning import UtterancePlanner
from yomiage.application.pronunciation import READING_LLM_UNAVAILABLE
from yomiage.config import load_config
from yomiage.core.text import TextDocument
from yomiage.nlp.pipeline import NLPAnalyzer
from yomiage.settings import AnalysisSettings, Settings, SpeechSettings, migrate_analysis_layer

TEXT = "OpenAIの件で、彼は「誰？」と言った。太郎は「行く」と言った。"
TARGET = (TEXT.index("太郎"), TEXT.index("太郎") + 2)

#: 変更前（8bbe121）の実装で記録した、旧設定ごとの LLM 要求列。
#: ("reading_proposal", n) は 1 要求で問い合わせた target 数。
LEGACY_CALLS = [
    ({}, [("reading_proposal", 1), "scene_analysis", "scene_analysis"]),
    ({"suggest_readings": False}, [("reading_proposal", 1), "scene_analysis", "scene_analysis"]),
    ({"suggest_readings": True}, [("reading_proposal", 2), "scene_analysis", "scene_analysis"]),
    ({"llm_policy": "off"}, []),
    ({"llm_policy": "off", "suggest_readings": False}, []),
    ({"llm_policy": "off", "suggest_readings": True}, []),
    ({"llm_policy": "selective"}, [("reading_proposal", 1)]),
    ({"llm_policy": "selective", "suggest_readings": False}, [("reading_proposal", 1)]),
    ({"llm_policy": "selective", "suggest_readings": True}, [("reading_proposal", 2)]),
    ({"llm_policy": "full"}, [("reading_proposal", 1), "scene_analysis", "scene_analysis"]),
    (
        {"llm_policy": "full", "suggest_readings": False},
        [("reading_proposal", 1), "scene_analysis", "scene_analysis"],
    ),
    (
        {"llm_policy": "full", "suggest_readings": True},
        [("reading_proposal", 2), "scene_analysis", "scene_analysis"],
    ),
]


class Recorder:
    def __init__(self) -> None:
        self.calls: list = []

    async def generate_json(self, prompt, **kwargs):
        task = kwargs.get("task")
        if task == "reading_proposal":
            rows = sum(1 for line in prompt.splitlines() if line.startswith('{"id"'))
            self.calls.append((task, rows))
        else:
            self.calls.append(task)
        return []

    async def is_available(self):
        return True


async def _calls(speech: SpeechSettings, *, targets=(TARGET,)) -> list:
    recorder = Recorder()
    document = replace(TextDocument.plain(TEXT), reading_targets=tuple(targets))
    analyzer = NLPAnalyzer(llm=recorder, speech_settings=speech)
    await UtterancePlanner(analyzer).from_text(document)
    return recorder.calls


@pytest.fixture(autouse=True)
def _fresh_migration_warnings(monkeypatch):
    monkeypatch.setattr(settings_module, "_emitted_migration_warnings", set())


@pytest.mark.parametrize(("legacy", "expected"), LEGACY_CALLS, ids=lambda v: str(v))
async def test_legacy_analysis_keeps_the_same_llm_requests(legacy, expected):
    """受入: 旧 YAML（policy × suggest_readings × 部分指定）は変換後も同じ要求列になる。"""

    speech = SpeechSettings.from_config({"analysis": legacy})
    assert await _calls(speech) == expected
    # SDK の AnalysisSettings 経由（公開契約）でも同じ。
    sdk = SpeechSettings.from_analysis(AnalysisSettings.model_validate(legacy))
    assert sdk == speech


async def test_user_yaml_analysis_wins_over_packaged_defaults(tmp_path):
    user = tmp_path / "user"
    user.mkdir()
    (user / "default.yaml").write_text(
        "analysis:\n  llm_policy: selective\n  suggest_readings: true\n", encoding="utf-8"
    )
    with pytest.warns(DeprecationWarning, match="analysis"):
        config = load_config(user_config_dir=user)
    assert "analysis" not in config
    speech = SpeechSettings.from_config(config)
    assert speech.expression.policy == "selective"
    assert speech.pronunciation.llm == "propose"
    assert speech.pronunciation.detect == ("explicit", "latin")
    assert await _calls(speech) == [("reading_proposal", 2)]


class Answering(Recorder):
    """読み提案の各行に resolved で答える（2 回目に問い合わせが残らないことを見る）。"""

    async def generate_json(self, prompt, **kwargs):
        await super().generate_json(prompt, **kwargs)
        import json

        return [
            {**{k: item[k] for k in ("id", "start", "end")}, "status": "resolved",
             "reading": "おーぷんえーあい"}
            for item in (json.loads(line) for line in prompt.splitlines()
                         if line.startswith('{"id"'))
        ]


async def test_packaged_defaults_ask_readings_once_per_work_and_skip_scenes(tmp_path):
    """受入（BND-011）: 既定設定の 1 作品 2 回目で読み提案と scene_analysis の要求が 0。"""

    speech = SpeechSettings.from_config(load_config())
    assert speech.pronunciation.llm == "propose" and speech.expression.policy == "off"
    speech = speech.model_copy(
        update={
            "pronunciation": speech.pronunciation.model_copy(update={"store_dir": str(tmp_path)})
        }
    )
    recorder = Answering()
    for _ in range(2):
        analyzer = NLPAnalyzer(llm=recorder, speech_settings=speech)
        await UtterancePlanner(analyzer).from_text(TEXT, source="https://example.com/work/1")
    assert recorder.calls == [("reading_proposal", 1)]  # 1 回目の OpenAI だけ


async def test_packaged_defaults_read_without_llm_credentials(monkeypatch, tmp_path):
    """失敗系（BND-011）: 既定設定で LLM の資格情報が無くても読み上げの plan ができる。"""

    from yomiage.llm.factory import create_llm_service
    from yomiage.llm.models import LLMError, LLMErrorCategory
    from yomiage.llm.transports.http import HTTPTransport

    async def unauthorized(self, path, body):  # 鍵の無い要求に対する provider の応答（401）
        raise LLMError(LLMErrorCategory.AUTHENTICATION, "HTTP 401", status=401)

    monkeypatch.setattr(HTTPTransport, "_post", unauthorized)
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    config = load_config()
    config["llm"]["providers"]["opencode_go"]["api_key"] = ""
    speech = SpeechSettings.from_config(config).model_copy(deep=True)
    speech.pronunciation.store_dir = str(tmp_path)
    mount = create_llm_service(config)
    try:
        analyzer = NLPAnalyzer(llm=mount, speech_settings=speech)
        plan = await UtterancePlanner(analyzer).from_text(TEXT, source="https://example.com/w")
    finally:
        await mount.close()
    assert plan.utterances
    assert "READING_PROPOSAL_INCOMPLETE" in {w.code for w in plan.warnings}


def test_new_keys_win_and_ignored_legacy_keys_are_reported(caplog):
    """失敗系: 新旧キーの併記では旧キーを無視し、無視したキーを warning に出す。"""

    with pytest.warns(DeprecationWarning) as record:
        layer = migrate_analysis_layer(
            {
                "analysis": {"llm_policy": "full", "content_kind": "plain"},
                "expression": {"policy": "off"},
            }
        )
    speech = SpeechSettings.from_config(layer)
    assert speech.expression.policy == "off"
    assert speech.expression.content_kind == "plain"  # 新キーが無いものは旧キーを変換
    assert speech.pronunciation.llm == "propose"
    messages = [str(item.message) for item in record]
    assert any("ignored analysis.llm_policy" in message for message in messages)
    assert not any("content_kind" in message and "ignored" in message for message in messages)


def test_legacy_budget_keys_are_dropped_with_a_warning():
    with pytest.warns(DeprecationWarning, match="context_tokens are ignored"):
        speech = SpeechSettings.from_config({"analysis": {"context_tokens": 4096}})
    assert "context_tokens" not in speech.model_dump_json()


async def test_propose_without_llm_still_plans_and_warns():
    """失敗系: pronunciation.llm: propose で LLM が無くても plan 生成は成功し warning が出る。"""

    speech = SpeechSettings.model_validate(
        {"pronunciation": {"llm": "propose"}, "expression": {"policy": "off"}}
    )
    document = replace(TextDocument.plain(TEXT), reading_targets=(TARGET,))
    plan = await UtterancePlanner(NLPAnalyzer(speech_settings=speech)).from_text(document)
    assert plan.utterances
    warning = next(w for w in plan.warnings if w.code == READING_LLM_UNAVAILABLE)
    assert "太郎" not in warning.message


def test_yaml_off_is_normalized_for_both_sections():
    speech = SpeechSettings.model_validate(
        {"pronunciation": {"llm": False}, "expression": {"policy": False}}
    )
    assert speech.pronunciation.llm == "off" and speech.expression.policy == "off"
    assert not speech.needs_llm and speech.llm_consumers == ()


@pytest.mark.parametrize(
    ("pronunciation", "policy", "consumers"),
    [
        ("off", "off", ()),
        ("propose", "off", ("pronunciation",)),
        ("off", "selective", ("expression",)),
        ("propose", "full", ("pronunciation", "expression")),
    ],
)
async def test_llm_is_equipped_only_when_a_consumer_needs_it(
    monkeypatch, pronunciation, policy, consumers
):
    from yomiage import bootstrap
    from yomiage.application.health import HealthChecker

    created: list[str] = []
    monkeypatch.setattr(
        bootstrap, "create_llm_service", lambda *a, **k: created.append("llm") or _Mount()
    )
    monkeypatch.setattr(bootstrap, "create_tts_manager", lambda *a, **k: _FakeManager())
    config = {
        "pronunciation": {"llm": pronunciation},
        "expression": {"policy": policy},
        "tts": {"primary_provider": "voicevox"},
    }
    engine = bootstrap.create_reading_engine(config)
    assert created == (["llm"] if consumers else [])
    assert (engine.llm is not None) == bool(consumers)
    check = await HealthChecker(config=config, llm=_Mount())._llm_check()
    assert tuple(name for name, on in check.details["consumers"].items() if on) == consumers
    assert check.status == ("disabled" if not consumers else "healthy")


def test_typed_settings_expose_sections_and_disable_unused_llm():
    settings = Settings.from_dict(
        {"analysis": {"llm_policy": "off"}, "llm": {}, "tts": {"primary_provider": "voicevox"}},
        validate_active=False,
    )
    assert settings.pronunciation.llm == "off" and settings.expression.policy == "off"
    assert settings.analysis.llm_policy == "off"  # 読み取り専用の互換 view
    legacy = settings.to_legacy_dict()
    assert "analysis" not in legacy and legacy["expression"]["policy"] == "off"
    assert settings.llm.enabled is False


def test_batch_token_budget_comes_from_the_llm_route():
    from yomiage.batch.analyzer import BatchAnalyzer
    from yomiage.ports.llm import TokenBudget

    class Mount(_Mount):
        def context_budget(self, task, *, max_items=100):
            return TokenBudget(8192, 0.5, max_items)

    analyzer = BatchAnalyzer(llm=Mount(), speech_settings=SpeechSettings())
    assert analyzer.token_budget == TokenBudget(8192, 0.5, 25)


class _Mount:
    async def generate_json(self, prompt, **kwargs):
        return []

    def effective_output_limit(self, task, requested=4096):
        return requested

    def analysis_identity(self):
        return {}

    def ensure_job_scope(self, job_id):
        from contextlib import nullcontext

        return nullcontext()

    def context_budget(self, task, *, max_items=100):
        from yomiage.ports.llm import TokenBudget

        return TokenBudget(max_items=max_items)

    async def is_available(self):
        return True


class _FakeManager:
    primary = None
    fallback = None

    def __getattr__(self, name):
        return None

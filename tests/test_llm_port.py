"""LLM Mount port（ADR-0004 / BND-001）の契約テスト。"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from yomiage.application.planning import UtterancePlanner
from yomiage.llm.factory import create_llm_service
from yomiage.llm.models import LLMRequest, LLMResponse
from yomiage.llm.protocols import LLMBackend, LLMProtocol, LLMTransport
from yomiage.llm.service import LLMService
from yomiage.nlp.pipeline import NLPAnalyzer
from yomiage.nlp.scene_analyzer import SceneAnalyzer
from yomiage.ports.llm import StructuredLLM, TokenBudget, as_structured_llm, unwrap_llm


class _Transport(LLMTransport):
    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.model = "fake"
        self.protocol = LLMProtocol.CHAT_COMPLETIONS

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(
            text="[]", provider=self.provider, model=self.model, protocol="chat_completions"
        )

    async def health(self) -> bool:
        return True


class _GenerateOnly(LLMBackend):
    async def generate(self, prompt: str, **kwargs: object) -> str:
        return "[]"

    async def is_available(self) -> bool:
        return True


class _JsonOnly:
    """``generate_json`` だけを持つ旧 duck-typed backend。"""

    def __init__(self) -> None:
        self.tasks: list[str] = []

    async def generate_json(self, prompt: str, **kwargs: object) -> list:
        self.tasks.append(str(kwargs.get("task")))
        return []


def _provider(context_tokens: int) -> dict:
    return {
        "type": "llama_cpp",
        "protocol": "chat_completions",
        "base_url": "http://127.0.0.1:9/v1",
        "context_tokens": context_tokens,
    }


def test_llm_service_and_backend_subclasses_satisfy_the_port():
    service = LLMService({"local": _Transport("local")})
    assert isinstance(service, StructuredLLM)
    assert as_structured_llm(service, consumer="test") is service
    backend = _GenerateOnly()
    assert as_structured_llm(backend, consumer="test") is backend


def test_backend_without_generate_json_is_rejected_at_construction():
    """port を満たさない backend は構築時に TypeError（失敗系）。"""

    with pytest.raises(TypeError, match="SceneAnalyzer requires a StructuredLLM"):
        SceneAnalyzer(object())


async def test_json_only_backend_is_wrapped_with_neutral_defaults():
    raw = _JsonOnly()
    llm = as_structured_llm(raw, consumer="test")
    assert llm is not raw and unwrap_llm(llm) is raw
    assert as_structured_llm(llm, consumer="test") is llm
    assert llm.effective_output_limit("scene_analysis", 1234) == 1234
    assert llm.analysis_identity() == {}
    assert llm.context_budget("scene_analysis", max_items=7) == TokenBudget(max_items=7)
    assert await llm.is_available()
    async with llm.ensure_job_scope("job"):
        assert await llm.generate_json("p", task="scene_analysis") == []
    assert raw.tasks == ["scene_analysis"]
    # 旧 ``_backend`` は BND-003 まで元の backend を返す。
    assert SceneAnalyzer(raw)._backend is raw


def test_context_budget_uses_the_smallest_route_candidate():
    service = create_llm_service(
        {
            "llm": {
                "providers": {"big": _provider(131072), "small": _provider(8192)},
                "routes": {"default": {"provider": "big"}},
                "fallback": {"order": ["big"]},
                "limits": {"context_safety_ratio": 0.5},
            }
        }
    )
    assert service.context_budget("scene_analysis", max_items=25) == TokenBudget(
        131072, 0.5, 25
    )
    # fallback 先の context が小さければ、窓はそこへ収める。
    service.fallback_order = ("big", "small")
    assert service.context_budget("scene_analysis").context_tokens == 8192


def test_invalid_context_safety_ratio_is_rejected():
    with pytest.raises(ValueError, match="context_safety_ratio"):
        LLMService({"local": _Transport("local")}, context_safety_ratio=1.5)


async def test_planner_uses_identity_and_job_scope_through_the_port():
    scopes: list[str] = []

    class _Backend(_GenerateOnly):
        def analysis_identity(self) -> dict:
            return {"model": "port-test"}

        @asynccontextmanager
        async def ensure_job_scope(self, job_id: str):
            scopes.append(job_id)
            yield

    analyzer = NLPAnalyzer(llm=_Backend())
    assert isinstance(analyzer.llm, StructuredLLM)
    assert NLPAnalyzer.rule_based().llm is None
    plan = await UtterancePlanner(analyzer).from_text("地の文。")
    rule_plan = await UtterancePlanner(NLPAnalyzer.rule_based()).from_text("地の文。")
    assert scopes == ["utterance-plan"]
    # 解析 identity は plan identity に入るため、LLM の有無で plan_id が変わる。
    assert plan.plan_id != rule_plan.plan_id


def test_extract_json_has_a_single_implementation():
    from yomiage.llm.json import extract_json
    from yomiage.nlp.llm_utils import extract_json as legacy

    assert legacy is extract_json
    assert extract_json('```json\n[{"a": 1}]\n```') == [{"a": 1}]

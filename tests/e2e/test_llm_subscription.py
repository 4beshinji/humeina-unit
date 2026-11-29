"""明示 opt-in 時だけ実行する、三つの LLM 契約に共通の読み提案の契約テスト。

Claude / Codex は公式 CLI のログイン状態（定額契約）を使うため ``RUN_SUBSCRIPTION_LLM_TESTS=1``、
OpenCode Go は従量 API のため ``RUN_PAID_LLM_TESTS=1`` と API key が必要。
"""

from __future__ import annotations

import os
import re

import pytest

from yomiage.adapters.pronunciation import LLMReadingProposer
from yomiage.core.pronunciation import ReadingTarget, TargetReason
from yomiage.core.text import TextDocument
from yomiage.llm.service import LLMService
from yomiage.llm.transports import ClaudeCliTransport, CodexCliTransport, MessagesTransport
from yomiage.ports.pronunciation import ProposalBudget

pytestmark = pytest.mark.e2e

_TEXT = "四月一日に入学式があった。"
_KANA = re.compile(r"[ぁ-ゖァ-ヺー・ 　]+")


async def _assert_reading_contract(transport) -> None:
    """同じ ``LLMReadingProposer`` が、どの provider でも同じ形の回答を返す。"""

    service = LLMService({transport.provider: transport}, max_retries=0)
    target = ReadingTarget.at(
        _TEXT, 2, 4, (TargetReason.HOMOGRAPH,), candidates=("ついたち", "いちにち")
    )
    try:
        outcome = await LLMReadingProposer(service, task="reading_proposal").propose(
            TextDocument.plain(_TEXT), [target], budget=ProposalBudget()
        )
    finally:
        await service.close()

    assert outcome.requests == 1
    assert outcome.unresolved == ()
    (answer,) = outcome.answers
    assert answer.target_key == target.key
    assert answer.status == "resolved"
    assert answer.reading == "ついたち" and _KANA.fullmatch(answer.reading)


@pytest.mark.subscription_llm
@pytest.mark.parametrize(
    "transport",
    [
        ClaudeCliTransport(provider="claude_cli", command="claude", model="haiku"),
        CodexCliTransport(
            provider="codex_cli",
            command="codex",
            extra_args=["-c", 'model_reasoning_effort="low"'],
        ),
    ],
    ids=["claude_cli", "codex_cli"],
)
async def test_subscription_cli_reading_proposal_contract(transport) -> None:
    if os.getenv("RUN_SUBSCRIPTION_LLM_TESTS") != "1":
        pytest.skip("set RUN_SUBSCRIPTION_LLM_TESTS=1 to permit subscription CLI requests")
    if not await transport.health():
        pytest.skip(f"{transport.command} is not installed or not logged in")
    await _assert_reading_contract(transport)


@pytest.mark.paid_llm
async def test_opencode_go_reading_proposal_contract() -> None:
    if os.getenv("RUN_PAID_LLM_TESTS") != "1":
        pytest.skip("set RUN_PAID_LLM_TESTS=1 to permit paid OpenCode Go requests")
    api_key = os.getenv("OPENCODE_GO_API_KEY")
    if not api_key:
        pytest.skip("OPENCODE_GO_API_KEY is not configured")
    await _assert_reading_contract(
        MessagesTransport(
            provider="opencode_go",
            model="qwen3.8-flash",
            base_url="https://opencode.ai/inference/go/anthropic/v1",
            api_key=api_key,
        )
    )

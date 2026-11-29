"""agent CLI Transport（Claude / Codex）の契約。実 CLI は呼ばず、偽の実行ファイルで検証する。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

from yomiage.llm.factory import create_llm_service
from yomiage.llm.models import LLMError, LLMErrorCategory, LLMRequest, LLMResponse, LLMUsage
from yomiage.llm.protocols import LLMProtocol, LLMTransport
from yomiage.llm.service import LLMService
from yomiage.llm.transports.agent_cli import ClaudeCliTransport, CodexCliTransport

_PREAMBLE = """#!{python}
import json, os, sys, time
record = {record!r}
stdin = sys.stdin.read()
with open(record, "w", encoding="utf-8") as stream:
    json.dump(
        {{"argv": sys.argv[1:], "stdin": stdin, "cwd": os.getcwd(),
          "listing": sorted(os.listdir(".")), "env": dict(os.environ), "pid": os.getpid()}},
        stream,
    )
"""


def _fake_cli(tmp_path: Path, name: str, body: str) -> tuple[str, Path]:
    """決まった応答を返す偽 CLI を作り、(command, 呼び出し記録の path) を返す。"""

    record = tmp_path / f"{name}.record.json"
    script = tmp_path / name
    script.write_text(
        _PREAMBLE.format(python=sys.executable, record=str(record)) + body, encoding="utf-8"
    )
    script.chmod(0o755)
    return str(script), record


def _record(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


_OBJECT_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array"}},
    "required": ["items"],
    "additionalProperties": False,
}
_CLAUDE_OK = """
print(json.dumps({
    "is_error": False,
    "result": "ignored when structured",
    "structured_output": {"items": [{"id": 0, "reading": "ついたち"}]},
    "usage": {"input_tokens": 2, "cache_creation_input_tokens": 10,
              "cache_read_input_tokens": 5, "output_tokens": 7},
}))
"""
_CODEX_OK = """
out = sys.argv[sys.argv.index("-o") + 1]
with open(out, "w", encoding="utf-8") as stream:
    stream.write('[{"id": 0, "reading": "ついたち"}]')
print(json.dumps({"type": "thread.started"}))
print(json.dumps({"type": "turn.completed",
                  "usage": {"input_tokens": 40, "cached_input_tokens": 30, "output_tokens": 9}}))
"""


async def test_claude_runs_without_tools_secrets_or_project_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command, record = _fake_cli(tmp_path, "claude", _CLAUDE_OK)
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "secret-opencode")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-anthropic")
    monkeypatch.setenv("YOMIAGE_API_TOKEN", "secret-token")
    transport = ClaudeCliTransport(provider="claude_cli", command=command, model="haiku")

    response = await transport.complete(
        LLMRequest(
            task="reading_proposal",
            prompt="本文",
            system="読みを答える",
            response_mode="json",
            json_schema=_OBJECT_SCHEMA,
        )
    )

    assert json.loads(response.text) == {"items": [{"id": 0, "reading": "ついたち"}]}
    assert response.usage == LLMUsage(input_tokens=17, output_tokens=7, cached_input_tokens=5)
    assert response.protocol == "agent_cli"
    call = _record(record)
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--system-prompt") + 1].startswith("読みを答える")
    assert json.loads(argv[argv.index("--json-schema") + 1]) == _OBJECT_SCHEMA
    assert call["stdin"] == "本文"
    assert not any(key.endswith("_API_KEY") or key.startswith("YOMIAGE_") for key in call["env"])
    assert "secret" not in json.dumps(call["env"])
    # 空の一時ディレクトリで起動し、終了後に残さない。
    assert call["listing"] == []
    assert Path(call["cwd"]) != Path.cwd() and not Path(call["cwd"]).exists()


async def test_codex_disables_shell_and_reads_the_final_message_file(tmp_path: Path) -> None:
    command, record = _fake_cli(tmp_path, "codex", _CODEX_OK)
    transport = CodexCliTransport(
        provider="codex_cli", command=command, extra_args=["-c", 'model_reasoning_effort="low"']
    )

    response = await transport.complete(
        LLMRequest(
            task="reading_proposal",
            prompt="本文",
            system="読みを答える",
            response_mode="json",
            json_schema={"type": "array"},
        )
    )

    assert json.loads(response.text) == [{"id": 0, "reading": "ついたち"}]
    assert response.usage == LLMUsage(input_tokens=40, output_tokens=9, cached_input_tokens=30)
    argv = _record(record)["argv"]
    assert argv[0] == "exec" and argv[-1] == "-"
    assert argv[argv.index("-s") + 1] == "read-only"
    disabled = {argv[i + 1] for i, arg in enumerate(argv) if arg == "--disable"}
    assert {"shell_tool", "unified_exec"} <= disabled
    assert "--ephemeral" in argv and "-m" not in argv
    # 配列が最上位の旧 schema は CLI の構造化出力へ渡さない。
    assert "--output-schema" not in argv
    stdin = _record(record)["stdin"]
    assert stdin.startswith("読みを答える") and stdin.endswith("本文")


async def test_missing_command_is_unavailable() -> None:
    transport = ClaudeCliTransport(provider="claude_cli", command="no-such-agent-cli-binary")

    with pytest.raises(LLMError) as captured:
        await transport.complete(LLMRequest(task="t", prompt="p"))

    assert captured.value.category == LLMErrorCategory.UNAVAILABLE
    assert await transport.health() is False


async def test_nonzero_exit_is_classified_without_leaking_cli_output(tmp_path: Path) -> None:
    command, _ = _fake_cli(
        tmp_path,
        "codex",
        'print("private body text", file=sys.stderr)\n'
        'print("ERROR: model is not supported", file=sys.stderr)\nsys.exit(1)\n',
    )
    transport = CodexCliTransport(provider="codex_cli", command=command)

    with pytest.raises(LLMError) as captured:
        await transport.complete(LLMRequest(task="t", prompt="private body text"))

    assert captured.value.category == LLMErrorCategory.INVALID_REQUEST
    assert "private" not in str(captured.value) and "not supported" not in str(captured.value)


async def test_broken_json_is_invalid_response(tmp_path: Path) -> None:
    command, _ = _fake_cli(tmp_path, "claude", 'print("{not json")\n')
    transport = ClaudeCliTransport(provider="claude_cli", command=command)

    with pytest.raises(LLMError) as captured:
        await transport.complete(LLMRequest(task="t", prompt="p"))

    assert captured.value.category == LLMErrorCategory.INVALID_RESPONSE


async def test_timeout_kills_the_child_process_group(tmp_path: Path) -> None:
    command, record = _fake_cli(tmp_path, "claude", "time.sleep(60)\n")
    transport = ClaudeCliTransport(provider="claude_cli", command=command, timeout_seconds=1.0)

    started = time.monotonic()
    with pytest.raises(LLMError) as captured:
        await transport.complete(LLMRequest(task="t", prompt="p"))

    assert captured.value.category == LLMErrorCategory.TIMEOUT
    assert time.monotonic() - started < 10
    with pytest.raises(ProcessLookupError):
        os.kill(_record(record)["pid"], 0)


async def test_health_reports_logged_out_cli(tmp_path: Path) -> None:
    logged_in, _ = _fake_cli(tmp_path, "claude", 'print(json.dumps({"loggedIn": True}))\n')
    logged_out, record = _fake_cli(tmp_path, "codex", 'print("Not logged in")\nsys.exit(1)\n')

    assert await ClaudeCliTransport(provider="c", command=logged_in).health() is True
    assert await CodexCliTransport(provider="x", command=logged_out).health() is False
    assert _record(record)["argv"] == ["login", "status"]


class _OkTransport(LLMTransport):
    provider = "opencode_go"
    model = "fake"
    protocol = LLMProtocol.CHAT_COMPLETIONS

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse("fallback", self.provider, self.model, self.protocol.value)

    async def health(self) -> bool:
        return True


async def test_subscription_limit_falls_back_to_the_http_provider(tmp_path: Path) -> None:
    command, _ = _fake_cli(
        tmp_path,
        "claude",
        'print(json.dumps({"is_error": True, "api_error_status": 429, "result": "x"}))\n'
        "sys.exit(1)\n",
    )
    fallback = _OkTransport()
    service = LLMService(
        {
            "claude_cli": ClaudeCliTransport(provider="claude_cli", command=command),
            "opencode_go": fallback,
        },
        routes={"reading_proposal": {"provider": "claude_cli"}},
        fallback_order=("opencode_go",),
        max_retries=0,
    )

    response = await service.complete(LLMRequest(task="reading_proposal", prompt="p"))

    assert response.text == "fallback" and fallback.calls == 1
    assert service.latency_class("reading_proposal") == "batch"
    assert service.analysis_identity()["models"]["claude_cli"]["sampling"] == "provider_default"
    assert "sampling" not in service.analysis_identity()["models"]["opencode_go"]


def _config(tmp_path: Path, **server: object) -> dict:
    command, _ = _fake_cli(tmp_path, "claude", _CLAUDE_OK)
    return {
        "server": dict(server),
        "llm": {
            "providers": {
                "opencode_go": {
                    "type": "opencode_go",
                    "base_url": "https://example.invalid/v1",
                    "model": "qwen3.8-flash",
                    "protocol": "auto",
                },
                "claude_cli": {"type": "claude_cli", "command": command, "model": "haiku"},
                "codex_cli": {"type": "codex_cli", "enabled": False},
            },
            "routes": {"default": {"provider": "opencode_go", "max_output_tokens": 1024}},
            "fallback": {"order": ["opencode_go"]},
        },
    }


async def test_factory_builds_cli_provider_and_applies_route_override(tmp_path: Path) -> None:
    service = create_llm_service(
        _config(tmp_path, host="127.0.0.1"), route_overrides={"reading_proposal": "claude_cli"}
    )
    try:
        assert isinstance(service.transports["claude_cli"], ClaudeCliTransport)
        assert "codex_cli" not in service.transports
        assert service.routes["reading_proposal"] == {
            "provider": "claude_cli",
            "max_output_tokens": 1024,
        }
        assert service.latency_class("default") == "interactive"
        assert service.latency_class("reading_proposal") == "batch"
    finally:
        await service.close()


def test_factory_rejects_cli_provider_on_external_bind(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="non-loopback"):
        create_llm_service(_config(tmp_path, host="0.0.0.0"))


def test_factory_rejects_route_override_to_disabled_provider(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="disabled provider"):
        create_llm_service(
            _config(tmp_path, host="localhost"), route_overrides={"reading_proposal": "codex_cli"}
        )


async def test_cancellation_also_stops_the_child(tmp_path: Path) -> None:
    command, record = _fake_cli(tmp_path, "claude", "time.sleep(60)\n")
    transport = ClaudeCliTransport(provider="claude_cli", command=command)
    task = asyncio.create_task(transport.complete(LLMRequest(task="t", prompt="p")))
    for _ in range(100):
        if record.exists() and record.stat().st_size:
            break
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ProcessLookupError):
        os.kill(_record(record)["pid"], 0)

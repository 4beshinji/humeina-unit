"""公式エージェント CLI を非対話で起動する Transport（ADR-0004 / BND-009）。

定額契約の Claude（``claude -p``）と Codex（``codex exec``）を、利用者の端末に入っている CLI の
ログイン状態のまま使う。資格情報は読まない。プロンプトには信頼できない本文が入るので、
ツールを無効化し、空の作業ディレクトリと許可リストの環境変数だけで起動する。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from time import perf_counter
from typing import Any

from ..models import LLMError, LLMErrorCategory, LLMRequest, LLMResponse, LLMUsage
from ..protocols import LLMProtocol, LLMTransport

AGENT_CLI_PROVIDER_TYPES = frozenset({"claude_cli", "codex_cli"})

# 子プロセスへ渡す環境変数。API key や YOMIAGE_* は渡さない（定額ログインを使わせ、
# 他 provider の資格情報を agent に見せない）。
_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "TMPDIR",
        "TZ",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
)
_DEFAULT_SYSTEM = "You are a text-processing function. Reply with the requested output only."
_JSON_ONLY = "Reply with JSON only. Do not add explanations or Markdown."
_RATE_LIMIT_MARKERS = ("rate limit", "usage limit", "limit reached", "too many requests", "quota")
_LOGIN_MARKERS = ("not logged in", "please log in", "/login", "unauthorized", "authentication")
_HEALTH_TIMEOUT_SECONDS = 15.0


def _child_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    env = os.environ if source is None else source
    return {
        name: value
        for name, value in env.items()
        if name in _ENV_ALLOWLIST or name.startswith("LC_")
    }


def _category_from_text(text: str) -> LLMErrorCategory | None:
    lowered = text.lower()
    if any(marker in lowered for marker in _RATE_LIMIT_MARKERS):
        return LLMErrorCategory.RATE_LIMIT
    if any(marker in lowered for marker in _LOGIN_MARKERS):
        # 未ログインは別 provider へ fallback できるよう unavailable として扱う。
        return LLMErrorCategory.UNAVAILABLE
    return None


def _category_from_status(status: Any) -> LLMErrorCategory | None:
    if type(status) is not int:
        return None
    if status == 429:
        return LLMErrorCategory.RATE_LIMIT
    if status in {401, 403}:
        return LLMErrorCategory.UNAVAILABLE
    if status >= 500:
        return LLMErrorCategory.SERVER
    if 400 <= status < 500:
        return LLMErrorCategory.INVALID_REQUEST
    return None


def _object_schema(request: LLMRequest) -> dict[str, Any] | None:
    """CLI の構造化出力へ渡せる schema だけを返す。

    両 CLI とも最上位が object の schema を前提にする。配列が最上位の旧 schema は渡さず、
    プロンプトの指示と接続層の検証（``LLMService.generate_json``）に任せる。
    """

    schema = request.json_schema
    if request.response_mode == "json" and isinstance(schema, dict):
        if schema.get("type") == "object":
            return schema
    return None


def _system_prompt(request: LLMRequest) -> str:
    system = request.system or _DEFAULT_SYSTEM
    return f"{system}\n{_JSON_ONLY}" if request.response_mode == "json" else system


class AgentCliTransport(LLMTransport):
    """1 要求につき 1 プロセスを起動する CLI Transport の共通処理。"""

    protocol = LLMProtocol.AGENT_CLI
    latency = "batch"
    # temperature と出力 token 上限は CLI から指定できない。plan identity に残す。
    identity_extra = {"sampling": "provider_default"}

    def __init__(
        self,
        *,
        provider: str,
        command: str,
        model: str = "",
        timeout_seconds: float = 180.0,
        max_concurrency: int = 1,
        extra_args: Sequence[str] = (),
    ) -> None:
        self.provider = provider
        self.command = command
        self.model = model
        self.timeout_seconds = float(timeout_seconds)
        self.extra_args = tuple(str(arg) for arg in extra_args)
        self._max_concurrency = max(1, int(max_concurrency))
        self._semaphore: asyncio.Semaphore | None = None

    # -- provider ごとの差分 -------------------------------------------------

    def _argv(self, executable: str, request: LLMRequest, workdir: Path) -> list[str]:
        raise NotImplementedError

    def _stdin(self, request: LLMRequest) -> str:
        return request.prompt

    def _parse(
        self, returncode: int, stdout: str, stderr: str, workdir: Path
    ) -> tuple[str, LLMUsage]:
        raise NotImplementedError

    def _health_argv(self, executable: str) -> list[str]:
        raise NotImplementedError

    def _health_ok(self, returncode: int, stdout: str) -> bool:
        return returncode == 0

    # -- 共通処理 -----------------------------------------------------------

    def _executable(self) -> str:
        path = shutil.which(self.command, path=_child_environment().get("PATH"))
        if path is None:
            raise LLMError(
                LLMErrorCategory.UNAVAILABLE, f"{self.provider} command is not installed"
            )
        return path

    def _error(self, category: LLMErrorCategory, detail: str) -> LLMError:
        # CLI の出力には本文が含まれ得るので、メッセージには固定の説明だけを入れる。
        return LLMError(category, f"{self.provider} {detail}")

    async def _run(
        self, argv: list[str], stdin: str, cwd: Path, timeout: float
    ) -> tuple[int, str, str]:
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(cwd),
                env=_child_environment(),
                start_new_session=True,
            )
        except OSError as exc:
            raise self._error(LLMErrorCategory.UNAVAILABLE, "command could not be started") from exc
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(stdin.encode("utf-8")), timeout
            )
        except BaseException as exc:
            # 時間切れ・キャンセルのどちらでも、CLI が起動した孫プロセスごと終了させる。
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                raise self._error(LLMErrorCategory.TIMEOUT, "timed out") from exc
            raise
        return (
            process.returncode or 0,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self._max_concurrency)
        async with self._semaphore:
            executable = self._executable()
            started = perf_counter()
            with tempfile.TemporaryDirectory(prefix="yomiage-agent-cli-") as directory:
                workdir = Path(directory)
                returncode, stdout, stderr = await self._run(
                    self._argv(executable, request, workdir),
                    self._stdin(request),
                    workdir,
                    self.timeout_seconds,
                )
                text, usage = self._parse(returncode, stdout, stderr, workdir)
            if not text.strip():
                raise self._error(LLMErrorCategory.INVALID_RESPONSE, "returned an empty response")
            return LLMResponse(
                text=text,
                provider=self.provider,
                model=self.model or "cli-default",
                protocol=self.protocol.value,
                usage=usage,
                latency_ms=(perf_counter() - started) * 1000,
            )

    async def health(self) -> bool:
        try:
            executable = self._executable()
            with tempfile.TemporaryDirectory(prefix="yomiage-agent-cli-") as directory:
                returncode, stdout, _ = await self._run(
                    self._health_argv(executable), "", Path(directory), _HEALTH_TIMEOUT_SECONDS
                )
        except LLMError:
            return False
        return self._health_ok(returncode, stdout)


class ClaudeCliTransport(AgentCliTransport):
    """Claude Code の ``claude -p``。組み込みツールと MCP を無効にして起動する。"""

    def _argv(self, executable: str, request: LLMRequest, workdir: Path) -> list[str]:
        argv = [
            executable,
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--setting-sources",
            "",
            "--system-prompt",
            _system_prompt(request),
        ]
        if self.model:
            argv += ["--model", self.model]
        schema = _object_schema(request)
        if schema is not None:
            argv += ["--json-schema", json.dumps(schema, ensure_ascii=False)]
        return argv + list(self.extra_args)

    def _parse(
        self, returncode: int, stdout: str, stderr: str, workdir: Path
    ) -> tuple[str, LLMUsage]:
        try:
            payload = json.loads(stdout)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            if returncode != 0:
                category = _category_from_text(stderr[-2000:]) or LLMErrorCategory.UNKNOWN
                raise self._error(category, f"exited with status {returncode}")
            raise self._error(LLMErrorCategory.INVALID_RESPONSE, "returned non-JSON output")
        result = payload.get("result")
        if returncode != 0 or payload.get("is_error"):
            category = (
                _category_from_status(payload.get("api_error_status"))
                or _category_from_text(result if isinstance(result, str) else "")
                or LLMErrorCategory.UNKNOWN
            )
            raise self._error(category, "reported an error")
        structured = payload.get("structured_output")
        if structured is not None:
            text = json.dumps(structured, ensure_ascii=False)
        elif isinstance(result, str):
            text = result
        else:
            raise self._error(LLMErrorCategory.INVALID_RESPONSE, "response has no result")
        raw = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        cached = int(raw.get("cache_read_input_tokens", 0) or 0)
        usage = LLMUsage(
            input_tokens=int(raw.get("input_tokens", 0) or 0)
            + int(raw.get("cache_creation_input_tokens", 0) or 0)
            + cached,
            output_tokens=int(raw.get("output_tokens", 0) or 0),
            cached_input_tokens=cached,
        )
        return text, usage

    def _health_argv(self, executable: str) -> list[str]:
        return [executable, "auth", "status"]

    def _health_ok(self, returncode: int, stdout: str) -> bool:
        if returncode != 0:
            return False
        try:
            payload = json.loads(stdout)
        except ValueError:
            return True
        return not isinstance(payload, dict) or payload.get("loggedIn") is not False


class CodexCliTransport(AgentCliTransport):
    """Codex CLI の ``codex exec``。

    ``-s read-only`` だけではシェル実行とファイル読み取りが残るので、シェル系の feature も
    無効にする（2026-11-29、codex-cli 0.170.0 の実機で確認）。
    """

    _OUTPUT_FILE = "last-message.txt"
    _SCHEMA_FILE = "schema.json"

    def _argv(self, executable: str, request: LLMRequest, workdir: Path) -> list[str]:
        argv = [
            executable,
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "-s",
            "read-only",
            "--disable",
            "shell_tool",
            "--disable",
            "unified_exec",
            "--json",
            "-o",
            str(workdir / self._OUTPUT_FILE),
        ]
        if self.model:
            argv += ["-m", self.model]
        schema = _object_schema(request)
        if schema is not None:
            path = workdir / self._SCHEMA_FILE
            path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
            argv += ["--output-schema", str(path)]
        return argv + list(self.extra_args) + ["-"]

    def _stdin(self, request: LLMRequest) -> str:
        # system プロンプト用のフラグが無いので、プロンプトの先頭に置く。
        return f"{_system_prompt(request)}\n\n{request.prompt}"

    def _parse(
        self, returncode: int, stdout: str, stderr: str, workdir: Path
    ) -> tuple[str, LLMUsage]:
        usage = LLMUsage()
        errors: list[str] = []
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "turn.completed" and isinstance(event.get("usage"), dict):
                raw = event["usage"]
                usage = LLMUsage(
                    input_tokens=int(raw.get("input_tokens", 0) or 0),
                    output_tokens=int(raw.get("output_tokens", 0) or 0),
                    cached_input_tokens=int(raw.get("cached_input_tokens", 0) or 0),
                )
            elif kind in {"error", "turn.failed"}:
                errors.append(json.dumps(event, ensure_ascii=False))
        # stderr はプロンプトを復唱するので、CLI 自身のエラー行だけを分類に使う。
        errors += [line for line in stderr.splitlines() if line.startswith("ERROR")]
        if returncode != 0 or errors:
            category = _category_from_text("\n".join(errors)) or (
                LLMErrorCategory.INVALID_REQUEST if errors else LLMErrorCategory.UNKNOWN
            )
            raise self._error(category, "reported an error")
        try:
            text = (workdir / self._OUTPUT_FILE).read_text(encoding="utf-8")
        except OSError as exc:
            raise self._error(LLMErrorCategory.INVALID_RESPONSE, "wrote no final message") from exc
        return text, usage

    def _health_argv(self, executable: str) -> list[str]:
        return [executable, "login", "status"]


def create_agent_cli_transport(name: str, data: Mapping[str, Any]) -> AgentCliTransport:
    """provider 設定から CLI Transport を作る。"""

    provider_type = str(data.get("type"))
    transport_type = {"claude_cli": ClaudeCliTransport, "codex_cli": CodexCliTransport}.get(
        provider_type
    )
    if transport_type is None:
        raise ValueError(f"provider '{name}' is not an agent CLI provider: {provider_type}")
    extra_args = data.get("extra_args") or ()
    if isinstance(extra_args, str) or not isinstance(extra_args, Sequence):
        raise ValueError(f"provider '{name}' extra_args must be a list of strings")
    default_command = "claude" if provider_type == "claude_cli" else "codex"
    return transport_type(
        provider=name,
        command=str(data.get("command") or default_command),
        model=str(data.get("model") or ""),
        timeout_seconds=float(data.get("timeout_seconds", 180.0)),
        max_concurrency=int(data.get("max_concurrency", 1)),
        extra_args=extra_args,
    )


__all__ = [
    "AGENT_CLI_PROVIDER_TYPES",
    "AgentCliTransport",
    "ClaudeCliTransport",
    "CodexCliTransport",
    "create_agent_cli_transport",
]

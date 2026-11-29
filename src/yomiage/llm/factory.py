"""設定からLLMServiceを構築するcomposition helper。"""

from __future__ import annotations

import ipaddress
import warnings
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from loguru import logger

from .catalog import protocol_for_model
from .protocols import LLMProtocol, LLMTransport
from .service import TASK_ALIASES, LLMService
from .transports.agent_cli import AGENT_CLI_PROVIDER_TYPES, create_agent_cli_transport
from .transports.chat_completions import ChatCompletionsTransport
from .transports.gemini import GeminiTransport
from .transports.messages import MessagesTransport
from .transports.ollama import OllamaTransport
from .transports.responses import ResponsesTransport

DEFAULT_LOCAL_MODEL = "Qwen3.8-27B"
_legacy_warning_emitted = False


def _secret(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter else value)


def normalize_llm_config(config: Mapping[str, Any] | Any) -> dict[str, Any]:
    """新形式を返し、旧ollama形式を互換Providerへ一度だけ変換する。"""

    if hasattr(config, "to_legacy_dict"):
        config = config.to_legacy_dict()
    if not isinstance(config, Mapping):
        raise ValueError("LLM configuration must be a mapping")
    llm = config.get("llm")
    if isinstance(llm, Mapping) and isinstance(llm.get("providers"), Mapping):
        return dict(llm)
    legacy = config.get("ollama")
    if not isinstance(legacy, Mapping) and isinstance(llm, Mapping):
        legacy = llm
    if isinstance(legacy, Mapping):
        global _legacy_warning_emitted
        if not _legacy_warning_emitted:
            logger.warning(
                "legacy 'ollama' LLM configuration is deprecated; use llm.providers"
            )
            _legacy_warning_emitted = True
        warnings.warn(
            "legacy 'ollama' LLM configuration is deprecated; use llm.providers",
            DeprecationWarning,
            stacklevel=3,
        )
        provider = {
            "type": "ollama_legacy",
            "base_url": legacy.get("url", "http://localhost:11434"),
            "model": legacy.get("model", "qwen3.5:9b"),
            "protocol": "ollama_chat",
        }
        return {
            "providers": {"local": provider},
            "routes": {"default": {"provider": "local"}},
            "fallback": {"order": ["local"], "on": ["unavailable", "timeout"]},
            "limits": {},
        }
    return {
        "providers": {
            "local": {
                "type": "llama_cpp",
                "base_url": "http://127.0.0.1:8080/v1",
                "model": DEFAULT_LOCAL_MODEL,
                "protocol": "chat_completions",
            }
        },
        "routes": {"default": {"provider": "local"}},
        "fallback": {"order": ["local"]},
        "limits": {},
    }


def _transport(
    name: str,
    data: Mapping[str, Any],
    *,
    opencode_session_id: str | None = None,
) -> LLMTransport:
    provider_type = str(data.get("type", "llama_cpp"))
    if provider_type in AGENT_CLI_PROVIDER_TYPES:
        return create_agent_cli_transport(name, data)
    model = str(data.get("model") or DEFAULT_LOCAL_MODEL)
    base_url = str(data.get("base_url") or data.get("url") or "").rstrip("/")
    api_key = _secret(data.get("api_key"))
    # 27B級の一部CPU offloadでは長い構造化出力が120秒を超える。cloudは短い
    # timeoutを維持し、標準local providerだけ十分な生成時間を確保する。
    default_timeout = 600.0 if provider_type == "llama_cpp" else 120.0
    timeout = float(data.get("timeout_seconds", default_timeout))
    common = {
        "provider": name,
        "model": model,
        "base_url": base_url,
        "api_key": api_key,
        "timeout_seconds": timeout,
    }
    if provider_type == "opencode_go":
        common["opencode_session_id"] = opencode_session_id or str(uuid4())
    if provider_type in {"ollama", "ollama_legacy"}:
        return OllamaTransport(**common)
    if provider_type == "gemini":
        return GeminiTransport(
            provider=name,
            model=model,
            api_key=api_key,
            timeout_seconds=timeout,
        )
    protocol_value = str(data.get("protocol", "auto"))
    if protocol_value == "auto":
        if provider_type != "opencode_go":
            raise ValueError(f"provider '{name}' requires an explicit protocol")
        protocol = protocol_for_model(model)
    else:
        protocol = LLMProtocol(protocol_value)
    if provider_type == "opencode_go":
        common["base_url"] = opencode_go_endpoint(base_url, protocol)
    if protocol == LLMProtocol.CHAT_COMPLETIONS:
        return ChatCompletionsTransport(**common)
    if protocol == LLMProtocol.RESPONSES:
        return ResponsesTransport(**common)
    if protocol == LLMProtocol.MESSAGES:
        return MessagesTransport(**common)
    raise ValueError(f"unsupported protocol for provider '{name}': {protocol}")


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().lower().rstrip(".")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _reject_agent_cli_on_external_bind(
    config: Mapping[str, Any] | Any, provider_data: Mapping[str, Any]
) -> None:
    """非 loopback bind の API では、定額契約の CLI provider を使わせない。

    契約者本人以外の要求で定額契約を消費しないための境界（ADR-0004）。
    """

    if hasattr(config, "to_legacy_dict"):
        config = config.to_legacy_dict()
    server = config.get("server") if isinstance(config, Mapping) else None
    host = server.get("host") if isinstance(server, Mapping) else None
    if not isinstance(host, str) or not host.strip() or _is_loopback_host(host):
        return
    enabled = sorted(
        str(name)
        for name, data in provider_data.items()
        if isinstance(data, Mapping)
        and data.get("enabled", True)
        and str(data.get("type")) in AGENT_CLI_PROVIDER_TYPES
    )
    if enabled:
        raise ValueError(
            "agent CLI LLM providers cannot be used with a non-loopback API bind: "
            + ", ".join(enabled)
        )


#: OpenCode Go の API 形式ごとの接続先（``GET /models`` の ``api.*.base_url``）。
_OPENCODE_GO_PATHS = {
    LLMProtocol.CHAT_COMPLETIONS: "/openai/v1",
    LLMProtocol.RESPONSES: "/openai/v1",
    LLMProtocol.MESSAGES: "/anthropic/v1",
}


def opencode_go_endpoint(base_url: str, protocol: LLMProtocol) -> str:
    """``https://opencode.ai/inference/go`` に API 形式ごとの path を付ける。

    ``/v1`` で終わる URL（旧 ``https://opencode.ai/zen/go/v1`` や proxy）はそのまま使う。
    """

    base = base_url.rstrip("/")
    if base.endswith("/v1") or protocol not in _OPENCODE_GO_PATHS:
        return base
    return base + _OPENCODE_GO_PATHS[protocol]


def create_llm_service(
    config: Mapping[str, Any] | Any,
    *,
    metrics: Any | None = None,
    route_overrides: Mapping[str, str] | None = None,
) -> LLMService:
    """アプリケーション設定から共有LLMServiceを作成する。

    ``route_overrides`` は task 名から provider 名への上書きで、provider 比較のように一時的に
    経路を変えるときに使う。出力上限などの route 設定は元の値を引き継ぐ。
    """

    llm = normalize_llm_config(config)
    provider_data = llm.get("providers") or {}
    _reject_agent_cli_on_external_bind(config, provider_data)
    opencode_session_id = str(uuid4())
    transports = {
        str(name): _transport(
            str(name), data, opencode_session_id=opencode_session_id
        )
        for name, data in provider_data.items()
        if isinstance(data, Mapping) and data.get("enabled", True)
    }
    min_output_tokens = {
        str(name): int(data.get("min_output_tokens", 0))
        for name, data in provider_data.items()
        if isinstance(data, Mapping) and data.get("enabled", True)
    }
    context_tokens = {
        str(name): data["context_tokens"]
        for name, data in provider_data.items()
        if isinstance(data, Mapping)
        and data.get("enabled", True)
        and type(data.get("context_tokens")) is int
    }
    fallback = llm.get("fallback") or {}
    limits = llm.get("limits") or {}
    routes = dict(llm.get("routes") or {})
    for task, provider in (route_overrides or {}).items():
        task = TASK_ALIASES.get(task, task)
        if provider not in transports:
            raise ValueError(f"route override for '{task}' names a disabled provider: {provider}")
        legacy = [old for old, new in TASK_ALIASES.items() if new == task]
        base = next(
            (routes[name] for name in (task, *legacy) if name in routes),
            routes.get("default") or {},
        )
        routes[str(task)] = {**base, "provider": provider}
    return LLMService(
        transports,
        routes=routes,
        fallback_order=fallback.get("order") or tuple(transports),
        fallback_on=fallback.get("on")
        or fallback.get(True)
        or ("unavailable", "timeout", "rate_limit"),
        max_retries=int(limits.get("max_retries", 2)),
        availability_ttl_seconds=float(limits.get("availability_ttl_seconds", 60)),
        max_requests_per_job=int(limits.get("max_requests_per_job", 100)),
        max_input_tokens_per_job=int(limits.get("max_input_tokens_per_job", 500_000)),
        min_output_tokens_by_provider=min_output_tokens,
        context_tokens_by_provider=context_tokens,
        context_safety_ratio=float(limits.get("context_safety_ratio", 0.8)),
        metrics=metrics,
    )


__all__ = ["DEFAULT_LOCAL_MODEL", "create_llm_service", "normalize_llm_config"]

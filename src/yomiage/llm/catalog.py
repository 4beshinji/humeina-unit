"""OpenCode GoのモデルIDとAPI形式のcatalog。"""

from __future__ import annotations

from .protocols import LLMProtocol

# OpenCode Go の GET /models（2026-11-29 取得）の text model。API 形式は各 model の native API。
# 一覧から消えた model（kimi-k2.6 は 410 deprecated、deepseek-v4-flash は Go に無い）は
# 載せない。
# 未知モデルは /models のmetadataまたは明示protocolで解決する。
OPENCODE_GO_PROTOCOLS: dict[str, LLMProtocol] = {
    "deepseek-v4.1-flash": LLMProtocol.CHAT_COMPLETIONS,
    "deepseek-v4-pro": LLMProtocol.CHAT_COMPLETIONS,
    "glm-5.3": LLMProtocol.CHAT_COMPLETIONS,
    "glm-5.3-flash": LLMProtocol.CHAT_COMPLETIONS,
    "grok-4.7": LLMProtocol.RESPONSES,
    "muse-spark-1.2-contributor": LLMProtocol.RESPONSES,
    "muse-spark-1.3-contributor": LLMProtocol.RESPONSES,
    "gpt-5.6-luna": LLMProtocol.RESPONSES,
    "gpt-6-luna": LLMProtocol.RESPONSES,
    "claude-haiku-5-5": LLMProtocol.MESSAGES,
    "hy3": LLMProtocol.CHAT_COMPLETIONS,
    "hy4": LLMProtocol.CHAT_COMPLETIONS,
    "hy4-preview": LLMProtocol.CHAT_COMPLETIONS,
    "hy4-flash-free": LLMProtocol.CHAT_COMPLETIONS,
    "kimi-k2.7-code": LLMProtocol.CHAT_COMPLETIONS,
    "kimi-k3": LLMProtocol.CHAT_COMPLETIONS,
    "kimi-k3.1-pro": LLMProtocol.CHAT_COMPLETIONS,
    "mimo-v2.6-flash": LLMProtocol.CHAT_COMPLETIONS,
    "mimo-v2.6-pro": LLMProtocol.CHAT_COMPLETIONS,
    "minimax-m3": LLMProtocol.MESSAGES,
    "minimax-m3.1-flash": LLMProtocol.CHAT_COMPLETIONS,
    "step-5-preview": LLMProtocol.CHAT_COMPLETIONS,
    "beam-free": LLMProtocol.CHAT_COMPLETIONS,
    "iceman-contributor-free": LLMProtocol.CHAT_COMPLETIONS,
    "hungerg-free": LLMProtocol.CHAT_COMPLETIONS,
    "longcat-2.5": LLMProtocol.CHAT_COMPLETIONS,
    "qwen4-max": LLMProtocol.MESSAGES,
    "qwen3.8-max": LLMProtocol.MESSAGES,
    "qwen3.8-flash": LLMProtocol.MESSAGES,
    "qwen3.7-plus": LLMProtocol.MESSAGES,
}


def protocol_for_model(model: str, override: str = "auto") -> LLMProtocol:
    """明示設定を優先し、autoでは既知catalogを参照する。"""

    if override != "auto":
        return LLMProtocol(override)
    model_id = model.removeprefix("opencode-go/")
    try:
        return OPENCODE_GO_PROTOCOLS[model_id]
    except KeyError as exc:
        raise ValueError(
            f"OpenCode Go model '{model_id}' is not in the protocol catalog; "
            "set protocol explicitly"
        ) from exc


__all__ = ["OPENCODE_GO_PROTOCOLS", "protocol_for_model"]

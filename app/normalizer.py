from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Iterable


USER_ROLES = {"user", "human", "end_user"}
NON_USER_ROLES = {"system", "assistant", "tool", "developer", "function", "model"}


def _as_nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value >= 0:
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _number_from(mapping: dict[str, Any], *names: str) -> int | None:
    normalized = {re.sub(r"[^a-z0-9]", "", str(key).lower()): value for key, value in mapping.items()}
    for name in names:
        value = normalized.get(re.sub(r"[^a-z0-9]", "", name.lower()))
        if (number := _as_nonnegative_int(value)) is not None:
            return number
    return None


def extract_token_usage(observation: dict[str, Any]) -> dict[str, int]:
    """Normalize Langfuse usage/usageDetails into the assessor's five fields."""
    usage = observation.get("usageDetails") or observation.get("usage") or {}
    if not isinstance(usage, dict):
        usage = {}
    input_details = usage.get("inputDetails") or usage.get("input_details") or {}
    output_details = usage.get("outputDetails") or usage.get("output_details") or {}
    if not isinstance(input_details, dict):
        input_details = {}
    if not isinstance(output_details, dict):
        output_details = {}

    non_cached_input_tokens = _number_from(usage, "input", "inputTokens", "input_tokens", "promptTokens", "prompt_tokens") or 0
    cached_input_tokens = (
        _number_from(usage, "cacheRead", "cacheReadInputTokens", "cachedInputTokens", "cached_input_tokens", "input_cached_tokens")
        or _number_from(input_details, "cacheRead", "cacheReadInputTokens", "cached", "cachedInputTokens")
        or 0
    )
    output_tokens = _number_from(usage, "output", "outputTokens", "output_tokens", "completionTokens", "completion_tokens") or 0
    reasoning_output_tokens = (
        _number_from(usage, "reasoning", "reasoningTokens", "reasoningOutputTokens", "reasoning_output_tokens", "output_reasoning_tokens")
        or _number_from(output_details, "reasoning", "reasoningTokens", "reasoningOutputTokens")
        or 0
    )
    total_tokens = _number_from(usage, "total", "totalTokens", "total_tokens")
    if total_tokens is None:
        total_tokens = non_cached_input_tokens + cached_input_tokens + output_tokens + reasoning_output_tokens
    return {
        # Langfuse's `input` is often uncached input, while assessor's input
        # telemetry is total input and exposes cache as its subset separately.
        "input_tokens": non_cached_input_tokens + cached_input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "output_tokens": output_tokens,
        "reasoning_output_tokens": reasoning_output_tokens,
        "total_tokens": total_tokens,
    }


def classify_tool(name: str, observation_type: str) -> str | None:
    """Map safe observation names to assessor process categories."""
    lowered = name.lower()
    kind = observation_type.lower()
    if kind not in {"tool", "span"} and "tool" not in kind and "function" not in kind:
        return None
    if any(token in lowered for token in ("apply_patch", "edit", "write", "patch", "create", "delete", "move", "replace")):
        return "change"
    if any(token in lowered for token in ("test", "pytest", "unittest", "verify", "lint", "build", "compile", "check")):
        return "test_verify"
    if any(token in lowered for token in ("read", "find", "search", "grep", "list", "inspect", "fetch", "open")):
        return "read_inspect"
    if any(token in lowered for token in ("shell", "exec", "terminal", "command", "bash", "zsh", "powershell")):
        return "shell"
    if any(token in lowered for token in ("agent", "thread", "handoff", "spawn")):
        return "agent"
    if "skill" in lowered:
        return "skill"
    if any(token in lowered for token in ("web", "browser", "mcp")):
        return "web_mcp"
    return "other"


def observation_status(observation: dict[str, Any]) -> str:
    """Return a conservative outcome classification without interpreting output text."""
    level = str(observation.get("level") or "").lower()
    status = str(observation.get("status") or observation.get("statusMessage") or "").lower()
    if level in {"error", "fatal"} or any(word in status for word in ("error", "failed", "failure", "timeout")):
        return "failed"
    if level in {"default", "debug", "warning", ""} and not status:
        return "unknown"
    if any(word in status for word in ("success", "completed", "ok")):
        return "succeeded"
    return "unknown"


def _first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return None


def _content_to_text(value: Any) -> str:
    """Return text only; avoid inventing text from opaque tool payloads."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in {"text", "input_text"}:
                text = _content_to_text(item.get("text") or item.get("content"))
                if text:
                    parts.append(text)
        return "\n".join(parts).strip()
    if isinstance(value, dict):
        return _content_to_text(value.get("content") or value.get("text"))
    return ""


def _decode_json_if_structured(value: Any) -> Any:
    """Langfuse v2 returns I/O as raw strings even when callers sent JSON."""
    if not isinstance(value, str) or not value.lstrip().startswith(("{", "[")):
        return value
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return value
    return decoded if isinstance(decoded, (dict, list)) else value


def _messages_from_input(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))
    elif isinstance(value, dict):
        messages = value.get("messages") or value.get("input")
        if isinstance(messages, list):
            yield from (item for item in messages if isinstance(item, dict))


@dataclass(frozen=True)
class NormalizedPrompt:
    prompt_id: str
    observation_id: str
    trace_id: str
    session_id: str
    user_id: str
    content: str
    timestamp: str | None
    model: str | None
    metadata: dict[str, Any]
    source: str


def _trusted_codex_turn_input(observation: dict[str, Any], input_value: Any) -> str | None:
    """Recognize Codex telemetry's root user-turn input without trusting LLM copies.

    Codex's OpenTelemetry export currently records a root AGENT observation named
    `Codex Turn`, whose input is the user's turn but does not carry `role=user`.
    We accept only the root source marked by both Codex turn/thread metadata.
    Generation observations in the same trace are deliberately excluded because
    they duplicate the prompt and can include transformed context.
    """
    metadata = observation.get("metadata")
    if not isinstance(metadata, dict):
        return None
    if str(observation.get("type") or "").upper() != "AGENT" or observation.get("name") != "Codex Turn":
        return None
    if not metadata.get("codex.turn_id") or not metadata.get("codex.thread_id"):
        return None
    return _content_to_text(input_value) or None


def extract_user_prompts(observation: dict[str, Any]) -> list[NormalizedPrompt]:
    """Extract only explicitly role-labelled user messages.

    A missing/unknown role is deliberately excluded. This keeps automatic system
    prompts, AI summaries, and tool output from polluting prompt analysis.
    """
    observation_id = str(_first(observation, "id", "observationId") or "")
    trace_id = str(_first(observation, "traceId", "trace_id") or "")
    session_id = str(_first(observation, "sessionId", "session_id") or "")
    user_id = str(_first(observation, "userId", "user_id") or "")
    metadata = observation.get("metadata") if isinstance(observation.get("metadata"), dict) else {}
    timestamp = _first(observation, "startTime", "start_time", "createdAt", "created_at")
    model = _first(observation, "model")
    input_value = _decode_json_if_structured(observation.get("input"))
    prompts: list[NormalizedPrompt] = []

    messages = list(_messages_from_input(input_value))
    if messages:
        for index, message in enumerate(messages):
            role = str(_first(message, "role", "type") or "").lower()
            if role not in USER_ROLES:
                continue
            content = _content_to_text(message)
            if content:
                prompts.append(
                    NormalizedPrompt(
                        prompt_id=f"{observation_id}:user:{index}",
                        observation_id=observation_id,
                        trace_id=trace_id,
                        session_id=session_id,
                        user_id=user_id,
                        content=content,
                        timestamp=timestamp,
                        model=model,
                        metadata=metadata,
                        source="explicit_role_message",
                    )
                )
        return prompts

    if trusted_content := _trusted_codex_turn_input(observation, input_value):
        return [
            NormalizedPrompt(
                prompt_id=f"{observation_id}:codex-turn:0",
                observation_id=observation_id,
                trace_id=trace_id,
                session_id=session_id,
                user_id=user_id,
                content=trusted_content,
                timestamp=timestamp,
                model=model,
                metadata=metadata,
                source="trusted_codex_turn_input",
            )
        ]

    role = str(
        _first(observation, "role")
        or _first(metadata, "role", "message_role", "source_role")
        or ""
    ).lower()
    if role not in USER_ROLES:
        return []
    content = _content_to_text(input_value)
    if not content:
        return []
    return [
        NormalizedPrompt(
            prompt_id=f"{observation_id}:user:0",
            observation_id=observation_id,
            trace_id=trace_id,
            session_id=session_id,
            user_id=user_id,
            content=content,
            timestamp=timestamp,
            model=model,
            metadata=metadata,
            source="explicit_role_observation",
        )
    ]


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)

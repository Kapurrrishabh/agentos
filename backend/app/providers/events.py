"""Normalize provider-specific ACP and Codex SDK events into canonical AgentOS event types."""

from __future__ import annotations

from typing import Any

from app.models.provider import NormalizedAgentEventType


def normalize_provider_event(
    provider_type: str,
    raw_event_type: str,
    payload: dict[str, Any] | None = None,
) -> NormalizedAgentEventType:
    """Map ACP or Codex SDK event identifiers onto `NormalizedAgentEventType`."""
    raw = raw_event_type.strip().lower()
    data = payload if isinstance(payload, dict) else {}

    # Explicit normalized passthrough
    for member in NormalizedAgentEventType:
        if raw == member.value:
            return member

    # Permission events (ACP or Codex)
    if "permission" in raw or data.get("permission") is not None:
        outcome = str(data.get("outcome", "")).lower()
        if outcome in {"selected", "allow", "allow_once", "granted"}:
            return NormalizedAgentEventType.PERMISSION_GRANTED
        if outcome in {"cancelled", "denied", "reject", "reject_once", "rejected"}:
            return NormalizedAgentEventType.PERMISSION_REJECTED
        return NormalizedAgentEventType.PERMISSION_REQUESTED

    # Cancellations / interrupts
    if any(tok in raw for tok in ("cancel", "interrupt")):
        return NormalizedAgentEventType.CANCELLATION

    # Errors
    if "error" in raw or raw == "failed":
        return NormalizedAgentEventType.ERROR

    # Usage updates
    if "usage" in raw or "tokenusage" in raw:
        return NormalizedAgentEventType.USAGE_UPDATED

    # Session lifecycle
    if raw in {"thread/started", "session/new", "session_started", "session_info_update"}:
        return NormalizedAgentEventType.SESSION_STARTED

    # Turn lifecycle
    if raw in {"turn/started", "turn_started"}:
        return NormalizedAgentEventType.TURN_STARTED
    if raw in {"turn/completed", "turn_completed", "end_turn"}:
        return NormalizedAgentEventType.TURN_COMPLETED

    # Streaming text
    if raw in {
        "agent_message_chunk",
        "agent_message",
        "agent_thought_chunk",
        "item/agentmessage/delta",
        "text_delta",
    }:
        return NormalizedAgentEventType.TEXT_DELTA

    # File / command hints inside tool updates or item payloads
    kind = str(data.get("kind", "")).lower()
    summary = str(data.get("summary", "")).lower()
    update = data.get("update")
    if isinstance(update, dict):
        kind = kind or str(update.get("kind", "")).lower()
        status = str(update.get("status", "")).lower()
    else:
        status = str(data.get("status", "")).lower()

    if "file" in raw or kind in {"edit", "write"} or "filechange" in summary:
        return NormalizedAgentEventType.FILE_CHANGED

    if kind == "execute" or "commandexecution" in summary or "command" in raw:
        if status in {"completed", "failed", "done"} or raw.endswith("/completed"):
            return NormalizedAgentEventType.COMMAND_COMPLETED
        return NormalizedAgentEventType.COMMAND_STARTED

    # Generic tool invocation
    if "tool_call" in raw or raw in {"item/started", "item/completed", "tool_requested"}:
        return NormalizedAgentEventType.TOOL_REQUESTED

    return NormalizedAgentEventType.TEXT_DELTA

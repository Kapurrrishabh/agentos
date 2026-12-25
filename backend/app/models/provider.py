import json
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class QuotaConfidence(StrEnum):
    VERIFIED = "VERIFIED"
    OBSERVED = "OBSERVED"
    ESTIMATED = "ESTIMATED"
    MANUAL = "MANUAL"
    UNKNOWN = "UNKNOWN"


class CapabilityState(StrEnum):
    VERIFIED = "VERIFIED"
    SUPPORTED_UNTESTED = "SUPPORTED_UNTESTED"
    UNSUPPORTED = "UNSUPPORTED"
    BLOCKED_BY_POLICY = "BLOCKED_BY_POLICY"
    UNKNOWN = "UNKNOWN"


class NormalizedAgentEventType(StrEnum):
    SESSION_STARTED = "session_started"
    TURN_STARTED = "turn_started"
    TEXT_DELTA = "text_delta"
    TOOL_REQUESTED = "tool_requested"
    PERMISSION_REQUESTED = "permission_requested"
    PERMISSION_GRANTED = "permission_granted"
    PERMISSION_REJECTED = "permission_rejected"
    FILE_CHANGED = "file_changed"
    COMMAND_STARTED = "command_started"
    COMMAND_COMPLETED = "command_completed"
    USAGE_UPDATED = "usage_updated"
    TURN_COMPLETED = "turn_completed"
    ERROR = "error"
    CANCELLATION = "cancellation"
    UNKNOWN = "unknown"


class AccountAuthInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authenticated: bool
    auth_type: str = "unknown"
    plan_type: str | None = None
    entitlement_notes: str | None = None
    uses_api_key: bool = False


class CodingAgentCapabilityMatrix(BaseModel):
    """Independent per-capability states kept separate from provider health status."""

    model_config = ConfigDict(extra="forbid")

    authentication: CapabilityState = CapabilityState.UNKNOWN
    session_creation: CapabilityState = CapabilityState.UNKNOWN
    streaming: CapabilityState = CapabilityState.UNKNOWN
    file_read: CapabilityState = CapabilityState.UNKNOWN
    file_write: CapabilityState = CapabilityState.UNKNOWN
    tool_calling: CapabilityState = CapabilityState.UNKNOWN
    shell_execution: CapabilityState = CapabilityState.UNKNOWN
    permission_requests: CapabilityState = CapabilityState.UNKNOWN
    structured_output: CapabilityState = CapabilityState.UNKNOWN
    usage_reporting: CapabilityState = CapabilityState.UNKNOWN
    cancellation: CapabilityState = CapabilityState.UNKNOWN
    session_resume: CapabilityState = CapabilityState.UNKNOWN
    context_capacity: CapabilityState = CapabilityState.UNKNOWN
    model_availability: CapabilityState = CapabilityState.UNKNOWN
    workspace_support: CapabilityState = CapabilityState.UNKNOWN
    sandbox_controls: CapabilityState = CapabilityState.UNKNOWN
    context_window_tokens: int | None = None


class ProviderHealth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    executable_path: str | None = None
    version: str | None = None
    message: str | None = None


class ProviderCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supports_sessions: bool = False
    supports_resume: bool = False
    supports_streaming: bool = False
    supports_cancellation: bool = False
    supports_usage: bool = False
    transport: str = "unknown"
    supports_file_edits: bool = False
    supports_command_execution: bool | None = None
    supports_cold_resume: bool = False
    known_limitations: tuple[str, ...] = ()
    capability_matrix: CodingAgentCapabilityMatrix | None = None
    tools: tuple[str, ...] = ()


class ProviderAvailability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    healthy: bool
    authenticated: bool
    active_sessions: int = Field(ge=0)
    available_slots: int = Field(ge=0)
    quota_status: str = "UNKNOWN"


class TokenCounts(BaseModel):
    """Token counts for one turn. A count the provider did not return stays ``None``."""

    model_config = ConfigDict(extra="forbid")

    input_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reasoning_output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


_TOKEN_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens"),
    "cached_input_tokens": ("cached_input_tokens", "cachedInputTokens", "cachedReadTokens"),
    "output_tokens": ("output_tokens", "outputTokens", "completion_tokens", "completionTokens"),
    "reasoning_output_tokens": (
        "reasoning_output_tokens",
        "reasoningOutputTokens",
        "thoughtTokens",
    ),
    "total_tokens": ("total_tokens", "totalTokens"),
}


def _plain_mapping(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True)
    if hasattr(value, "__dict__"):
        return dict(vars(value))
    return None


def extract_token_counts(raw: Any) -> TokenCounts | None:
    """Return recognized provider-returned counts, or ``None`` when there are none.

    Codex reports ``{"last": ..., "total": ...}``. ``total`` accumulates across the thread, and
    ``last`` is only its latest request to the model. ``of_one_turn`` puts a whole turn there.
    """
    data = _plain_mapping(raw)
    if data is None:
        return None
    for nested in ("last", "total"):
        inner = _plain_mapping(data.get(nested)) if data.get(nested) is not None else None
        if inner is not None:
            data = inner
            break
    found: dict[str, int] = {}
    for field, aliases in _TOKEN_KEY_ALIASES.items():
        for alias in aliases:
            count = data.get(alias)
            if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                found[field] = count
                break
    return TokenCounts(**found) if found else None


_REPORTED = ("last", "total")


def of_one_turn(first: Any, final: Any) -> dict[str, Any] | None:
    """What a turn of Codex used, from its first and its last report.

    A turn can ask the model several times. What the thread had used before is the first total
    without the first request.
    """
    start, end = _plain_mapping(first), _plain_mapping(final)
    counts = []
    for report in (start, end):
        last_request, thread = (extract_token_counts((report or {}).get(k)) for k in _REPORTED)
        if last_request is None or thread is None:
            return end  # Another form of report. It is read as it is.
        counts.append((last_request.model_dump(), thread.model_dump()))
    (last, total), (_last, whole) = counts
    used = {
        name: max(0, whole[name] - (total[name] or 0) + (last[name] or 0))
        for name in whole
        if whole[name] is not None
    }
    return {"last": used, "total": (end or {}).get("total")}


# What a token counts, compared with one of new input: (input it has just seen, output). Taken from
# the rate card of Codex, and confirmed by what 109 requests took from the quota of an account.
_COUNTS_AS = {"codex": (0.1, 5.0)}


def quota_units(agent: str, tokens: dict[str, Any] | None) -> int | None:
    """What a turn takes from the quota. ``None`` where nobody knows how the agent counts."""
    known, counts = _COUNTS_AS.get(agent), tokens or {}
    given, said = counts.get("input_tokens"), counts.get("output_tokens")
    if known is None or not isinstance(given, int) or not isinstance(said, int):
        return None
    seen = min(given, counts.get("cached_input_tokens") or 0)
    return round(given - seen + known[0] * seen + known[1] * said)


class ProviderUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    usage_source: str
    usage_value: str | None = None
    tokens: TokenCounts | None = None
    quota_remaining: int | None = Field(default=None, ge=0)
    quota_confidence: QuotaConfidence = QuotaConfidence.UNKNOWN
    quota_status: str = "UNKNOWN"


def together(*spent: Any) -> ProviderUsage | None:
    """The tokens of several answers in one run. ``None`` where nobody reported any."""
    known = [item for item in spent if isinstance(item, ProviderUsage) and item.tokens is not None]
    if not known:
        return next((item for item in spent if isinstance(item, ProviderUsage)), None)
    sums: dict[str, int] = {}
    for item in known:
        assert item.tokens is not None
        for name, count in item.tokens.model_dump().items():
            if count is not None:
                sums[name] = sums.get(name, 0) + count
    whole = known[-1].model_copy(update={"tokens": TokenCounts(**sums)})
    if len(known) < len(spent):  # One answer did not say what it cost.
        return whole.model_copy(update={"quota_status": "TOKEN_USAGE_INCOMPLETE"})
    return whole


def observed_provider_usage(source: str, raw: Any) -> ProviderUsage:
    """Label usage OBSERVED only when the provider returned a recognized token count."""
    tokens = extract_token_counts(raw)
    if tokens is None:
        return ProviderUsage(usage_source=source)
    return ProviderUsage(
        usage_source=source,
        usage_value=json.dumps(_plain_mapping(raw), sort_keys=True, default=str),
        tokens=tokens,
        quota_confidence=QuotaConfidence.OBSERVED,
        quota_status="TOKEN_USAGE_OBSERVED_NOT_REMAINING_QUOTA",
    )


def serialize_provider_usage(usage: Any) -> dict[str, Any]:
    """Convert an adapter's usage value to the JSON stored in ``provider_turns.usage_json``.

    Missing or unrecognized usage is stored as explicit UNKNOWN, never as an empty object.
    """
    if isinstance(usage, ProviderUsage):
        return usage.model_dump(mode="json")
    if usage:
        return observed_provider_usage("provider-result", usage).model_dump(mode="json")
    return ProviderUsage(usage_source="provider-result").model_dump(mode="json")


class ProviderSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agentos_session_id: str
    provider_session_id: str | None = None
    status: str


class ProviderEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    event_type: str
    payload: dict[str, object] = Field(default_factory=dict)


class ProviderError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    retryable: bool = False
    quota_exhausted: bool = False


TurnStatus = Literal["completed", "cancelled", "refused", "limit_reached", "failed", "unknown"]


class ProviderExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output: str
    events: tuple[ProviderEvent, ...] = ()
    provider_turn_id: str | None = None
    usage: ProviderUsage | None = None
    # How the provider itself said the turn ended. A session process normally stays alive
    # between turns, so it has no exit code to judge a turn by.
    turn_status: TurnStatus = "unknown"
    exit_code: int | None = None
    error: str | None = None
    # The agent cannot work now, for example because of its quota. Another one can take over.
    unavailable: bool = False
    artifacts: tuple[dict[str, object], ...] = ()


def turn_succeeded(result: Any) -> bool:
    """Fail closed: succeed only on a reported completion or an explicit exit code of 0."""
    exit_code = getattr(result, "exit_code", None)
    if exit_code is not None and (type(exit_code) is not int or exit_code != 0):
        return False
    status = getattr(result, "turn_status", "unknown")
    if status == "completed":
        return True
    return status == "unknown" and exit_code == 0

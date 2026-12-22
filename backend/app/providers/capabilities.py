"""What each coding agent is said to support. The only place that declares it.

An installed program proves nothing about its abilities, so nothing here is ``VERIFIED`` for
being installed. Only the sign-in is, when a local check has confirmed it. What AgentOS itself
forbids is ``BLOCKED_BY_POLICY``, whatever the agent could do.
"""

from __future__ import annotations

from app.inference.free_models import is_api_senior
from app.models.provider import CapabilityState, CodingAgentCapabilityMatrix

CODEX_CONTEXT_TOKENS = 258_400
# Only what is named here is allowed, so that a new agent starts without these abilities.
# Codex cannot limit writes to the files of a task, so AgentOS runs it read-only.
_EDITS_FILES = frozenset({"antigravity", "copilot"})
_RUNS_SHELL = frozenset({"antigravity"})
_NO_PERMISSION_REQUESTS = frozenset({"codex"})
_RESUMES = frozenset({"codex"})
_REPORTS_USAGE = frozenset({"codex", "copilot"})


def can_edit_files(provider_type: str, available: bool) -> bool:
    return available and provider_type in _EDITS_FILES


def declared_capabilities(
    provider_type: str, *, available: bool, signed_in: bool | None = None
) -> CodingAgentCapabilityMatrix:
    if not available:
        missing = CapabilityState.UNSUPPORTED
        fields = CodingAgentCapabilityMatrix.model_fields
        return CodingAgentCapabilityMatrix(
            **{name: missing for name in fields if name != "context_window_tokens"}
        )
    untested, blocked = CapabilityState.SUPPORTED_UNTESTED, CapabilityState.BLOCKED_BY_POLICY
    unsupported, unknown = CapabilityState.UNSUPPORTED, CapabilityState.UNKNOWN
    codex = provider_type == "codex"
    # AgentOS reads and writes for an API model, so it can do exactly what AgentOS lets it.
    api = is_api_senior(provider_type)
    return CodingAgentCapabilityMatrix(
        authentication=CapabilityState.VERIFIED if signed_in else unknown,
        session_creation=untested,
        streaming=untested,
        file_read=untested,
        file_write=untested if api or provider_type in _EDITS_FILES else blocked,
        tool_calling=untested,
        shell_execution=untested if provider_type in _RUNS_SHELL else blocked,
        permission_requests=unsupported if provider_type in _NO_PERMISSION_REQUESTS else untested,
        structured_output=untested,
        usage_reporting=untested if api or provider_type in _REPORTS_USAGE else unknown,
        cancellation=untested,
        session_resume=untested if provider_type in _RESUMES else unsupported,
        context_capacity=untested if codex else unknown,
        model_availability=untested,
        workspace_support=untested,
        sandbox_controls=untested,
        context_window_tokens=CODEX_CONTEXT_TOKENS if codex else None,
    )

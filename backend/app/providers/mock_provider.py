from typing import Any

from app.models.provider import (
    ProviderAvailability,
    ProviderCapabilities,
    ProviderExecutionResult,
    ProviderHealth,
    ProviderSession,
    ProviderUsage,
    QuotaConfidence,
)
from app.providers.base import AgentProvider


class MockProvider(AgentProvider):
    def __init__(self) -> None:
        self._sessions: dict[str, str] = {}

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(status="HEALTHY", executable_path="mock://agentos", version="1")

    async def authenticate_status(self) -> bool:
        return True

    async def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            supports_sessions=True,
            supports_resume=True,
            supports_streaming=True,
            supports_cancellation=True,
            supports_usage=True,
        )

    async def get_availability(self) -> ProviderAvailability:
        return ProviderAvailability(
            healthy=True,
            authenticated=True,
            active_sessions=len(self._sessions),
            available_slots=max(0, 2 - len(self._sessions)),
            quota_status="UNKNOWN",
        )

    async def create_session(self, config: dict[str, Any]) -> ProviderSession:
        agentos_session_id = str(config["agentos_session_id"])
        provider_session_id = f"mock-session-{agentos_session_id}"
        self._sessions[provider_session_id] = agentos_session_id
        return ProviderSession(
            agentos_session_id=agentos_session_id,
            provider_session_id=provider_session_id,
            status="created",
        )

    async def resume_session(self, provider_session_id: str) -> ProviderSession:
        agentos_session_id = self._sessions[provider_session_id]
        return ProviderSession(
            agentos_session_id=agentos_session_id,
            provider_session_id=provider_session_id,
            status="running",
        )

    async def send_message(self, provider_session_id: str, message: str) -> ProviderExecutionResult:
        if provider_session_id not in self._sessions:
            raise KeyError(provider_session_id)
        return ProviderExecutionResult(
            output=f"Mock response to: {message}",
            provider_turn_id=f"mock-turn-{provider_session_id}",
        )

    async def get_events(self, provider_session_id: str):
        if provider_session_id not in self._sessions:
            return
        if False:
            yield {}

    async def cancel_session(self, provider_session_id: str) -> None:
        self._sessions.pop(provider_session_id, None)

    async def close_session(self, provider_session_id: str) -> None:
        self._sessions.pop(provider_session_id, None)

    async def get_usage(self) -> ProviderUsage:
        return ProviderUsage(
            usage_source="mock",
            usage_value=None,
            quota_remaining=None,
            quota_confidence=QuotaConfidence.UNKNOWN,
            quota_status="UNKNOWN",
        )

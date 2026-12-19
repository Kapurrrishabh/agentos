from abc import ABC, abstractmethod
from typing import Any

from app.models.provider import (
    ProviderAvailability,
    ProviderCapabilities,
    ProviderExecutionResult,
    ProviderHealth,
    ProviderSession,
    ProviderUsage,
)


class AgentProvider(ABC):
    @abstractmethod
    async def health_check(self) -> ProviderHealth:
        raise NotImplementedError

    @abstractmethod
    async def authenticate_status(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def get_capabilities(self) -> ProviderCapabilities:
        raise NotImplementedError

    @abstractmethod
    async def get_availability(self) -> ProviderAvailability:
        raise NotImplementedError

    @abstractmethod
    async def create_session(self, config: dict[str, Any]) -> ProviderSession:
        raise NotImplementedError

    @abstractmethod
    async def resume_session(self, provider_session_id: str) -> ProviderSession:
        raise NotImplementedError

    @abstractmethod
    async def send_message(self, provider_session_id: str, message: str) -> ProviderExecutionResult:
        raise NotImplementedError

    @abstractmethod
    async def get_events(self, provider_session_id: str):
        raise NotImplementedError

    @abstractmethod
    async def cancel_session(self, provider_session_id: str) -> None:
        raise NotImplementedError

    @abstractmethod
    async def close_session(self, provider_session_id: str) -> None:
        raise NotImplementedError

    @abstractmethod
    async def get_usage(self) -> ProviderUsage:
        raise NotImplementedError

import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from app.models.provider import (
    AccountAuthInfo,
    CodingAgentCapabilityMatrix,
    ProviderAvailability,
    ProviderCapabilities,
    ProviderExecutionResult,
    ProviderHealth,
    ProviderSession,
    ProviderUsage,
)


class AgentProvider(ABC):
    """Unified Senior Coding Agent contract (`SeniorAgentInterface` / `CodingAgentBackend`)."""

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

    async def get_account_auth(self) -> AccountAuthInfo:
        """Report authentication state and account entitlement without fabricating details."""
        return AccountAuthInfo(authenticated=await self.authenticate_status())

    async def get_capability_matrix(self) -> CodingAgentCapabilityMatrix:
        """Return explicit independent per-capability states for routing decisions."""
        caps = await self.get_capabilities()
        if caps.capability_matrix is not None:
            return caps.capability_matrix
        return CodingAgentCapabilityMatrix()

    async def inspect_workspace_diff(self, cwd: str) -> dict[str, object]:
        """Inspect read-only Git status and diff for the active workspace."""
        root = Path(cwd).resolve()
        if not (root / ".git").exists():
            return {"is_git": False, "status": "", "diff": ""}
        status = subprocess.run(
            ["git", "status", "--short"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        diff = subprocess.run(
            ["git", "diff"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        return {
            "is_git": True,
            "status": status.stdout.strip(),
            "diff": diff.stdout,
        }

    def get_last_exit_status(self, provider_session_id: str) -> int | None:
        """Return last observed native subprocess exit code for a session, if applicable."""
        return None


# Canonical aliases matching Phase 1A naming.
SeniorAgentInterface = AgentProvider
CodingAgentBackend = AgentProvider

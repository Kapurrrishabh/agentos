import asyncio
from pathlib import Path
from typing import Any

from app.models.provider import (
    AccountAuthInfo,
    CapabilityState,
    CodingAgentCapabilityMatrix,
    ProviderAvailability,
    ProviderCapabilities,
    ProviderExecutionResult,
    ProviderHealth,
    ProviderSession,
    ProviderUsage,
    QuotaConfidence,
)
from app.providers.acp_client import (
    ACPError,
    ACPTransport,
    acp_event_text,
    normalize_acp_event,
)
from app.providers.base import AgentProvider
from app.providers.events import normalize_provider_event
from app.providers.executable import find_provider_executable


class CopilotACPProvider(AgentProvider):
    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable or find_provider_executable("copilot")
        self._transports: dict[str, tuple[ACPTransport, str]] = {}
        self._last_exit_codes: dict[str, int | None] = {}

    async def health_check(self) -> ProviderHealth:
        if self.executable is None:
            return ProviderHealth(status="OFFLINE", message="copilot executable not found")
        try:
            process = await asyncio.create_subprocess_exec(
                self.executable,
                "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            output, _ = await asyncio.wait_for(process.communicate(), timeout=15)
        except (FileNotFoundError, TimeoutError, OSError) as exc:
            return ProviderHealth(
                status="OFFLINE", executable_path=self.executable, message=str(exc)
            )
        version = (
            output.decode("utf-8", errors="replace").strip().splitlines()[0] if output else None
        )
        return ProviderHealth(
            status="HEALTHY" if process.returncode == 0 else "DEGRADED",
            executable_path=self.executable,
            version=version,
        )

    async def authenticate_status(self) -> bool:
        if self.executable is None:
            return False
        transport = ACPTransport(self.executable, ("--acp", "--stdio"), cwd=str(Path.cwd()))
        try:
            await asyncio.wait_for(transport.initialize(), timeout=15)
            return True
        except (ACPError, OSError, TimeoutError):
            return False
        finally:
            await transport.close()

    async def get_account_auth(self) -> AccountAuthInfo:
        ok = await self.authenticate_status()
        return AccountAuthInfo(
            authenticated=ok,
            auth_type="github_copilot_cli" if ok else "unknown",
            entitlement_notes="ACP public preview; remaining subscription quota UNKNOWN",
            uses_api_key=False,
        )

    async def get_capability_matrix(self) -> CodingAgentCapabilityMatrix:
        avail = (
            CapabilityState.VERIFIED if self.executable is not None else CapabilityState.UNSUPPORTED
        )
        return CodingAgentCapabilityMatrix(
            authentication=avail,
            session_creation=avail,
            streaming=avail,
            file_read=avail,
            file_write=avail,
            tool_calling=avail,
            shell_execution=CapabilityState.BLOCKED_BY_POLICY,
            permission_requests=avail,
            structured_output=CapabilityState.SUPPORTED_UNTESTED,
            usage_reporting=CapabilityState.UNKNOWN,
            cancellation=CapabilityState.SUPPORTED_UNTESTED
            if self.executable
            else CapabilityState.UNSUPPORTED,
            session_resume=CapabilityState.UNSUPPORTED,
            context_capacity=CapabilityState.UNKNOWN,
            model_availability=CapabilityState.SUPPORTED_UNTESTED
            if self.executable
            else CapabilityState.UNSUPPORTED,
            workspace_support=avail,
            sandbox_controls=avail,
        )

    async def get_capabilities(self) -> ProviderCapabilities:
        matrix = await self.get_capability_matrix()
        return ProviderCapabilities(
            supports_sessions=self.executable is not None,
            supports_resume=True,
            supports_streaming=True,
            supports_cancellation=True,
            supports_usage=True,
            transport="acp_stdio",
            supports_file_edits=self.executable is not None,
            supports_command_execution=False,
            supports_cold_resume=False,
            known_limitations=(
                "shell intentionally denied (--deny-tool=shell) under write-scoped sessions",
                "remaining subscription quota is UNKNOWN",
                "cold-restart resume unsupported (process must stay attached)",
            ),
            capability_matrix=matrix,
        )

    async def get_availability(self) -> ProviderAvailability:
        health = await self.health_check()
        return ProviderAvailability(
            healthy=health.status == "HEALTHY",
            authenticated=await self.authenticate_status(),
            active_sessions=len(self._transports),
            available_slots=max(0, 2 - len(self._transports)),
            quota_status="UNKNOWN",
        )

    async def create_session(self, config: dict[str, Any]) -> ProviderSession:
        if self.executable is None:
            raise ACPError("copilot executable not found")
        cwd = str(config.get("cwd") or Path.cwd())
        agentos_session_id = str(config["agentos_session_id"])
        args = ["--acp", "--stdio"]
        allowed_write_root = config.get("allowed_write_root")
        if isinstance(allowed_write_root, str):
            allowed_write_root = str(Path(allowed_write_root).resolve())
            args.extend(
                [
                    f"--allow-tool=write({allowed_write_root}/**)",
                    "--deny-tool=shell",
                    "--disallow-temp-dir",
                ]
            )
        transport = ACPTransport(
            self.executable,
            tuple(args),
            cwd=cwd,
            approval_resolver=config.get("approval_resolver"),
            request_timeout_seconds=float(config.get("request_timeout_seconds", 120)),
        )
        await transport.initialize()
        result = await transport.new_session(cwd)
        provider_session_id = str(result["sessionId"])
        self._transports[provider_session_id] = (transport, agentos_session_id)
        return ProviderSession(
            agentos_session_id=agentos_session_id,
            provider_session_id=provider_session_id,
            status="created",
        )

    async def resume_session(self, provider_session_id: str) -> ProviderSession:
        if provider_session_id not in self._transports:
            raise ACPError("Copilot process is not attached")
        _, agentos_session_id = self._transports[provider_session_id]
        return ProviderSession(
            agentos_session_id=agentos_session_id,
            provider_session_id=provider_session_id,
            status="running",
        )

    async def send_message(self, provider_session_id: str, message: str) -> ProviderExecutionResult:
        if provider_session_id not in self._transports:
            raise ACPError("Provider session not found")
        transport, _ = self._transports[provider_session_id]
        result = await transport.prompt(provider_session_id, message)
        events = []
        text_chunks: list[str] = []
        while True:
            try:
                message_event = transport.events.get_nowait()
            except asyncio.QueueEmpty:
                break
            normalized = normalize_acp_event(message_event)
            normalized["payload"]["normalized_type"] = normalize_provider_event(
                "copilot", normalized["event_type"], normalized["payload"]
            ).value
            events.append(normalized)
            text_chunks.append(acp_event_text(message_event))
        from app.models.provider import ProviderEvent

        return ProviderExecutionResult(
            output=str(result.get("response", result.get("output", ""))) or "".join(text_chunks),
            events=tuple(ProviderEvent.model_validate(event) for event in events),
            exit_code=transport.process.returncode if transport.process is not None else None,
        )

    async def get_events(self, provider_session_id: str):
        if provider_session_id not in self._transports:
            return
        transport, _ = self._transports[provider_session_id]
        while True:
            message = await transport.events.get()
            yield normalize_acp_event(message)

    async def cancel_session(self, provider_session_id: str) -> None:
        transport_entry = self._transports.get(provider_session_id)
        if transport_entry:
            await transport_entry[0].cancel(provider_session_id)

    async def close_session(self, provider_session_id: str) -> None:
        transport_entry = self._transports.pop(provider_session_id, None)
        if transport_entry:
            proc = transport_entry[0].process
            await transport_entry[0].close()
            self._last_exit_codes[provider_session_id] = (
                proc.returncode if proc is not None else None
            )

    def get_last_exit_status(self, provider_session_id: str) -> int | None:
        return self._last_exit_codes.get(provider_session_id)

    async def get_usage(self) -> ProviderUsage:
        return ProviderUsage(
            usage_source="not-available-from-provider-api",
            quota_confidence=QuotaConfidence.UNKNOWN,
            quota_status="UNKNOWN",
        )

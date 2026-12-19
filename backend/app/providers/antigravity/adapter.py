import asyncio
import json
from pathlib import Path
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
from app.providers.acp_client import (
    ACPError,
    ACPTransport,
    acp_event_text,
    normalize_acp_event,
)
from app.providers.base import AgentProvider
from app.providers.executable import find_provider_executable


class AntigravityACPProvider(AgentProvider):
    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable or find_provider_executable("agy")
        self._transports: dict[str, tuple[ACPTransport, str]] = {}

    async def health_check(self) -> ProviderHealth:
        if self.executable is None:
            return ProviderHealth(status="OFFLINE", message="agy executable not found")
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
        transport = ACPTransport(self.executable, ("acp",), cwd=str(Path.cwd()))
        try:
            await asyncio.wait_for(transport.initialize(), timeout=15)
            return True
        except (ACPError, OSError, TimeoutError):
            return False
        finally:
            await transport.close()

    async def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            supports_sessions=self.executable is not None,
            supports_resume=True,
            supports_streaming=True,
            supports_cancellation=True,
            supports_usage=False,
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
            raise ACPError("agy executable not found")
        cwd = str(config.get("cwd") or Path.cwd())
        agentos_session_id = str(config["agentos_session_id"])
        transport = ACPTransport(
            self.executable,
            ("acp",),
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
            raise ACPError("Antigravity process is not attached")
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
            events.append(normalize_acp_event(message_event))
            text_chunks.append(acp_event_text(message_event))
        from app.models.provider import ProviderEvent

        return ProviderExecutionResult(
            output=str(result.get("response", result.get("output", ""))) or "".join(text_chunks),
            events=tuple(ProviderEvent.model_validate(event) for event in events),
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
            await transport_entry[0].close()

    async def get_usage(self) -> ProviderUsage:
        if self.executable is None:
            return ProviderUsage(
                usage_source="agy-not-installed",
                quota_confidence=QuotaConfidence.UNKNOWN,
                quota_status="UNKNOWN",
            )
        try:
            help_process = await asyncio.create_subprocess_exec(
                self.executable,
                "usage",
                "--help",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            help_output, _ = await asyncio.wait_for(help_process.communicate(), timeout=15)
            if help_process.returncode != 0 or b"--json" not in help_output:
                return ProviderUsage(
                    usage_source="agy usage --json",
                    quota_confidence=QuotaConfidence.UNKNOWN,
                    quota_status="UNSUPPORTED_BY_INSTALLED_VERSION",
                )
            process = await asyncio.create_subprocess_exec(
                self.executable,
                "usage",
                "--json",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            output, _ = await asyncio.wait_for(process.communicate(), timeout=30)
            if process.returncode != 0:
                return ProviderUsage(
                    usage_source="agy usage --json",
                    quota_confidence=QuotaConfidence.UNKNOWN,
                    quota_status="UNKNOWN",
                )
            text_output = output.decode("utf-8").strip()
            if text_output:
                try:
                    payload = json.loads(text_output)
                except json.JSONDecodeError:
                    return ProviderUsage(
                        usage_source="agy usage --json",
                        usage_value=text_output,
                        quota_confidence=QuotaConfidence.OBSERVED,
                        quota_status="OBSERVED_TEXT_FALLBACK_NOT_JSON",
                    )
            else:
                text_process = await asyncio.create_subprocess_exec(
                    self.executable,
                    "usage",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                text_output, _ = await asyncio.wait_for(text_process.communicate(), timeout=30)
                raw_text = text_output.decode("utf-8").strip()
                if text_process.returncode != 0 or not raw_text:
                    return ProviderUsage(
                        usage_source="agy usage",
                        quota_confidence=QuotaConfidence.UNKNOWN,
                        quota_status="UNKNOWN",
                    )
                return ProviderUsage(
                    usage_source="agy usage",
                    usage_value=raw_text,
                    quota_confidence=QuotaConfidence.OBSERVED,
                    quota_status="OBSERVED_TEXT_FALLBACK",
                )
            return ProviderUsage(
                usage_source="agy usage --json",
                usage_value=json.dumps(payload, sort_keys=True),
                quota_confidence=QuotaConfidence.OBSERVED,
                quota_status="OBSERVED",
            )
        except (FileNotFoundError, TimeoutError, OSError, json.JSONDecodeError):
            return ProviderUsage(
                usage_source="agy usage --json",
                quota_confidence=QuotaConfidence.UNKNOWN,
                quota_status="UNKNOWN",
            )

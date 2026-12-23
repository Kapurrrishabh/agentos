import asyncio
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
    QuotaConfidence,
    observed_provider_usage,
)
from app.providers.acp_client import (
    ACPError,
    ACPTransport,
    acp_allow_once,
    acp_refuse,
    acp_turn_status,
    normalize_acp_event,
)
from app.providers.base import AgentProvider
from app.providers.capabilities import declared_capabilities
from app.providers.executable import find_provider_executable
from app.providers.process import run_provider_command
from app.security.env_policy import EnvProfile


def _build_copilot_permission_resolver(
    mode: Any,
    *,
    allowed_write_root: str,
    owned_paths: list[str] | None,
    upstream_resolver: Any | None,
    read_root: str,
):
    from app.workforce.permissions import PermissionGuard

    guard = PermissionGuard(mode)

    async def _resolver(params: dict[str, Any]) -> dict[str, Any]:
        check = guard.evaluate_acp_permission(
            params,
            allowed_write_root=allowed_write_root,
            owned_paths=owned_paths,
            read_root=read_root,
        )
        if check.allowed:
            return acp_allow_once(params)
        if check.requires_confirmation and upstream_resolver is not None:
            return await upstream_resolver(params)
        return acp_refuse(params)

    return _resolver


class CopilotACPProvider(AgentProvider):
    # A run can bring the AgentOS server, with which the agent hands jobs to free models.
    accepts_mcp_servers = True

    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable or find_provider_executable("copilot")
        self._transports: dict[str, tuple[ACPTransport, str]] = {}
        self._last_exit_codes: dict[str, int | None] = {}

    async def health_check(self) -> ProviderHealth:
        if self.executable is None:
            return ProviderHealth(status="OFFLINE", message="copilot executable not found")
        result = await run_provider_command(
            self.executable, "--version", profile=EnvProfile.COPILOT
        )
        if result is None:
            return ProviderHealth(
                status="OFFLINE",
                executable_path=self.executable,
                message=f"{self.executable} did not answer --version",
            )
        code, output = result
        lines = output.strip().splitlines()
        return ProviderHealth(
            status="HEALTHY" if code == 0 else "DEGRADED",
            executable_path=self.executable,
            version=lines[0] if lines else None,
        )

    async def authenticate_status(self) -> bool:
        if self.executable is None:
            return False
        transport = ACPTransport(
            self.executable,
            ("--acp", "--stdio"),
            cwd=str(Path.cwd()),
            env_profile=EnvProfile.COPILOT,
        )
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
        return declared_capabilities("copilot", available=self.executable is not None)

    async def get_capabilities(self) -> ProviderCapabilities:
        matrix = await self.get_capability_matrix()
        return ProviderCapabilities(
            supports_sessions=self.executable is not None,
            supports_resume=False,  # Only while the same process stays attached.
            supports_streaming=True,
            supports_cancellation=True,
            supports_usage=False,  # Recorded when a turn returns it; not promised.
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
        from app.workforce.permissions import PermissionMode, validate_write_root_and_scope

        if self.executable is None:
            raise ACPError("copilot executable not found")
        raw_mode = config.get("permission_mode", PermissionMode.ASK.value)
        try:
            permission_mode = (
                raw_mode
                if isinstance(raw_mode, PermissionMode)
                else PermissionMode(str(raw_mode).strip().upper())
            )
        except ValueError as exc:
            raise ValueError(f"Unsupported Copilot permission_mode: {raw_mode!r}") from exc

        cwd = str(Path(config.get("cwd") or Path.cwd()).resolve())
        raw_write_root = config.get("allowed_write_root")
        raw_owned_paths = config.get("owned_paths")
        agentos_session_id = str(config["agentos_session_id"])

        args = ["--acp", "--stdio"]
        if permission_mode in {PermissionMode.READ_ONLY, PermissionMode.PLAN}:
            args.extend(["--deny-tool=write", "--deny-tool=shell", "--disallow-temp-dir"])
            effective_root = str(Path(raw_write_root).resolve()) if raw_write_root else ""
            owned_list: list[str] | None = None
        else:
            effective_root, validated_owned, err_code, err_msg = validate_write_root_and_scope(
                raw_write_root,
                raw_owned_paths,
            )
            if err_code is not None or effective_root is None:
                raise ValueError(f"{err_code}: {err_msg}")
            owned_list = list(validated_owned)
            # Never emit workspace-wide --allow-tool=write(root/**) preapproval.
            # In AUTO_EDIT, preapprove only validated task-owned patterns while keeping
            # shell denied and runtime ACP permission checks enforced.
            if permission_mode == PermissionMode.AUTO_EDIT:
                for pat in validated_owned:
                    args.append(f"--allow-tool=write({effective_root}/{pat})")
            args.extend(["--deny-tool=shell", "--disallow-temp-dir"])

        if config.get("mcp_servers"):
            # AgentOS's own server, whose tools are limited by the token issued for this run.
            args.append("--allow-tool=agentos")

        resolver = _build_copilot_permission_resolver(
            permission_mode,
            allowed_write_root=effective_root,
            owned_paths=owned_list,
            upstream_resolver=config.get("approval_resolver"),
            read_root=cwd,
        )
        transport = ACPTransport(
            self.executable,
            tuple(args),
            cwd=cwd,
            approval_resolver=resolver,
            request_timeout_seconds=float(config.get("request_timeout_seconds", 120)),
            env_profile=EnvProfile.COPILOT,
            on_event=config.get("on_event"),
            provider_type="copilot",
        )
        try:
            await transport.initialize()
            result = await transport.new_session(cwd, config.get("mcp_servers"))
        except BaseException:
            await transport.close()
            raise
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
        return ProviderExecutionResult(
            output=str(result.get("response", result.get("output", ""))) or transport.turn_text(),
            events=transport.turn_events(),
            usage=observed_provider_usage("acp-prompt-result", result.get("usage")),
            turn_status=acp_turn_status(result),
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

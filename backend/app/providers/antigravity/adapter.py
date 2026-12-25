import asyncio
import json
from datetime import UTC, datetime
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
)
from app.providers.acp_client import (
    ACPError,
    ACPTransport,
    acp_allow_once,
    acp_refuse,
    acp_run_turn,
    acp_set_effort,
    normalize_acp_event,
)
from app.providers.base import AgentProvider
from app.providers.capabilities import declared_capabilities
from app.providers.executable import find_provider_executable
from app.providers.process import run_provider_command
from app.security.env_policy import EnvProfile


def in_known_words(params: dict[str, Any]) -> dict[str, Any]:
    """Say a request of Antigravity 1.6 in the words that the permission guard knows.

    It sends the input twice, and calls the old text of a file "Target", which elsewhere is a
    path. Only requests of exactly this shape are put differently. Any other one stays as it is,
    and the guard refuses what it does not understand.
    """
    tool = params.get("toolCall")
    raw = tool.get("rawInput") if isinstance(tool, dict) else None
    if not isinstance(tool, dict) or not isinstance(raw, dict) or tool.get("args") != raw:
        return params
    # The name of the message itself. It is sent along and says nothing about the request.
    if tool.get("sessionUpdate", "tool_call") != "tool_call":
        return params
    plain = {key: value for key, value in tool.items() if key not in {"args", "sessionUpdate"}}
    if tool.get("name") == "edit_file":
        # One place in a file, or a list of several.
        several = set(raw) == {"Path", "Edits"} and isinstance(raw["Edits"], list)
        single = {key: value for key, value in raw.items() if key != "Path"}
        edits = raw["Edits"] if several else [single]
        exact = all(
            isinstance(edit, dict)
            and set(edit) == {"Replacement", "Target"}
            and all(isinstance(text, str) for text in edit.values())
            for edit in edits
        )
        if not exact or not edits or not isinstance(raw.get("Path"), str):
            return params
        shown = [
            {
                "type": "diff",
                "path": raw["Path"],
                "oldText": edit["Target"],
                "newText": edit["Replacement"],
            }
            for edit in edits
        ]
        if tool.get("kind") != "edit" or tool.get("content") != shown:
            return params
        texts = [{"old_text": e["Target"], "new_text": e["Replacement"]} for e in edits]
        plain["rawInput"] = {"path": raw["Path"], "edits": texts}
    elif tool.get("name") == "run_command" and isinstance(raw.get("CommandLine"), str):
        if tool.get("kind") != "execute" or {"command", "cmd"} & {key.lower() for key in raw}:
            return params
        rest = {key: value for key, value in raw.items() if key != "CommandLine"}
        plain["rawInput"] = {"command": raw["CommandLine"], **rest}
    return {**params, "toolCall": plain}


def _calls_own_workers(params: dict[str, Any], servers: frozenset[str]) -> bool:
    """Whether this only hands a job to free models, through the server made for this run.

    Its name is new for every run, and the server checks by itself what may be done.
    """
    tool = params.get("toolCall")
    raw = tool.get("rawInput") if isinstance(tool, dict) else None
    return (
        isinstance(tool, dict)
        and isinstance(raw, dict)
        and tool.get("name") == "call_mcp_tool"
        and tool.get("kind") == "execute"
        and tool.get("args") == raw
        and set(raw) == {"Arguments", "ServerName", "ToolName"}
        and raw["ToolName"] == "delegate_subtask"
        and isinstance(raw["ServerName"], str)
        and raw["ServerName"] in servers
    )


def _build_acp_permission_resolver(
    mode: Any,
    *,
    own_servers: frozenset[str] = frozenset(),
    allowed_write_root: str,
    owned_paths: list[str] | None,
    upstream_resolver: Any | None,
    read_root: str,
):
    from app.workforce.permissions import PermissionGuard

    guard = PermissionGuard(mode)

    async def _resolver(params: dict[str, Any]) -> dict[str, Any]:
        if _calls_own_workers(params, own_servers):
            return acp_allow_once(params)
        params = in_known_words(params)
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


_LATEST = datetime.max.replace(tzinfo=UTC)


def _when(text: object) -> datetime | None:
    if not text:
        return None
    at = datetime.fromisoformat(str(text))
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


class AntigravityACPProvider(AgentProvider):
    # A run can bring the AgentOS server, with which the agent hands jobs to free models.
    accepts_mcp_servers = True

    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable or find_provider_executable("agy")
        self._transports: dict[str, tuple[ACPTransport, str]] = {}
        self._last_exit_codes: dict[str, int | None] = {}

    async def health_check(self) -> ProviderHealth:
        if self.executable is None:
            return ProviderHealth(status="OFFLINE", message="agy executable not found")
        result = await run_provider_command(
            self.executable, "--version", profile=EnvProfile.ANTIGRAVITY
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
            ("acp",),
            cwd=str(Path.cwd()),
            env_profile=EnvProfile.ANTIGRAVITY,
        )
        try:
            await asyncio.wait_for(transport.initialize(), timeout=15)
            return True
        except (ACPError, OSError, TimeoutError):
            return False
        finally:
            await transport.close()

    async def get_account_auth(self) -> AccountAuthInfo:
        if self.executable is None:
            return AccountAuthInfo(authenticated=False, auth_type="missing_executable")
        try:
            result = await run_provider_command(
                self.executable, "login", "--status", profile=EnvProfile.ANTIGRAVITY
            )
            text = result[1].strip() if result is not None else ""
            signed_in = "Signed in as" in text
            return AccountAuthInfo(
                authenticated=signed_in,
                auth_type="google_oauth" if "Google OAuth" in text else "cli_login",
                entitlement_notes="Weekly usage reported via `agy usage`" if signed_in else None,
                uses_api_key=False,
            )
        except (FileNotFoundError, TimeoutError, OSError):
            return AccountAuthInfo(authenticated=False, auth_type="unknown")

    async def quota_left(self) -> tuple[float, datetime | None] | None:
        """The share of the quota that is left and when it is renewed. Uses no turn."""
        if self.executable is None:
            return None
        result = await run_provider_command(
            self.executable, "usage", "--json", profile=EnvProfile.ANTIGRAVITY
        )
        try:
            groups = json.loads(result[1])["command"]["data"]["groups"] if result else []
            # A group is a family of models. One with something left is enough to work.
            shares = []
            for buckets in (group["buckets"] for group in groups):
                if not buckets:
                    continue  # One without any says nothing. That is not "used up".
                told = [(float(b["remaining_fraction"]), _when(b["reset_time"])) for b in buckets]
                empty = [item for item in told if item[0] < 0.02]
                # It can work again when the last of the empty ones is renewed.
                shares.append(max(empty, key=lambda i: i[1] or _LATEST) if empty else min(
                    told, key=lambda item: (item[0], item[1] or _LATEST)))
            best = max(share for share, _resets in shares)
            # If all families are used up, the first one that is renewed is enough.
            resets = [when or _LATEST for share, when in shares if share == best]
            return best, first if (first := min(resets)) is not _LATEST else None
        except (ValueError, KeyError, TypeError):
            return None

    async def get_capability_matrix(self) -> CodingAgentCapabilityMatrix:
        return declared_capabilities("antigravity", available=self.executable is not None)

    async def get_capabilities(self) -> ProviderCapabilities:
        matrix = await self.get_capability_matrix()
        return ProviderCapabilities(
            supports_sessions=self.executable is not None,
            supports_resume=False,  # Only while the same process stays attached.
            supports_streaming=True,
            supports_cancellation=True,
            supports_usage=False,
            transport="acp_stdio",
            supports_file_edits=self.executable is not None,
            supports_command_execution=True if self.executable is not None else None,
            supports_cold_resume=False,
            known_limitations=(
                "run_command requires explicit ACP allow_once permission approval",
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
            raise ACPError("agy executable not found")
        raw_mode = config.get("permission_mode", PermissionMode.ASK.value)
        try:
            permission_mode = (
                raw_mode
                if isinstance(raw_mode, PermissionMode)
                else PermissionMode(str(raw_mode).strip().upper())
            )
        except ValueError as exc:
            raise ValueError(f"Unsupported Antigravity permission_mode: {raw_mode!r}") from exc

        cwd = str(Path(config.get("cwd") or Path.cwd()).resolve())
        raw_write_root = config.get("allowed_write_root")
        raw_owned_paths = config.get("owned_paths")
        if permission_mode in {PermissionMode.ASK, PermissionMode.AUTO_EDIT}:
            allowed_write_root, validated_owned, err_code, err_msg = validate_write_root_and_scope(
                raw_write_root,
                raw_owned_paths,
            )
            if err_code is not None or allowed_write_root is None:
                raise ValueError(f"{err_code}: {err_msg}")
            owned_list: list[str] | None = list(validated_owned)
        else:
            allowed_write_root = str(Path(raw_write_root).resolve()) if raw_write_root else ""
            owned_list = None

        resolver = _build_acp_permission_resolver(
            permission_mode,
            allowed_write_root=allowed_write_root,
            owned_paths=owned_list,
            upstream_resolver=config.get("approval_resolver"),
            read_root=cwd,
            own_servers=frozenset(
                str(server["name"]) for server in config.get("mcp_servers") or []
            ),
        )
        agentos_session_id = str(config["agentos_session_id"])
        transport = ACPTransport(
            self.executable,
            ("acp",),
            cwd=cwd,
            approval_resolver=resolver,
            request_timeout_seconds=float(config.get("request_timeout_seconds", 120)),
            env_profile=EnvProfile.ANTIGRAVITY,
            on_event=config.get("on_event"),
            provider_type="antigravity",
        )
        try:
            await transport.initialize()
            result = await transport.new_session(cwd, config.get("mcp_servers"))
            await acp_set_effort(transport, result, config.get("effort"))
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
        return await acp_run_turn(transport, provider_session_id, message)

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
        """Report ``agy usage`` text or JSON. It describes the account, not one turn."""
        if self.executable is None:
            return ProviderUsage(usage_source="agy-not-installed")

        async def run(*args: str, timeout: float = 30.0) -> str | None:
            result = await run_provider_command(
                self.executable, *args, profile=EnvProfile.ANTIGRAVITY, timeout=timeout
            )
            return result[1].strip() if result is not None and result[0] == 0 else None

        help_text = await run("usage", "--help", timeout=15.0)
        if help_text is None or "--json" not in help_text:
            return ProviderUsage(
                usage_source="agy usage --json",
                quota_status="UNSUPPORTED_BY_INSTALLED_VERSION",
            )
        source = "agy usage --json"
        text = await run("usage", "--json")
        if text is None:
            return ProviderUsage(usage_source=source)
        status = "OBSERVED"
        if text:
            try:
                text = json.dumps(json.loads(text), sort_keys=True)
            except json.JSONDecodeError:
                status = "OBSERVED_TEXT_FALLBACK_NOT_JSON"
        else:
            source, status = "agy usage", "OBSERVED_TEXT_FALLBACK"
            text = await run("usage")
            if not text:
                return ProviderUsage(usage_source=source)
        return ProviderUsage(
            usage_source=source,
            usage_value=text,
            quota_confidence=QuotaConfidence.OBSERVED,
            quota_status=status,
        )

import importlib
import shutil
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
from app.providers.base import AgentProvider
from app.providers.events import normalize_provider_event

MAX_CAPTURED_TURN_EVENTS = 128


class CodexSDKProvider(AgentProvider):
    def __init__(self) -> None:
        self._sdk = None
        self._codex = None
        self._threads: dict[str, Any] = {}
        self._turns: dict[str, Any] = {}

    def _load_sdk(self) -> Any:
        if self._sdk is not None:
            return self._sdk
        try:
            self._sdk = importlib.import_module("openai_codex")
        except ImportError:
            return None
        return self._sdk

    async def health_check(self) -> ProviderHealth:
        sdk = self._load_sdk()
        if sdk is None:
            return ProviderHealth(status="OFFLINE", message="openai-codex SDK not installed")
        return ProviderHealth(
            status="HEALTHY",
            executable_path=shutil.which("codex"),
            version=getattr(sdk, "__version__", None),
            message="SDK import available",
        )

    async def authenticate_status(self) -> bool:
        sdk = self._load_sdk()
        if sdk is None:
            return False
        try:
            async with sdk.AsyncCodex() as codex:
                account = await codex.account()
                return bool(account and getattr(account, "account", None) is not None)
        except Exception:
            return False

    async def get_account_auth(self) -> AccountAuthInfo:
        sdk = self._load_sdk()
        if sdk is None:
            return AccountAuthInfo(authenticated=False, auth_type="sdk_missing")
        try:
            async with sdk.AsyncCodex() as codex:
                account = await codex.account()
                acct_obj = getattr(account, "account", None)
                root = getattr(acct_obj, "root", None)
                auth_type = str(getattr(root, "type", "unknown")) if root is not None else "unknown"
                plan_type = getattr(root, "plan_type", None) or getattr(root, "planType", None)
                return AccountAuthInfo(
                    authenticated=acct_obj is not None,
                    auth_type=auth_type,
                    plan_type=str(plan_type) if plan_type is not None else None,
                    entitlement_notes="Per-turn token usage observed; remaining quota UNKNOWN",
                    uses_api_key=auth_type.lower() == "apikey",
                )
        except Exception:
            return AccountAuthInfo(authenticated=False, auth_type="unknown")

    async def get_capability_matrix(self) -> CodingAgentCapabilityMatrix:
        sdk_ok = self._load_sdk() is not None
        v = CapabilityState.VERIFIED if sdk_ok else CapabilityState.UNSUPPORTED
        return CodingAgentCapabilityMatrix(
            authentication=v,
            session_creation=v,
            streaming=v,
            file_read=v,
            file_write=v,
            tool_calling=v,
            shell_execution=CapabilityState.SUPPORTED_UNTESTED
            if sdk_ok
            else CapabilityState.UNSUPPORTED,
            permission_requests=CapabilityState.SUPPORTED_UNTESTED
            if sdk_ok
            else CapabilityState.UNSUPPORTED,
            structured_output=CapabilityState.SUPPORTED_UNTESTED
            if sdk_ok
            else CapabilityState.UNSUPPORTED,
            usage_reporting=v,
            cancellation=CapabilityState.SUPPORTED_UNTESTED
            if sdk_ok
            else CapabilityState.UNSUPPORTED,
            session_resume=v,
            context_capacity=v,
            model_availability=CapabilityState.SUPPORTED_UNTESTED
            if sdk_ok
            else CapabilityState.UNSUPPORTED,
            workspace_support=v,
            sandbox_controls=v,
            context_window_tokens=258400 if sdk_ok else None,
        )

    async def get_capabilities(self) -> ProviderCapabilities:
        sdk = self._load_sdk()
        matrix = await self.get_capability_matrix()
        return ProviderCapabilities(
            supports_sessions=sdk is not None,
            supports_resume=sdk is not None,
            supports_streaming=sdk is not None,
            supports_cancellation=sdk is not None,
            supports_usage=sdk is not None,
            transport="codex_sdk",
            supports_file_edits=sdk is not None,
            supports_command_execution=None,
            supports_cold_resume=sdk is not None,
            known_limitations=(
                "command execution timed out at 60s under workspace_write sandbox probe",
                "historical exit 137 did not reproduce (cause remains unexplained)",
                "external verification mandatory (missed import in no-shell coding probe)",
            ),
            capability_matrix=matrix,
        )

    async def get_availability(self) -> ProviderAvailability:
        health = await self.health_check()
        return ProviderAvailability(
            healthy=health.status == "HEALTHY",
            authenticated=await self.authenticate_status(),
            active_sessions=len(self._threads),
            available_slots=max(0, 2 - len(self._threads)),
            quota_status="UNKNOWN",
        )

    async def create_session(self, config: dict[str, Any]) -> ProviderSession:
        sdk = self._load_sdk()
        if sdk is None:
            raise RuntimeError("openai-codex SDK is not installed")
        if self._codex is None:
            codex_config = sdk.CodexConfig(cwd=config.get("cwd"))
            self._codex = sdk.AsyncCodex(codex_config)
            await self._codex.__aenter__()
        thread = await self._codex.thread_start(
            cwd=config.get("cwd"),
            sandbox=getattr(sdk, "Sandbox", None).workspace_write
            if hasattr(sdk, "Sandbox")
            else None,
            thread_source="ci",
        )
        provider_session_id = str(thread.id)
        self._threads[provider_session_id] = thread
        return ProviderSession(
            agentos_session_id=str(config["agentos_session_id"]),
            provider_session_id=provider_session_id,
            status="created",
        )

    async def resume_session(self, provider_session_id: str) -> ProviderSession:
        sdk = self._load_sdk()
        if sdk is None or self._codex is None:
            raise RuntimeError("Codex SDK is not available")
        thread = await self._codex.thread_resume(provider_session_id)
        self._threads[provider_session_id] = thread
        return ProviderSession(
            agentos_session_id=provider_session_id,
            provider_session_id=provider_session_id,
            status="running",
        )

    async def send_message(self, provider_session_id: str, message: str) -> ProviderExecutionResult:
        thread = self._threads.get(provider_session_id)
        if thread is None:
            raise RuntimeError("Codex thread not found")
        handle = await thread.turn(message, source="ci")
        self._turns[handle.id] = handle
        events = []
        final_output = ""
        delta_chunks: list[str] = []
        item_message_text = ""
        usage_payload: Any | None = None
        async for notification in handle.stream():
            method = str(getattr(notification, "method", "codex.event"))
            payload = getattr(notification, "payload", None)
            if len(events) < MAX_CAPTURED_TURN_EVENTS:
                payload_summary = str(payload)[:512]
                norm_type = normalize_provider_event(
                    "codex", method, {"summary": payload_summary}
                ).value
                events.append(
                    {
                        "event_id": str(handle.id),
                        "event_type": method,
                        "payload": {"summary": payload_summary, "normalized_type": norm_type},
                    }
                )
            if method == "item/agentMessage/delta":
                delta = getattr(payload, "delta", None)
                if isinstance(delta, str):
                    delta_chunks.append(delta)
            elif method == "item/completed":
                item = getattr(payload, "item", None)
                item_text = getattr(item, "text", None)
                if isinstance(item_text, str) and item_text.strip():
                    item_message_text = item_text
            elif method == "thread/tokenUsage/updated":
                token_usage = getattr(payload, "token_usage", None) or getattr(
                    payload, "usage", None
                )
                if token_usage is not None:
                    usage_payload = token_usage
            turn_result = getattr(payload, "turn", None)
            if turn_result is not None:
                final_output = str(getattr(turn_result, "final_response", "") or final_output)
                usage_payload = getattr(turn_result, "usage", None) or usage_payload
        if not final_output:
            final_output = "".join(delta_chunks) or item_message_text
        usage_value = (
            usage_payload.model_dump(by_alias=True)
            if hasattr(usage_payload, "model_dump")
            else usage_payload
            if isinstance(usage_payload, dict)
            else vars(usage_payload)
            if hasattr(usage_payload, "__dict__")
            else None
        )
        usage = ProviderUsage(
            usage_source="codex-turn-result",
            usage_value=str(usage_value) if usage_value is not None else None,
            quota_confidence=QuotaConfidence.OBSERVED,
            quota_status="TOKEN_USAGE_OBSERVED_NOT_REMAINING_QUOTA",
        )
        from app.models.provider import ProviderEvent

        return ProviderExecutionResult(
            output=final_output,
            provider_turn_id=str(handle.id),
            events=tuple(ProviderEvent.model_validate(event) for event in events),
            usage=usage,
        )

    async def get_events(self, provider_session_id: str):
        if provider_session_id not in self._threads:
            return
        return

    async def cancel_session(self, provider_session_id: str) -> None:
        for turn_id, handle in tuple(self._turns.items()):
            if getattr(handle, "thread_id", None) == provider_session_id:
                await handle.interrupt()
                self._turns.pop(turn_id, None)

    async def close_session(self, provider_session_id: str) -> None:
        self._threads.pop(provider_session_id, None)
        if not self._threads and self._codex is not None:
            await self._codex.close()
            self._codex = None

    async def get_usage(self) -> ProviderUsage:
        return ProviderUsage(
            usage_source="codex-turn-result",
            quota_confidence=QuotaConfidence.UNKNOWN,
            quota_status="UNKNOWN",
        )

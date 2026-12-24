import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from app.models.provider import (
    ProviderEvent,
    ProviderExecutionResult,
    TurnStatus,
    observed_provider_usage,
)
from app.providers.events import normalize_provider_event
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.redaction import SecretRedactor


class ACPError(RuntimeError):
    pass


# Worst case 2048 * 16 KiB = 32 MiB of buffered events on an 8 GB Mac.
MAX_BUFFERED_PROVIDER_EVENTS = 2048
MAX_EVENT_CHARS = 16_384
# asyncio's 64 KiB default line limit kills the reader on a large tool result or diff.
MAX_ACP_LINE_BYTES = 16 * 1024 * 1024
MAX_STDERR_TAIL_BYTES = 8192

_STOP_REASON_STATUS: dict[str, TurnStatus] = {
    "end_turn": "completed",
    "cancelled": "cancelled",
    "refusal": "refused",
    "max_tokens": "limit_reached",
    "max_turn_requests": "limit_reached",
}


class ACPTransport:
    def __init__(
        self,
        executable: str,
        args: tuple[str, ...],
        cwd: str | None = None,
        approval_resolver: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        request_timeout_seconds: float = 120,
        env_profile: EnvProfile = EnvProfile.BASE,
        env_sanitizer: SubprocessEnvSanitizer | None = None,
        redactor: SecretRedactor | None = None,
        on_event: Callable[[ProviderEvent], None] | None = None,
        provider_type: str = "acp",
    ) -> None:
        self.executable = executable
        self.args = args
        self.cwd = cwd
        self.process: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 1
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=MAX_BUFFERED_PROVIDER_EVENTS
        )
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail = b""
        self._turn_text: list[str] = []
        self._used_tool = False
        self.dropped_events = 0
        # What the agent asked for in this turn and did not get, in its own words.
        self.refused: list[str] = []
        self.silent_since_refusal = False
        self.cancel_sent = False
        self._on_event = on_event
        self._provider_type = provider_type
        self.approval_resolver = approval_resolver
        self.request_timeout_seconds = request_timeout_seconds
        self.env_profile = env_profile
        self.env_sanitizer = env_sanitizer or SubprocessEnvSanitizer()
        self.redactor = redactor or SecretRedactor()

    async def start(self) -> None:
        if self.process is not None:
            return
        self.process = await asyncio.create_subprocess_exec(
            self.executable,
            *self.args,
            cwd=self.cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self.env_sanitizer.sanitize(self.env_profile),
            limit=MAX_ACP_LINE_BYTES,
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def close(self) -> None:
        if self.process is None:
            return
        if self.process.stdin:
            self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), timeout=2)
        except TimeoutError:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        for task in (self._reader_task, self._stderr_task):
            if task is not None:
                task.cancel()
        self.process = None

    async def initialize(self, protocol_version: int = 1) -> dict[str, Any]:
        await self.start()
        return await self.request(
            "initialize",
            {
                "protocolVersion": protocol_version,
                "clientCapabilities": {"terminal": False, "fileSystem": False},
            },
        )

    async def new_session(
        self, cwd: str, mcp_servers: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        return await self.request(
            "session/new",
            {"cwd": cwd, "mcpServers": mcp_servers or []},
        )

    async def prompt(self, session_id: str, text: str) -> dict[str, Any]:
        self._turn_text.clear()
        self._used_tool = False
        self.dropped_events = 0
        self.refused = []
        return await self.request(
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
        )

    async def cancel(self, session_id: str) -> None:
        self.cancel_sent = True
        await self.notify("session/cancel", {"sessionId": session_id})

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        await self.start()
        request_id = self._next_id
        self._next_id += 1
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            return await asyncio.wait_for(future, timeout=self.request_timeout_seconds)
        finally:
            self._pending.pop(request_id, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _send(self, message: dict[str, Any]) -> None:
        if self.process is None or self.process.stdin is None:
            raise ACPError("ACP process is not running")
        payload = json.dumps(message, separators=(",", ":"), ensure_ascii=False) + "\n"
        self.process.stdin.write(payload.encode("utf-8"))
        await self.process.stdin.drain()

    async def iter_events(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            yield await self.events.get()

    def _note_text(self, message: dict[str, Any]) -> None:
        text = acp_event_text(message)
        if text:
            # After using a tool the agent starts a new message. Without a break the two run
            # together: "I'll look at it.It returns 3."
            if self._used_tool and self._turn_text and not self._turn_text[-1].endswith("\n"):
                self._turn_text.append("\n\n")
            self._used_tool = False
            self._turn_text.append(text)
        elif is_tool_event(message):
            self._used_tool = True
        if text:
            self.silent_since_refusal = False

    def _note_refusal(self, params: Any, outcome: dict[str, Any]) -> None:
        params = params if isinstance(params, dict) else {}
        if _is_allowed(params, outcome):
            return
        tool = params.get("toolCall")
        title = str(tool.get("title") or "") if isinstance(tool, dict) else ""
        self.refused.append(self.redactor.redact_text(title)[:300] or "a request")
        self.silent_since_refusal = True

    def turn_text(self) -> str:
        """Full agent text for the current turn, independent of the bounded event queue."""
        return "".join(self._turn_text)

    def _to_event(self, message: dict[str, Any]) -> ProviderEvent:
        normalized = normalize_acp_event(message)
        kind = normalize_provider_event(
            self._provider_type, normalized["event_type"], normalized["payload"]
        )
        payload = {**normalized["payload"], "normalized_type": kind.value}
        return ProviderEvent.model_validate({**normalized, "payload": payload})

    def turn_events(self) -> tuple[ProviderEvent, ...]:
        """Drain queued events, adding an explicit marker when any had to be dropped."""
        drained: list[ProviderEvent] = []
        while True:
            try:
                drained.append(self._to_event(self.events.get_nowait()))
            except asyncio.QueueEmpty:
                break
        if self.dropped_events:
            drained.append(
                ProviderEvent(
                    event_id=uuid4_hex(),
                    event_type="agentos/events_dropped",
                    payload={"count": self.dropped_events, "normalized_type": "unknown"},
                )
            )
        return tuple(drained)

    async def _drain_stderr(self) -> None:
        """Keep the child's stderr pipe empty; a full pipe would block the agent."""
        if self.process is None or self.process.stderr is None:
            return
        while chunk := await self.process.stderr.read(4096):
            self._stderr_tail = (self._stderr_tail + chunk)[-MAX_STDERR_TAIL_BYTES:]

    def _fail_pending(self, reason: str) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(ACPError(reason))

    async def _read_loop(self) -> None:
        if self.process is None or self.process.stdout is None:
            return
        reason = "Provider process closed its output before answering"
        try:
            while True:
                line = await self.process.stdout.readline()
                if not line:
                    break
                try:
                    message = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(message, dict):
                    await self._handle_message(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            reason = f"Provider transport failed: {type(exc).__name__}"
        tail = self.redactor.redact_text(self._stderr_tail.decode("utf-8", errors="replace"))
        self._fail_pending(f"{reason}. {tail.strip()[-400:]}".strip())

    async def _handle_message(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if request_id is not None and ("result" in message or "error" in message):
            future = self._pending.pop(request_id, None)
            if future is not None:
                if "error" in message:
                    future.set_exception(ACPError(self.redactor.redact_text(str(message["error"]))))
                else:
                    future.set_result(message.get("result", {}))
            return

        method = str(message.get("method", ""))
        if request_id is not None:
            if "permission" in method.lower():
                outcome = {"outcome": "cancelled"}
                if self.approval_resolver is not None:
                    outcome = await self.approval_resolver(message.get("params", {}))
                self._note_refusal(message.get("params"), outcome)
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {"outcome": outcome},
                    }
                )
            else:
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32601, "message": "Unsupported client method"},
                    }
                )
            return

        self._note_text(message)
        encoded = json.dumps(message, default=str, separators=(",", ":"))
        if len(encoded) > MAX_EVENT_CHARS:
            message = {
                "method": message.get("method", "provider.event"),
                "params": {
                    "truncated": True,
                    "original_chars": len(encoded),
                    "preview": encoded[:MAX_EVENT_CHARS],
                },
            }
        if self._on_event is not None:
            self._on_event(self._to_event(message))
        if self.events.full():
            self.events.get_nowait()
            self.dropped_events += 1
        self.events.put_nowait(message)


def _is_allowed(params: dict[str, Any], outcome: dict[str, Any]) -> bool:
    chosen = [
        str(option.get("kind", ""))
        for option in params.get("options") or []
        if isinstance(option, dict) and option.get("optionId") == outcome.get("optionId")
    ]
    return outcome.get("outcome") == "selected" and any(k.startswith("allow") for k in chosen)


def _option_of_kind(params: dict[str, Any], kind: str) -> dict[str, Any]:
    options = params.get("options")
    for option in options if isinstance(options, list) else []:
        if (
            isinstance(option, dict)
            and str(option.get("kind", "")).lower().replace("-", "_") == kind
            and isinstance(option.get("optionId"), str)
        ):
            return {"outcome": "selected", "optionId": option["optionId"]}
    return {"outcome": "cancelled"}


def acp_allow_once(params: dict[str, Any]) -> dict[str, Any]:
    """Select the agent's own single-use allow option.

    ``optionId`` values are chosen by the agent, so a guessed ID may be ignored or mean
    something broader. Without a single-use option the request is cancelled.
    """
    return _option_of_kind(params, "allow_once")


def acp_refuse(params: dict[str, Any]) -> dict[str, Any]:
    """Say no to this one request, so that the agent goes on without it.

    "Cancelled" means that the person ended the whole turn. Copilot then stops without an answer.
    """
    return _option_of_kind(params, "reject_once")


def acp_turn_status(result: dict[str, Any]) -> TurnStatus:
    """Map the ACP ``stopReason``; an absent or unfamiliar reason stays ``unknown``."""
    return _STOP_REASON_STATUS.get(str(result.get("stopReason", "")), "unknown")


_LEVELS = ("low", "medium", "high", "xhigh")


async def acp_set_effort(
    transport: ACPTransport, session: dict[str, Any], level: str | None
) -> str | None:
    """Choose how much the agent thinks, if it offers a choice. Returns the level that is set.

    Agents start with a high level, also for steps that need little thought. An agent that does
    not know the option, or refuses it, works as it always did.
    """
    if level not in _LEVELS:
        return None
    options = session.get("configOptions")
    for option in options if isinstance(options, list) else []:
        if not isinstance(option, dict) or option.get("category") != "thought_level":
            continue
        choices = option.get("options") or []
        offered = {item.get("value") for item in choices if isinstance(item, dict)}
        # The next higher level if this one is not offered: too much thought is only slower.
        wanted = next((x for x in _LEVELS[_LEVELS.index(level) :] if x in offered), None)
        if wanted is None or wanted == option.get("currentValue"):
            return wanted
        try:
            await transport.request(
                "session/set_config_option",
                {"sessionId": session["sessionId"], "configId": option["id"], "value": wanted},
            )
        except (ACPError, TimeoutError):
            return None
        return wanted
    return None


# How often a turn that an agent ended because of a refusal is taken up again.
GOES_ON = 3
_GAVE_UP = re.compile(r"\boperation cancelled by user\W*$", re.I)


def _gave_up(transport: ACPTransport, result: dict[str, Any], output: str) -> bool:
    """Whether the agent stopped only because something was refused.

    Copilot and Antigravity end their whole turn then, even if they had just mistyped the path of
    a file. When a person stopped the run, it stays stopped.
    """
    if not transport.refused or transport.cancel_sent:
        return False
    stopped = acp_turn_status(result) == "cancelled" or _GAVE_UP.search(output) is not None
    return stopped or transport.silent_since_refusal


def _go_on(refused: list[str]) -> str:
    # The agent wrote these titles itself. They are quoted on one line each, as information.
    titles = [json.dumps(" ".join(title.split())) for title in dict.fromkeys(refused)]
    asked = "\n".join(f"- {title}" for title in titles)
    return (
        f"AgentOS refused this, and only this:\n{asked}\n"
        "It lies outside of your working folder or of what this task may do, or the person said "
        "no. Do not ask for it again. Name files relative to your working folder, and do not run "
        "commands. Everything else is as before: go on with the task and finish it."
    )


def _added_up(usages: list[Any]) -> dict[str, int] | None:
    """The tokens of all parts of a turn. One part without a count makes the sum unknown."""
    total: dict[str, int] = {}
    for usage in usages:
        if not isinstance(usage, dict):
            return None
        for name, count in usage.items():
            if isinstance(count, int) and not isinstance(count, bool):
                total[name] = total.get(name, 0) + count
    return total


async def acp_run_turn(
    transport: ACPTransport, session_id: str, message: str
) -> ProviderExecutionResult:
    """Let the agent work on ``message``, and go on if a refusal made it stop too early."""
    whole = transport.request_timeout_seconds
    deadline = time.monotonic() + whole
    events: list[ProviderEvent] = []
    usages: list[Any] = []
    try:
        for left in range(GOES_ON, -1, -1):
            result = await transport.prompt(session_id, message)
            output = str(result.get("response", result.get("output", "")))
            output = output or transport.turn_text()
            events.extend(transport.turn_events())
            usages.append(result.get("usage"))
            rest = deadline - time.monotonic()
            if left == 0 or rest < 5 or not _gave_up(transport, result, output):
                break
            message = _go_on(transport.refused)
            transport.request_timeout_seconds = rest
    finally:
        transport.request_timeout_seconds = whole
    return ProviderExecutionResult(
        output=output,
        events=tuple(events),
        usage=observed_provider_usage("acp-prompt-result", _added_up(usages)),
        turn_status=acp_turn_status(result),
        exit_code=transport.process.returncode if transport.process is not None else None,
    )


def normalize_acp_event(message: dict[str, Any]) -> dict[str, Any]:
    method = str(message.get("method", ""))
    params = message.get("params")
    payload = params if isinstance(params, dict) else {}
    update = payload.get("update")
    event_type = update.get("sessionUpdate") if isinstance(update, dict) else method
    return {
        "event_id": str(payload.get("id") or payload.get("sessionId") or uuid4_hex()),
        "event_type": str(event_type or "acp.event"),
        "payload": payload,
    }


def is_tool_event(event: dict[str, Any]) -> bool:
    """Whether the agent starts to use a tool. Updates of one can arrive in mid-sentence."""
    params = event.get("params")
    update = params.get("update") if isinstance(params, dict) else None
    kind = update.get("sessionUpdate") if isinstance(update, dict) else None
    return kind == "tool_call"


def acp_event_text(event: dict[str, Any]) -> str:
    params = event.get("params")
    if not isinstance(params, dict):
        return ""
    update = params.get("update")
    if not isinstance(update, dict):
        return ""
    if update.get("sessionUpdate") not in {"agent_message_chunk", "agent_message"}:
        return ""
    content = update.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        text = content.get("text")
        return text if isinstance(text, str) else ""
    if isinstance(content, list):
        return "".join(
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    return ""


def uuid4_hex() -> str:
    return __import__("uuid").uuid4().hex


def _minimal_environment(env_profile: EnvProfile = EnvProfile.BASE) -> dict[str, str]:
    """Return a profile-scoped sanitized environment via SubprocessEnvSanitizer."""
    return SubprocessEnvSanitizer().sanitize(env_profile)

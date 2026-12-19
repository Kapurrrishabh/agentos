import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any


class ACPError(RuntimeError):
    pass


MAX_BUFFERED_PROVIDER_EVENTS = 128


class ACPTransport:
    def __init__(
        self,
        executable: str,
        args: tuple[str, ...],
        cwd: str | None = None,
        approval_resolver: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        request_timeout_seconds: float = 120,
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
        self.approval_resolver = approval_resolver
        self.request_timeout_seconds = request_timeout_seconds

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
            env=_minimal_environment(),
        )
        self._reader_task = asyncio.create_task(self._read_loop())

    async def close(self) -> None:
        if self.process is None:
            return
        if self.process.stdin:
            self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), timeout=2)
        except TimeoutError:
            self.process.terminate()
            await asyncio.wait_for(self.process.wait(), timeout=2)
        if self._reader_task:
            self._reader_task.cancel()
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
        return await self.request(
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
        )

    async def cancel(self, session_id: str) -> None:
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

    async def _read_loop(self) -> None:
        if self.process is None or self.process.stdout is None:
            return
        while True:
            line = await self.process.stdout.readline()
            if not line:
                break
            try:
                message = json.loads(line.decode("utf-8"))
            except json.JSONDecodeError:
                continue
            await self._handle_message(message)

    async def _handle_message(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if request_id is not None and ("result" in message or "error" in message):
            future = self._pending.pop(request_id, None)
            if future is not None:
                if "error" in message:
                    future.set_exception(ACPError(str(message["error"])))
                else:
                    future.set_result(message.get("result", {}))
            return

        method = str(message.get("method", ""))
        if request_id is not None:
            if "permission" in method.lower():
                outcome = {"outcome": "cancelled"}
                if self.approval_resolver is not None:
                    outcome = await self.approval_resolver(message.get("params", {}))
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

        encoded = json.dumps(message, default=str, separators=(",", ":"))
        if len(encoded) > 8192:
            message = {
                "method": message.get("method", "provider.event"),
                "params": {
                    "truncated": True,
                    "preview": encoded[:1024],
                },
            }
        if self.events.full():
            self.events.get_nowait()
        self.events.put_nowait(message)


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


def _minimal_environment() -> dict[str, str]:
    import os

    allowed = (
        "PATH",
        "HOME",
        "USER",
        "LANG",
        "SHELL",
        "TERM",
        "COPILOT_GH_HOST",
        "COPILOT_PROVIDER_API_KEY",
        "COPILOT_PROVIDERS_CONFIG",
        "COPILOT_GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_HOST",
        "AGY_CLI_MAC_OPTION_AS_ALT",
    )
    return {key: os.environ[key] for key in allowed if key in os.environ}

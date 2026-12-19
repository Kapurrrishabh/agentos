import asyncio
import importlib.util
import shutil
from dataclasses import dataclass

from app.providers.executable import find_provider_executable


@dataclass(frozen=True)
class ProviderDiscovery:
    provider_type: str
    display_name: str
    executable_path: str | None
    version: str | None
    acp_supported: bool
    usage_supported: bool
    authentication: str


async def _run_version(executable: str, args: tuple[str, ...]) -> str | None:
    try:
        process = await asyncio.create_subprocess_exec(
            executable,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await asyncio.wait_for(process.communicate(), timeout=15)
    except (FileNotFoundError, TimeoutError, OSError):
        return None
    if process.returncode != 0:
        return None
    text = output.decode("utf-8", errors="replace").strip()
    return text.splitlines()[0] if text else None


async def discover_providers() -> list[ProviderDiscovery]:
    agy = find_provider_executable("agy")
    copilot = find_provider_executable("copilot")

    agy_version = await _run_version(agy, ("--version",)) if agy else None
    copilot_version = await _run_version(copilot, ("--version",)) if copilot else None

    agy_acp_help = await _run_help(agy, ("acp", "--help")) if agy else None
    copilot_acp_help = await _run_help(copilot, ("--acp", "--help")) if copilot else None

    agy_usage_help = await _run_help(agy, ("usage", "--help")) if agy else None

    agy_authentication = "UNKNOWN"
    if agy:
        agy_login = await _run_help(agy, ("login", "--status"))
        if agy_login and "Signed in as" in agy_login:
            agy_authentication = "AUTHENTICATED"

    copilot_authentication = "UNKNOWN"
    if copilot:
        copilot_user = await _run_help(
            copilot,
            ("-p", "/user", "--silent", "--output-format", "json"),
        )
        if copilot_user and "session.start" in copilot_user:
            copilot_authentication = "AUTHENTICATED"

    codex_sdk_installed = importlib.util.find_spec("openai_codex") is not None
    codex_authentication = "UNKNOWN"
    if codex_sdk_installed:
        try:
            sdk = __import__("openai_codex")
            async with sdk.AsyncCodex() as codex:
                account = await codex.account()
                codex_authentication = (
                    "AUTHENTICATED"
                    if getattr(account, "account", None) is not None
                    else "UNAUTHENTICATED"
                )
        except Exception:
            codex_authentication = "UNKNOWN"

    return [
        ProviderDiscovery(
            provider_type="antigravity",
            display_name="Google Antigravity",
            executable_path=agy,
            version=agy_version,
            acp_supported=bool(agy and agy_acp_help and "stdio" in agy_acp_help.lower()),
            usage_supported=bool(agy_usage_help and "--json" in agy_usage_help),
            authentication=agy_authentication,
        ),
        ProviderDiscovery(
            provider_type="copilot",
            display_name="GitHub Copilot",
            executable_path=copilot,
            version=copilot_version,
            acp_supported=bool(copilot and copilot_acp_help and "--acp" in copilot_acp_help),
            usage_supported=bool(copilot_acp_help and "/usage" in copilot_acp_help),
            authentication=copilot_authentication,
        ),
        ProviderDiscovery(
            provider_type="codex",
            display_name="OpenAI Codex",
            executable_path=shutil.which("codex")
            or ("openai-codex" if codex_sdk_installed else None),
            version=None,
            acp_supported=False,
            usage_supported=codex_sdk_installed,
            authentication=codex_authentication,
        ),
    ]


async def _run_help(executable: str, args: tuple[str, ...]) -> str | None:
    try:
        process = await asyncio.create_subprocess_exec(
            executable,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await asyncio.wait_for(process.communicate(), timeout=15)
    except (FileNotFoundError, TimeoutError, OSError):
        return None
    return output.decode("utf-8", errors="replace")

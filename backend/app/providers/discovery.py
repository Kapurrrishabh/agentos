import asyncio
import importlib.util
import os
from dataclasses import dataclass

from app.providers.executable import find_provider_executable
from app.providers.process import run_provider_command
from app.security.env_policy import EnvProfile


@dataclass(frozen=True)
class ProviderDiscovery:
    provider_type: str
    display_name: str
    executable_path: str | None
    version: str | None
    acp_supported: bool
    usage_supported: bool
    authentication: str


CODEX_ACCOUNT_TIMEOUT_SECONDS = 10.0


async def _output(
    executable: str | None, *args: str, profile: EnvProfile, require_success: bool = False
) -> str | None:
    if executable is None:
        return None
    result = await run_provider_command(executable, *args, profile=profile)
    if result is None or (require_success and result[0] != 0):
        return None
    return result[1]


async def _version(executable: str | None, profile: EnvProfile) -> str | None:
    text = await _output(executable, "--version", profile=profile, require_success=True)
    lines = (text or "").strip().splitlines()
    return lines[0] if lines else None


def _codex_sdk_available() -> bool:
    # The SDK brings its own program, which would sidestep AGENTOS_PROVIDER_PATH.
    if "AGENTOS_PROVIDER_PATH" in os.environ and find_provider_executable("codex") is None:
        return False
    return importlib.util.find_spec("openai_codex") is not None


async def _codex_authentication() -> str:
    if not _codex_sdk_available():
        return "UNKNOWN"
    from app.providers.codex.adapter import CodexSDKProvider

    try:
        async with asyncio.timeout(CODEX_ACCOUNT_TIMEOUT_SECONDS):
            signed_in = await CodexSDKProvider().account_signed_in()
    except Exception:
        return "UNKNOWN"
    return "AUTHENTICATED" if signed_in else "UNAUTHENTICATED"


async def discover_providers(*, check_auth: bool = False) -> list[ProviderDiscovery]:
    """Find installed coding agents using local commands only.

    Copilot has no local sign-in check: asking it needs a live prompt on the user's account, so
    that happens only with ``check_auth=True``. Otherwise its sign-in state is UNKNOWN.
    """
    agy = find_provider_executable("agy")
    copilot = find_provider_executable("copilot")
    codex = find_provider_executable("codex")
    codex_sdk_installed = _codex_sdk_available()

    async def copilot_user() -> str | None:
        if not check_auth:
            return None
        args = ("-p", "/user", "--silent", "--output-format", "json")
        return await _output(copilot, *args, profile=EnvProfile.COPILOT)

    (
        agy_version,
        copilot_version,
        codex_version,
        agy_acp_help,
        copilot_acp_help,
        agy_usage_help,
        agy_login,
        copilot_account,
        codex_authentication,
    ) = await asyncio.gather(
        _version(agy, EnvProfile.ANTIGRAVITY),
        _version(copilot, EnvProfile.COPILOT),
        _version(codex, EnvProfile.CODEX),
        _output(agy, "acp", "--help", profile=EnvProfile.ANTIGRAVITY),
        _output(copilot, "--acp", "--help", profile=EnvProfile.COPILOT),
        _output(agy, "usage", "--help", profile=EnvProfile.ANTIGRAVITY),
        _output(agy, "login", "--status", profile=EnvProfile.ANTIGRAVITY),
        copilot_user(),
        _codex_authentication(),
    )
    agy_authentication = (
        "AUTHENTICATED" if agy_login and "Signed in as" in agy_login else "UNKNOWN"
    )
    copilot_authentication = (
        "AUTHENTICATED"
        if copilot_account and "session.start" in copilot_account
        else "UNKNOWN"
    )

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
            executable_path=codex or ("openai-codex" if codex_sdk_installed else None),
            version=codex_version,
            acp_supported=False,
            usage_supported=codex_sdk_installed,
            authentication=codex_authentication,
        ),
    ]

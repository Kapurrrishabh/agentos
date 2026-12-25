"""Deterministic subprocess environment allowlisting for AgentOS.

Stage 0.1R2 remediated primitive. Does not launch any subprocesses. Builds
minimal allowlisted environments strictly from ``os.environ`` (never accepting
a caller-supplied replacement parent environment through the public API),
validates every copied and override value (null-free ``str``), protects
execution-critical variables unconditionally from caller overrides, and fails
closed on unknown profiles or unapproved variable names.

Allowlists are grounded in the existing provider integrations inspected in
``backend/app/providers/acp_client.py`` plus standard POSIX/macOS essentials.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum

# Minimal benign runtime variables permitted across all profiles.
BASE_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "SHELL",
        "TERM",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "NO_COLOR",
        "COLORTERM",
    }
)

# Execution-critical keys that must NEVER be overridden through ``extra_env``.
PROTECTED_EXECUTION_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
    }
)


class EnvProfile(StrEnum):
    """Supported subprocess environment isolation profiles."""

    BASE = "base"
    CODEX = "codex"
    ANTIGRAVITY = "antigravity"
    COPILOT = "copilot"
    VERIFICATION = "verification"


_PROFILE_ALLOWLISTS: dict[EnvProfile, frozenset[str]] = {
    EnvProfile.BASE: BASE_ALLOWED_KEYS,
    # Codex uses native ChatGPT account authentication stored under HOME; no API key env vars.
    EnvProfile.CODEX: BASE_ALLOWED_KEYS,
    # Antigravity receives only its documented CLI option — never COPILOT_*, GH_TOKEN, GITHUB_TOKEN.
    EnvProfile.ANTIGRAVITY: BASE_ALLOWED_KEYS | frozenset({"AGY_CLI_MAC_OPTION_AS_ALT"}),
    # Copilot receives only its documented Copilot/GitHub variables — never unrelated provider keys.
    EnvProfile.COPILOT: BASE_ALLOWED_KEYS
    | frozenset(
        {
            "COPILOT_GH_HOST",
            "COPILOT_PROVIDER_API_KEY",
            "COPILOT_PROVIDERS_CONFIG",
            "COPILOT_GITHUB_TOKEN",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "GH_HOST",
        }
    ),
    # Verification commands receive no provider API keys or auth tokens of any kind.
    EnvProfile.VERIFICATION: BASE_ALLOWED_KEYS | frozenset({"PYTHONDONTWRITEBYTECODE"}),
}

# Seen by the commands that only a person may give, such as ``agentos files``.
INSIDE_AN_AGENT = "AGENTOS_INSIDE_AGENT"
_PROFILE_DEFAULTS: dict[EnvProfile, dict[str, str]] = {
    EnvProfile.CODEX: {INSIDE_AN_AGENT: "1"},
    EnvProfile.ANTIGRAVITY: {INSIDE_AN_AGENT: "1"},
    EnvProfile.COPILOT: {INSIDE_AN_AGENT: "1"},
    EnvProfile.VERIFICATION: {"PYTHONDONTWRITEBYTECODE": "1", INSIDE_AN_AGENT: "1"},
}


class UnknownEnvProfileError(ValueError):
    """Raised when an unknown subprocess environment profile is requested."""


class DisallowedEnvVariableError(ValueError):
    """Raised when a caller attempts to inject a variable disallowed by the profile."""


class ProtectedEnvVariableError(DisallowedEnvVariableError):
    """Raised when a caller attempts to override a protected execution-critical variable."""


class InvalidEnvValueError(ValueError):
    """Raised when an environment variable value is not a valid null-free string."""


def _read_parent_environment() -> Mapping[str, str]:
    """Private internal seam returning the process parent environment.

    Exists solely to allow deterministic unit testing via monkeypatching
    without exposing any parent-environment replacement parameter on the public
    ``SubprocessEnvSanitizer.sanitize()`` API.
    """
    return os.environ


def _resolve_profile(profile: EnvProfile | str) -> EnvProfile:
    if isinstance(profile, EnvProfile):
        return profile
    if isinstance(profile, str):
        normalized = profile.strip().lower()
        try:
            return EnvProfile(normalized)
        except ValueError:
            pass
    raise UnknownEnvProfileError(f"Unknown subprocess environment profile: {profile!r}.")


def _validate_env_value(key: str, value: object) -> str:
    if not isinstance(value, str):
        raise InvalidEnvValueError(
            f"Environment variable '{key}' value must be str, got {type(value).__name__}."
        )
    if "\x00" in value:
        raise InvalidEnvValueError(f"Environment variable '{key}' value contains a null byte.")
    return value


class SubprocessEnvSanitizer:
    """Builds minimal, allowlisted environment mappings for subprocess profiles."""

    def allowed_keys(self, profile: EnvProfile | str) -> frozenset[str]:
        """Return the exact immutable set of allowlisted keys for ``profile``."""
        resolved = _resolve_profile(profile)
        return _PROFILE_ALLOWLISTS[resolved]

    def sanitize(
        self,
        profile: EnvProfile | str,
        *,
        extra_env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """Return a new sanitized environment mapping without mutating inputs.

        Reads the parent environment exclusively from ``os.environ`` via the
        private ``_read_parent_environment()`` seam. Protected execution keys
        can never be overridden through the public API.

        Raises:
            UnknownEnvProfileError: If ``profile`` is unrecognized.
            DisallowedEnvVariableError: If ``extra_env`` contains any disallowed key.
            ProtectedEnvVariableError: If ``extra_env`` targets any key in
                ``PROTECTED_EXECUTION_KEYS``.
            InvalidEnvValueError: If any copied or supplied value is not a
                null-free ``str``.
        """
        resolved = _resolve_profile(profile)
        allowed = _PROFILE_ALLOWLISTS[resolved]
        source = _read_parent_environment()

        sanitized: dict[str, str] = {}
        for key in allowed:
            if key in source:
                sanitized[key] = _validate_env_value(key, source[key])

        for key, default_value in _PROFILE_DEFAULTS.get(resolved, {}).items():
            sanitized.setdefault(key, default_value)

        if extra_env is not None:
            disallowed = sorted(key for key in extra_env if key not in allowed)
            if disallowed:
                raise DisallowedEnvVariableError(
                    f"Variables disallowed for profile '{resolved.value}': "
                    f"{', '.join(disallowed)}"
                )
            protected = sorted(key for key in extra_env if key in PROTECTED_EXECUTION_KEYS)
            if protected:
                raise ProtectedEnvVariableError(
                    f"Protected execution variables cannot be overridden via extra_env "
                    f"for profile '{resolved.value}': {', '.join(protected)}"
                )
            for key, value in extra_env.items():
                sanitized[key] = _validate_env_value(key, value)

        return sanitized

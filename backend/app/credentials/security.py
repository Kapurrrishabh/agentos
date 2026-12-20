"""Security guards, OS Keychain verification, and secret redaction for AgentOS."""

from __future__ import annotations

import platform
import re
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict

# Explicitly allowlisted secure OS keyring backend module+class prefixes.
_SECURE_BACKEND_PREFIXES: tuple[str, ...] = (
    "keyring.backends.macOS.Keyring",
    "keyring.backends.SecretService.Keyring",
    "keyring.backends.kwallet.DBusKeyring",
    "keyring.backends.Windows.WinVaultKeyring",
)

# Explicitly rejected insecure / non-persistent keyring backend markers.
_INSECURE_MARKERS: tuple[str, ...] = (
    "fail",
    "null",
    "plaintext",
    "unencrypted",
    "keyrings.alt",
)

# Common provider API key shapes redacted defensively even if unregistered.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bgsk_[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bsk-or-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\btvly-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bBSA[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bexa-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
)


class SecureBackendError(RuntimeError):
    """Raised when no verified secure OS credential store is available."""


class CredentialValidationError(ValueError):
    """Raised when a credential fails format validation or authorization checks."""


class KeychainBackendStatus(BaseModel):
    """Non-secret inspection result for the active OS keyring backend."""

    model_config = ConfigDict(extra="forbid")

    platform: str
    backend_name: str
    backend_module: str
    is_secure: bool
    available: bool
    reason: str


class SecretRedactor:
    """In-memory redactor preventing known secrets and key-shaped tokens from leaking."""

    def __init__(self, initial_secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = set()
        for value in initial_secrets:
            self.register(value)

    def register(self, secret: str | None) -> None:
        if secret and len(secret.strip()) >= 6:
            self._secrets.add(secret.strip())

    def clear(self) -> None:
        self._secrets.clear()

    def redact(self, text: str) -> str:
        if not text:
            return text
        result = text
        # Replace longest secrets first so overlapping substrings cannot leak prefixes.
        for secret in sorted(self._secrets, key=len, reverse=True):
            if secret in result:
                result = result.replace(secret, "[REDACTED]")
        for pattern in _SECRET_PATTERNS:
            result = pattern.sub("[REDACTED]", result)
        return result

    def redact_mapping(self, data: dict[str, Any]) -> dict[str, Any]:
        redacted: dict[str, Any] = {}
        for key, value in data.items():
            if isinstance(value, str):
                redacted[key] = self.redact(value)
            elif isinstance(value, dict):
                redacted[key] = self.redact_mapping(value)
            elif isinstance(value, list):
                redacted[key] = [
                    self.redact(item) if isinstance(item, str) else item for item in value
                ]
            else:
                redacted[key] = value
        return redacted


def assert_no_secret_in_payload(payload: object, secrets: Iterable[str]) -> None:
    """Raise CredentialValidationError if any supplied secret appears in payload."""
    serialized = repr(payload)
    for secret in secrets:
        clean = secret.strip()
        if clean and len(clean) >= 6 and clean in serialized:
            raise CredentialValidationError(
                "Secret leakage detected in non-secret payload; operation aborted."
            )


def _backend_fqn(backend: object) -> str:
    cls = backend.__class__
    return f"{cls.__module__}.{cls.__qualname__}"


def _unwrap_chainer_backend(backend: object) -> object | None:
    backends = getattr(backend, "backends", None)
    if not isinstance(backends, list | tuple):
        return None
    for candidate in backends:
        fqn = _backend_fqn(candidate)
        if any(fqn.startswith(prefix) for prefix in _SECURE_BACKEND_PREFIXES):
            return candidate
    return None


def verify_secure_keyring_backend(
    backend: object | None = None,
    *,
    allow_test_backend: bool = False,
) -> KeychainBackendStatus:
    """Verify the active keyring backend is an approved secure OS store.

    Refuses Fail, Null, Plaintext, and unknown backends. Never silently falls back
    to plaintext storage.
    """
    os_name = platform.system()
    try:
        if backend is None:
            import keyring

            resolved = keyring.get_keyring()
        else:
            resolved = backend
    except Exception as exc:
        return KeychainBackendStatus(
            platform=os_name,
            backend_name="unavailable",
            backend_module="unavailable",
            is_secure=False,
            available=False,
            reason=f"Keyring unavailable: {type(exc).__name__}",
        )

    fqn = _backend_fqn(resolved)
    cls_name = resolved.__class__.__qualname__
    cls_mod = resolved.__class__.__module__
    lower_fqn = fqn.lower()

    if allow_test_backend and cls_name == "InMemoryTestKeyring":
        return KeychainBackendStatus(
            platform=os_name,
            backend_name=cls_name,
            backend_module=cls_mod,
            is_secure=True,
            available=True,
            reason="Explicitly injected in-memory test keyring backend.",
        )

    # Unwrap keyring's ChainerBackend only when it resolves to an allowlisted OS store.
    if cls_name == "ChainerBackend":
        inner = _unwrap_chainer_backend(resolved)
        if inner is not None:
            inner_fqn = _backend_fqn(inner)
            return KeychainBackendStatus(
                platform=os_name,
                backend_name=inner.__class__.__qualname__,
                backend_module=inner.__class__.__module__,
                is_secure=True,
                available=True,
                reason=f"Verified secure backend via ChainerBackend: {inner_fqn}",
            )
        return KeychainBackendStatus(
            platform=os_name,
            backend_name=cls_name,
            backend_module=cls_mod,
            is_secure=False,
            available=False,
            reason=(
                "ChainerBackend contains no verified secure OS keyring backend; "
                "plaintext fallback is forbidden."
            ),
        )

    if any(marker in lower_fqn for marker in _INSECURE_MARKERS):
        return KeychainBackendStatus(
            platform=os_name,
            backend_name=cls_name,
            backend_module=cls_mod,
            is_secure=False,
            available=False,
            reason=(
                f"Rejected insecure keyring backend '{fqn}'; "
                "AgentOS never falls back to plaintext credential storage."
            ),
        )

    if any(fqn.startswith(prefix) for prefix in _SECURE_BACKEND_PREFIXES):
        return KeychainBackendStatus(
            platform=os_name,
            backend_name=cls_name,
            backend_module=cls_mod,
            is_secure=True,
            available=True,
            reason=f"Verified native secure OS credential backend: {fqn}",
        )

    return KeychainBackendStatus(
        platform=os_name,
        backend_name=cls_name,
        backend_module=cls_mod,
        is_secure=False,
        available=False,
        reason=(
            f"Unrecognized keyring backend '{fqn}'; refusing to store credentials "
            "without verified OS-level encryption."
        ),
    )

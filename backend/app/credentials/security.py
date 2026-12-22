"""Security guards, OS Keychain verification, and secret redaction for AgentOS."""

from __future__ import annotations

import platform
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from app.security.redaction import SecretRedactor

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

__all__ = [
    "CredentialValidationError",
    "KeychainBackendStatus",
    "SecretRedactor",
    "SecureBackendError",
    "assert_no_secret_in_payload",
    "secure_store",
    "verify_secure_keyring_backend",
]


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


def assert_no_secret_in_payload(payload: object, secrets: Iterable[str]) -> None:
    """Raise CredentialValidationError if any non-empty supplied secret appears in payload.

    Follows the same short-secret contract as ``SecretRedactor.register()``:
    ignores only non-strings, empty strings, and whitespace-only values. Fails
    closed if ``repr(payload)`` raises without exposing the payload or exception.
    """
    try:
        serialized = repr(payload)
    except Exception:
        raise CredentialValidationError(
            "Unable to serialize payload for secret-leakage verification; operation aborted."
        ) from None
    for secret in secrets:
        if not isinstance(secret, str):
            continue
        clean = secret.strip()
        if clean and clean in serialized:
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


def secure_store(backend: object) -> object:
    """Return the verified store itself, never a chain that may write somewhere else first."""
    if backend.__class__.__qualname__ != "ChainerBackend":
        return backend
    inner = _unwrap_chainer_backend(backend)
    if inner is None:
        raise SecureBackendError("The keyring chain contains no verified secure store.")
    return inner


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

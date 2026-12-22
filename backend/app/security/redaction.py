"""Shared in-memory secret redaction service for AgentOS.

This module is the single authoritative implementation of ``SecretRedactor``
(re-exported by ``app.credentials.security`` for backward compatibility).

Registration contract (Stage 0.1R):
- Every non-empty, non-whitespace string passed to ``register()`` is stored in
  memory and redacted longest-first. No silent minimum-length cutoff is applied.
- Caution: registering very short secrets (e.g., 1–3 characters) can redact
  ordinary matching substrings. Callers should register actual secret values.

Supported recursive types in ``redact_value()``:
- ``None``, ``bool``, ``int``, ``float`` (returned unchanged).
- ``str``, ``bytes`` (decoded UTF-8 with replacement), ``Mapping`` (both keys
  and values recursively redacted; raises ``RedactionKeyCollisionError`` if
  distinct keys collide after redaction), ``list``, ``tuple``, Pydantic
  ``BaseModel``, and dataclass instances (redacted recursively).
- ``set`` and ``frozenset`` are intentionally transformed into deterministically
  ordered ``list`` outputs after redaction so unhashable redacted elements
  (e.g., frozen dataclasses converted to dicts) never raise ``TypeError`` and
  distinct values colliding on ``[REDACTED]`` are preserved rather than dropped.
- Unsupported arbitrary Python objects are NOT returned unchanged: they are
  safely redacted via ``redact_text(repr(value))`` (falling back to
  ``REDACTED_MARKER`` if ``repr()`` raises).

Known limitations of pattern-based redaction:
- Opaque high-entropy secrets lacking recognized prefixes or assignment labels
  cannot be detected reliably without first registering them via ``register()``.
- Binary, base64-encoded, URL-encoded, or split/chunked secrets are not decoded
  or reassembled before matching.
- Custom vendor header formats outside standard Bearer/AWS/key patterns may not
  match built-in regexes.
Pattern matching is a defense-in-depth layer, never a substitute for keeping
secrets out of untrusted prompts, logs, and repositories.
"""

from __future__ import annotations

import base64
import dataclasses
import re
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel

REDACTED_MARKER = "[REDACTED]"

_FULL_MATCH_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Multiline PEM private-key blocks.
    re.compile(
        # A block cut off before its footer is still a key.
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
        r"(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----|[A-Za-z0-9+/=\s\\]*)"
    ),
    # GitHub & Copilot tokens (classic + fine-grained).
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    # AWS access key IDs.
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    # Slack bot/user/app tokens.
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"\bxapp-[0-9A-Za-z-]{10,}\b"),
    # JWT-like three-segment tokens (header.payload.signature).
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    # Common provider API key shapes (preserved from prior credentials/security.py + sk-proj-*).
    re.compile(r"\bgsk_[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bsk-or-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bsk-proj-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\btvly-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bBSA[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bexa-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bhf_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
)

# Names whose value is a secret wherever they are assigned. The separator may be JSON's
# `": "`, so an optional quote is allowed on both sides of it.
_SECRET_NAME = (
    r"[A-Z0-9_.-]*(?:API[_-]?KEY|ACCESS[_-]?KEY|SECRET[_-]?KEY|PRIVATE[_-]?KEY|ACCOUNT[_-]?KEY|"
    r"AUTH[_-]?TOKEN|ACCESS[_-]?TOKEN|REFRESH[_-]?TOKEN|SESSION[_-]?TOKEN|ID[_-]?TOKEN|"
    r"BEARER[_-]?TOKEN|CLIENT[_-]?SECRET|WEBHOOK[_-]?SECRET|GITHUB[_-]?TOKEN|GH[_-]?TOKEN|"
    r"PASSWORD|PASSWD|PASSPHRASE)"
)
_QUOTE = r"""(?:\\?["'])"""

_GROUPED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # URL userinfo in any scheme: user:pass@, :pass@, or a bare token@.
    (
        re.compile(
            r"(\b[a-z][a-z0-9+.-]{1,20}://)(?!\[REDACTED\]@)"
            r"([^/\s:@\"'<>]*:[^/\s@\"'<>]+|[^/\s:@\"'<>]{8,})(@)",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED_MARKER}\3",
    ),
    # Authorization header values.
    (
        re.compile(r"(\bBearer\s+)([A-Za-z0-9._~+/=-]{10,})", re.IGNORECASE),
        rf"\1{REDACTED_MARKER}",
    ),
    (
        re.compile(r"(\bBasic\s+)([A-Za-z0-9+/]{8,}={0,2})(?=[\s\"',;]|$)"),
        rf"\1{REDACTED_MARKER}",
    ),
    (
        re.compile(
            r"(\bAuthorization\s*:\s*(?:Token|ApiKey|Key)\s+)([^\s\"',;]{8,})", re.IGNORECASE
        ),
        rf"\1{REDACTED_MARKER}",
    ),
    (
        re.compile(
            r"([?&](?:access_token|auth_token|api_?key|key|token|secret|sig|signature)=)"
            r"(?!\[REDACTED\])([^&\s\"'<>#]{8,})",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED_MARKER}",
    ),
    # Docker's older form without an equals sign.
    (
        re.compile(
            rf"(^[ \t]*ENV[ \t]+{_SECRET_NAME}[ \t]+)(?!\[REDACTED\])([^\s=]{{8,}})",
            re.IGNORECASE | re.MULTILINE,
        ),
        rf"\1{REDACTED_MARKER}",
    ),
    # Quoted values may hold any character, so the quotes decide where the secret ends.
    (
        re.compile(
            rf"(\b{_SECRET_NAME}{_QUOTE}?\s*[:=]\s*)({_QUOTE})(?!\[REDACTED\])"
            rf"([^\"'\r\n\\]{{4,}})({_QUOTE})",
            re.IGNORECASE,
        ),
        rf"\1\2{REDACTED_MARKER}\4",
    ),
    # Unquoted values, as in .env files, shell exports and headers.
    (
        re.compile(
            # A call or a lookup such as get_password(user) is code, not a value.
            rf"(\b{_SECRET_NAME}\s*[:=]\s*)(?!\[REDACTED\])(?![A-Za-z_][\w.]*[(\[])"
            r"([A-Za-z0-9._~+/=!@#%^&*-]{8,})",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED_MARKER}",
    ),
)

_MAX_RECURSION_DEPTH = 32


class RedactionKeyCollisionError(ValueError):
    """Raised when distinct mapping keys collide after redaction.

    Never includes original secret-bearing keys in the exception message.
    """


def _looks_generated(value: str) -> bool:
    return (
        len(value) >= 12
        and not any(ch.isspace() for ch in value)
        and any(ch.isdigit() for ch in value)
        and any(ch.isalpha() for ch in value)
    )


# Values that documentation, tests and templates use in place of a real one.
# The whole value has to be one: a real password may well contain "$" or start with "my".
_PLACEHOLDER = re.compile(
    r"(?:\$\{[^{}]+\}|\$[A-Za-z_]\w*|\$\([^()]+\)|\{\{[^{}]+\}\}|\{[A-Za-z_][^{}]*\}|<[^<>]+>|"
    r"%\(\w+\)s|%s|\[REDACTED\])+|"
    r"(?:your|my|some|an?|the|example|sample|test|fake|dummy|placeholder|changeme|insert|x{3,})"
    r"(?:[-_ .](?:[A-Za-z]{2,14}|\d{1,4}))*",
    re.I,
)
_SAMPLE_PASSWORDS = frozenset(
    "admin changeme example guest pass passwd password postgres root secret test user".split()
)


_SETTINGS_FILE = re.compile(
    r"(?:^|/)(?:\.env(?:\.[\w-]+)?|\.envrc|(?:Docker|Container|Make|Proc|Jenkins)file"
    r"(?:\.[\w-]+)?|\.(?:bash|zsh|profile)\w*)$|"
    r"\.(?:ini|cfg|conf|properties|ya?ml|toml|env|sh|bash|zsh|fish|mk|tfvars|dockerfile)$",
    re.I,
)


def _is_basic_login(value: str) -> bool:
    try:
        return b":" in base64.b64decode(value + "=" * (-len(value) % 4), validate=True)
    except ValueError:
        return False


def _is_word(value: str) -> bool:
    """Whether ``value`` reads like a name, such as ``oauth2_client`` or ``encodeBase64String``.

    Generated values switch between letters and digits again and again.
    """
    changes = len(re.findall(r"[A-Za-z_](?=\d)|\d(?=[A-Za-z_])", value))
    return bool(re.fullmatch(r"[A-Za-z_]\w*", value)) and changes < 3


def _is_real_in_code(value: str, prefix: str, *, names_allowed: bool = False) -> bool:
    """Whether a value found in source code is a secret, not a name, a template or a sample.

    ``names_allowed`` is for unquoted values: there, ``settings.oauth2_secret`` is a variable.
    """
    if names_allowed and all(_is_word(part) for part in value.rstrip("`;,)").split(".")):
        return False
    if prefix.rstrip().lower().endswith("basic"):
        return _is_basic_login(value)
    if "://" in prefix:
        password = value.rpartition(":")[2]
        return not (_PLACEHOLDER.fullmatch(password) or password.lower() in _SAMPLE_PASSWORDS)
    value = value.rstrip("`;,)")
    if value.startswith("$") and not value.startswith(("${", "$(")) and not _is_word(value[1:]):
        return _looks_generated(value)  # "$k9Xm2Pq8LzT4" is no variable.
    return _looks_generated(value) and not _PLACEHOLDER.fullmatch(value)


def _safe_redacted_sort_key(redacted_value: Any) -> tuple[str, str]:
    """Build a deterministic sort key strictly from an already-redacted value."""
    type_name = type(redacted_value).__qualname__
    try:
        rendered = repr(redacted_value)
    except Exception:
        rendered = REDACTED_MARKER
    return (type_name, rendered)


class SecretRedactor:
    """In-memory redactor preventing registered and patterned secrets from leaking."""

    def __init__(self, initial_secrets: Iterable[str | None] = ()) -> None:
        self._secrets: set[str] = set()
        self.register_many(initial_secrets)

    def register(self, secret: str | None) -> None:
        """Register any non-empty, non-whitespace secret in memory only.

        Never logs or persists secret values. No silent length cutoff is applied;
        avoid registering trivial 1–3 character strings that match ordinary text.
        """
        if not isinstance(secret, str):
            return
        if not secret or secret.strip() == "":
            return
        self._secrets.add(secret.strip())

    def register_many(self, secrets: Iterable[str | None]) -> None:
        """Register multiple secret values in memory."""
        for value in secrets:
            self.register(value)

    def clear(self) -> None:
        """Remove all registered runtime secrets from memory."""
        self._secrets.clear()

    def redact_text(self, text: Any) -> str:
        """Redact registered secrets and recognized patterns from ``text``.

        Handles ``None`` (returns ``""``) and non-string values safely without
        raising or logging original values. Idempotent on already-redacted text.
        """
        if text is None:
            return ""
        if not isinstance(text, str):
            try:
                result = str(text)
            except Exception:
                return REDACTED_MARKER
        else:
            result = text

        if not result:
            return result

        # Replace longest registered secrets first so overlapping substrings cannot leak prefixes.
        for secret in sorted(self._secrets, key=len, reverse=True):
            if secret in result:
                result = result.replace(secret, REDACTED_MARKER)

        for pattern in _FULL_MATCH_PATTERNS:
            result = pattern.sub(REDACTED_MARKER, result)

        for pattern, replacement in _GROUPED_PATTERNS:
            result = pattern.sub(replacement, result)

        return result

    def redact(self, text: Any) -> str:
        """Backward-compatible alias for ``redact_text``."""
        return self.redact_text(text)

    def contains_secret(
        self, text: Any, *, source_code: bool = False, file_name: str = ""
    ) -> bool:
        """Return True if ``text`` matches any registered secret or secret pattern.

        ``source_code=True`` is for files about to be committed. There, a value assigned to a
        name like ``password`` counts only if it looks generated, because ordinary code such as
        ``password = form.password`` would otherwise block every commit. In a settings file,
        recognised by ``file_name``, there are no variables, so every such value is checked.

        Fails closed (returns True) if input cannot be safely decoded or scanned.
        """
        if text is None:
            return False
        if isinstance(text, bytes):
            try:
                decoded = text.decode("utf-8")
            except UnicodeDecodeError:
                if not source_code:
                    return True
                # An image or a Latin-1 file is normal in a repository. Keys are plain ASCII, so
                # they are still found between the bytes that cannot be decoded.
                decoded = text.decode("utf-8", errors="replace")
            # UTF-16 text is ASCII with a NUL beside every character.
            candidate = decoded.replace("\0", "") if source_code else decoded
        elif isinstance(text, str):
            candidate = text
        else:
            try:
                candidate = str(text)
            except Exception:
                return True
        if not candidate:
            return False
        try:
            for secret in self._secrets:
                if secret in candidate:
                    return True
            for pattern in _FULL_MATCH_PATTERNS:
                if pattern.search(candidate):
                    return True
            settings = bool(_SETTINGS_FILE.search(file_name))
            for position, (pattern, _replacement) in enumerate(_GROUPED_PATTERNS):
                if not source_code:
                    if pattern.search(candidate):
                        return True
                    continue
                quoted = position == len(_GROUPED_PATTERNS) - 2
                names = position == len(_GROUPED_PATTERNS) - 1 and not settings
                for match in pattern.finditer(candidate):
                    value = match.group(3 if quoted else 2)
                    if _is_real_in_code(value, match.group(1), names_allowed=names):
                        return True
        except Exception:
            return True
        return False

    def _redact_mapping_key(self, key: Any, *, _depth: int) -> Any:
        """Recursively redact a mapping key without leaking secrets or dropping type safety."""
        if _depth > _MAX_RECURSION_DEPTH:
            return REDACTED_MARKER
        if key is None or isinstance(key, bool | int | float):
            return key
        if isinstance(key, str):
            return self.redact_text(key)
        if isinstance(key, bytes):
            try:
                decoded = key.decode("utf-8", errors="replace")
            except Exception:
                return REDACTED_MARKER
            return self.redact_text(decoded)
        if isinstance(key, tuple):
            transformed = tuple(self.redact_value(elem, _depth=_depth + 1) for elem in key)
            try:
                hash(transformed)
            except TypeError:
                try:
                    return self.redact_text(repr(transformed))
                except Exception:
                    return REDACTED_MARKER
            return transformed
        if (
            isinstance(key, BaseModel)
            or (dataclasses.is_dataclass(key) and not isinstance(key, type))
            or isinstance(key, frozenset)
        ):
            sanitized = self.redact_value(key, _depth=_depth + 1)
            try:
                return self.redact_text(repr(sanitized))
            except Exception:
                return REDACTED_MARKER
        try:
            rendered = repr(key)
        except Exception:
            return REDACTED_MARKER
        return self.redact_text(rendered)

    def redact_value(self, value: Any, *, _depth: int = 0) -> Any:
        """Recursively redact supported structures; safely redact unsupported objects.

        ``set`` and ``frozenset`` inputs intentionally return deterministically
        ordered ``list`` outputs after redaction so transformed unhashable items
        (e.g., frozen dataclasses → dicts) cannot raise ``TypeError`` and
        redaction collisions never silently discard entries.

        Mapping keys are recursively redacted; key collisions raise
        ``RedactionKeyCollisionError`` without exposing original keys.

        Unsupported arbitrary Python objects are serialized via ``repr()`` and
        redacted as text (falling back to ``REDACTED_MARKER`` if ``repr()`` raises)
        rather than being returned raw and unredacted.
        """
        if _depth > _MAX_RECURSION_DEPTH:
            return REDACTED_MARKER

        if value is None or isinstance(value, bool | int | float):
            return value
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, bytes):
            try:
                decoded = value.decode("utf-8", errors="replace")
            except Exception:
                return REDACTED_MARKER
            return self.redact_text(decoded)
        if isinstance(value, BaseModel):
            return self.redact_value(value.model_dump(mode="python"), _depth=_depth + 1)
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return {
                field.name: self.redact_value(getattr(value, field.name), _depth=_depth + 1)
                for field in dataclasses.fields(value)
            }
        if isinstance(value, Mapping):
            redacted_map: dict[Any, Any] = {}
            for k, v in value.items():
                safe_key = self._redact_mapping_key(k, _depth=_depth + 1)
                if safe_key in redacted_map:
                    raise RedactionKeyCollisionError(
                        "Redacted mapping keys collided; refusing to overwrite entry."
                    )
                redacted_map[safe_key] = self.redact_value(v, _depth=_depth + 1)
            return redacted_map
        if isinstance(value, list):
            return [self.redact_value(item, _depth=_depth + 1) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item, _depth=_depth + 1) for item in value)
        if isinstance(value, set | frozenset):
            redacted_items = [self.redact_value(item, _depth=_depth + 1) for item in value]
            return sorted(redacted_items, key=_safe_redacted_sort_key)

        # Safe fallback for unsupported arbitrary objects: never return raw object unredacted.
        try:
            rendered = repr(value)
        except Exception:
            return REDACTED_MARKER
        return self.redact_text(rendered)

    def redact_mapping(self, data: Mapping[str, Any]) -> dict[str, Any]:
        """Backward-compatible helper returning a recursively redacted dict."""
        result = self.redact_value(data)
        return dict(result) if isinstance(result, Mapping) else {}

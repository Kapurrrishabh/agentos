"""Deterministic, side-effect-free filesystem authorization policy for AgentOS.

Stage 0.1R2 remediated security primitive. It performs zero filesystem mutations
(never creates directories or modifies ``.gitignore``) and defaults to DENY
when required scope or policy information is missing.

Key contracts for downstream consumers:
- Always operate on ``decision.resolved_path`` (the canonical authorized path)
  rather than reusing an untrusted raw caller path.
- ``FileOperation.STAGE`` authorizes existing **regular files only** (never
  directories, symlinks, symlinked parents, missing targets, or special files).
  Deleted-file staging is NOT supported by this filesystem primitive and is
  denied with ``STAGE_TARGET_MISSING``; a future Git staging service must
  handle deletions through a separate Git-index-verified operation proving the
  exact tracked path and never staging a parent directory recursively.
- ``FileOperation.LIST`` authorizes existing **real directories only** (never
  regular files, missing paths, symlinks, symlinked parents, or special files).
  Directory enumeration does NOT implicitly authorize reading, writing, or
  staging child files. Always pass enumerated child entries through
  ``filter_list_entries()`` so sensitive, artifact, symlinked, and out-of-scope
  entries are excluded before exposing names to callers.
- Allow-scope matching defaults to case-sensitive (``allow_case_sensitive=True``)
  so case-insensitive volumes never broaden write, stage, or read scopes.
  Sensitive-file denial defaults to case-insensitive
  (``sensitive_case_sensitive=False``) so casing tricks like ``.ENV`` or
  ``CERT.PEM`` cannot bypass protection even when filesystem detection is
  unavailable.
"""

from __future__ import annotations

import os
import re
import stat
import unicodedata
from collections.abc import Iterable
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator

# Sensitive / credential / VCS patterns denied across READ, SEARCH, LIST, WRITE, and STAGE.
DEFAULT_SENSITIVE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_rsa.*",
    "id_ed25519",
    "id_ed25519.*",
    "id_ecdsa",
    "id_ecdsa.*",
    "id_dsa",
    "id_dsa.*",
    "*.ppk",
    "*.jks",
    "*.keystore",
    ".ssh/**",
    ".aws/**",
    ".gnupg/**",
    ".envrc",
    ".git-credentials",
    ".htpasswd",
    ".vault-token",
    ".docker/config.json",
    ".kube/config",
    "credentials.json",
    "credentials.yaml",
    "credentials.yml",
    "*-credentials.json",
    "*firebase-adminsdk*.json",
    "*.env",
    "*.tfvars",
    ".pgpass",
    ".my.cnf",
    "kubeconfig",
    "*.kdbx",
    ".dockercfg",
    "auth.json",
    "token.json",
    "passwords.txt",
    "*.ovpn",
    "client_secret*.json",
    "service-account*.json",
    "service_account*.json",
    "secrets.json",
    "secrets.toml",
    "secrets.yaml",
    "secrets.yml",
    "*.tfstate",
    "*.tfstate.*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "*.db",
    "*.sqlite",
    "*.sqlite3",
    "*.db-wal",
    "*.db-shm",
    ".git",
    ".git/**",
)

# Runtime, bytecode, test-cache, and AgentOS state artifacts excluded from
# SEARCH, LIST, WRITE, and STAGE decisions.
DEFAULT_ARTIFACT_PATTERNS: tuple[str, ...] = (
    "__pycache__",
    "__pycache__/**",
    "*.pyc",
    "*.pyo",
    ".pytest_cache",
    ".pytest_cache/**",
    ".ruff_cache",
    ".ruff_cache/**",
    ".mypy_cache",
    ".mypy_cache/**",
    ".agentos",
    ".agentos/**",
)

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_PATH_SEP_SPLIT_RE = re.compile(r"[/\\]")


class _PathWalkStatus(StrEnum):
    """Explicit outcome states for ``_has_symlink_component_from_root()``."""

    CLEAR = "CLEAR"
    SYMLINK = "SYMLINK"
    TRAVERSAL = "TRAVERSAL"
    UNINSPECTABLE = "UNINSPECTABLE"


def _contains_parent_traversal_component(raw_path: str) -> bool:
    """Return True if the unnormalized ``raw_path`` contains any complete ``..`` segment.

    Treats both ``/`` and ``\\`` as path separators without calling
    ``normpath()`` or ``resolve()``. Filenames containing embedded dots such as
    ``file..txt`` are NOT treated as parent-directory traversal.
    """
    return any(part == ".." for part in _PATH_SEP_SPLIT_RE.split(raw_path))


class InvalidGlobPatternError(ValueError):
    """Raised when a glob pattern is absolute, traverses parent dirs, or is malformed."""


class FileOperation(StrEnum):
    """Supported filesystem access operations."""

    READ = "READ"
    SEARCH = "SEARCH"
    LIST = "LIST"
    WRITE = "WRITE"
    STAGE = "STAGE"


def validate_glob_pattern(pattern: str) -> str:
    """Validate and normalize a relative, segment-aware glob pattern.

    Rejects non-strings, empty/whitespace-only patterns, null bytes, absolute
    patterns (leading ``/``, ``\\``, ``~``, or Windows drive prefixes), and any
    ``..`` traversal segment. Never silently strips leading slashes.
    """
    if not isinstance(pattern, str):
        raise InvalidGlobPatternError("Glob pattern must be a string.")
    if "\x00" in pattern:
        raise InvalidGlobPatternError("Glob pattern contains a null byte.")
    if not pattern or pattern.strip() == "":
        raise InvalidGlobPatternError("Glob pattern must not be empty or whitespace-only.")
    if pattern.startswith(("/", "\\", "~")) or _WINDOWS_DRIVE_RE.match(pattern):
        raise InvalidGlobPatternError(
            f"Absolute or home-relative glob pattern is forbidden: {pattern!r}."
        )

    normalized = pattern.replace("\\", "/")
    if normalized.endswith("/"):
        normalized = f"{normalized}**"
    normalized = re.sub(r"/+", "/", normalized)

    raw_segments = normalized.split("/")
    for seg in raw_segments:
        if seg == "..":
            raise InvalidGlobPatternError(
                f"Parent-directory traversal segment '..' is forbidden in pattern: {pattern!r}."
            )

    cleaned_segments = [seg for seg in raw_segments if seg and seg != "."]
    if not cleaned_segments:
        raise InvalidGlobPatternError(f"Glob pattern has no matchable segments: {pattern!r}.")
    return "/".join(cleaned_segments)


def detect_filesystem_case_sensitivity(root: str | Path) -> bool | None:
    """Read-only probe for whether the volume backing ``root`` is case-sensitive.

    Inspects an existing child entry containing ASCII letters using
    ``os.path.samefile`` without creating or modifying any files. Returns
    ``True`` if case-sensitive, ``False`` if case-insensitive, or ``None`` if
    detection is unavailable or indeterminate.
    """
    try:
        resolved = Path(root).expanduser().resolve(strict=True)
        if not resolved.is_dir():
            return None
        for entry in os.scandir(resolved):
            name = entry.name
            swapped = name.swapcase()
            if swapped == name:
                continue
            alt = resolved / swapped
            if not alt.exists():
                return True
            try:
                if os.path.samefile(entry.path, alt):
                    return False
                return True
            except OSError:
                return None
    except OSError:
        return None
    return None


class FilePolicyConfig(BaseModel):
    """Explicit authorization scope and pattern configuration for SafeFilePolicy.

    Defaults are fail-closed:
    - Empty ``allowed_write_patterns`` denies all ``WRITE`` and ``STAGE``.
    - Restricted ``allowed_read_patterns`` denies root ``LIST`` unless
      ``allow_root_list=True`` is explicitly set.
    - ``allow_case_sensitive=True`` prevents case-insensitive volumes from
      broadening configured read/write/stage allow scopes.
    - ``sensitive_case_sensitive=False`` denies sensitive/artifact patterns
      case-insensitively even when volume detection is unavailable.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_read_patterns: tuple[str, ...] | None = None
    allowed_write_patterns: tuple[str, ...] = ()
    extra_sensitive_patterns: tuple[str, ...] = ()
    extra_artifact_patterns: tuple[str, ...] = ()
    allow_root_list: bool = False
    allow_case_sensitive: bool = True
    sensitive_case_sensitive: bool = False

    @field_validator(
        "allowed_write_patterns",
        "extra_sensitive_patterns",
        "extra_artifact_patterns",
        mode="before",
    )
    @classmethod
    def _validate_pattern_tuple(cls, value: object) -> tuple[str, ...]:
        if value is None:
            raise InvalidGlobPatternError("Pattern tuple must not be None.")
        if isinstance(value, str | bytes):
            raise InvalidGlobPatternError("Patterns must be a sequence of strings, not a string.")
        try:
            items = tuple(value)  # type: ignore[arg-type]
        except TypeError as exc:
            raise InvalidGlobPatternError("Patterns must be an iterable of strings.") from exc
        return tuple(validate_glob_pattern(item) for item in items)

    @field_validator("allowed_read_patterns", mode="before")
    @classmethod
    def _validate_optional_pattern_tuple(cls, value: object) -> tuple[str, ...] | None:
        if value is None:
            return None
        if isinstance(value, str | bytes):
            raise InvalidGlobPatternError("Patterns must be a sequence of strings, not a string.")
        try:
            items = tuple(value)  # type: ignore[arg-type]
        except TypeError as exc:
            raise InvalidGlobPatternError("Patterns must be an iterable of strings.") from exc
        return tuple(validate_glob_pattern(item) for item in items)


class FileAccessDecision(BaseModel):
    """Structured authorization decision returned by SafeFilePolicy.

    Downstream consumers MUST use ``resolved_path`` rather than reusing an
    untrusted raw caller path.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed: bool
    operation: str
    reason_code: str
    reason: str
    canonical_root: str | None = None
    resolved_path: str | None = None
    relative_path: str | None = None


def _segment_to_regex(segment: str) -> str:
    out: list[str] = []
    for ch in segment:
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(ch))
    return "".join(out)


@lru_cache(maxsize=512)
def _compile_segment_glob(pattern: str, case_sensitive: bool) -> re.Pattern[str]:
    parts = [p for p in pattern.split("/") if p]
    if not parts:
        return re.compile(r"(?!x)x")  # never matches

    regex_parts: list[str] = ["^"]
    idx = 0
    while idx < len(parts):
        part = parts[idx]
        is_last = idx == len(parts) - 1
        if part == "**":
            if is_last:
                if idx > 0:
                    regex_parts.append("(?:/.*)?")
                else:
                    regex_parts.append(".*")
            elif idx == 0:
                regex_parts.append("(?:.+/)?")
            else:
                regex_parts.append("(?:/|/.+/)")
        else:
            seg = _segment_to_regex(part)
            if idx == 0 or parts[idx - 1] == "**":
                regex_parts.append(seg)
            else:
                regex_parts.append(f"/{seg}")
        idx += 1
    regex_parts.append("$")
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile("".join(regex_parts), flags)


def match_segment_glob(
    rel_posix: str,
    pattern: str,
    *,
    case_sensitive: bool = True,
) -> bool:
    """Match a POSIX relative path against a validated segment-aware glob pattern.

    Fails closed (returns ``False``) for any invalid, absolute, traversal,
    null-byte, or empty pattern or path.
    - ``*`` matches any characters except ``/``.
    - ``?`` matches a single character except ``/``.
    - ``**`` matches zero or more complete path segments.
    - Trailing ``/`` matches everything inside that directory (``dir/**``).
    """
    if not isinstance(rel_posix, str) or not rel_posix or "\x00" in rel_posix:
        return False
    try:
        norm_pat = validate_glob_pattern(pattern)
    except InvalidGlobPatternError:
        return False

    norm_path = rel_posix.replace("\\", "/")
    if norm_path.startswith("/") or ".." in norm_path.split("/"):
        return False
    if norm_path.startswith("./"):
        norm_path = norm_path[2:]
    if not norm_path:
        return False
    return bool(_compile_segment_glob(norm_pat, case_sensitive).match(norm_path))


def _matches_any_rule(
    rel_posix: str,
    patterns: tuple[str, ...],
    *,
    case_sensitive: bool,
    match_anywhere: bool,
) -> str | None:
    for raw_pat in patterns:
        try:
            norm = validate_glob_pattern(raw_pat)
        except InvalidGlobPatternError:
            continue
        if match_segment_glob(rel_posix, norm, case_sensitive=case_sensitive):
            return raw_pat
        if match_anywhere and not norm.startswith("**/"):
            if match_segment_glob(rel_posix, f"**/{norm}", case_sensitive=case_sensitive):
                return raw_pat
    return None


# Made to be shared. Its content is still searched for secrets.
_ENV_TEMPLATE = re.compile(r"(?:^|/)\.env\.(?:example|sample|template|dist)$", re.I)


def is_sensitive_name(relative_path: str) -> bool:
    """Whether a file of this name usually holds secrets, such as ``.env`` or a private key."""
    if _ENV_TEMPLATE.search(relative_path):
        return False
    rule = _matches_any_rule(
        relative_path, DEFAULT_SENSITIVE_PATTERNS, case_sensitive=False, match_anywhere=True
    )
    return rule is not None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _has_symlink_component_from_root(
    canonical_root: Path,
    raw_root: Path,
    raw_target: Path,
) -> tuple[_PathWalkStatus, Path | None]:
    """Walk path components from ``canonical_root`` to target using ``lstat()``.

    Returns an explicit ``(_PathWalkStatus, offending_path)`` tuple:
    - ``SYMLINK``: a component (parent, intermediate, final, or broken symlink)
      is a symbolic link.
    - ``TRAVERSAL``: a ``..`` component would leave ``canonical_root`` or an
      absolute target does not lie within ``canonical_root`` / ``raw_root``.
    - ``UNINSPECTABLE``: an unexpected filesystem ``OSError`` prevented
      inspection.
    - ``CLEAR``: verified symlink-free, inspectable, and root-contained walk.

    Never follows symlinks and never returns ``CLEAR`` after an unsafe or
    uninspectable component.
    """
    if raw_target.is_absolute():
        rel_parts: tuple[str, ...] | None = None
        for base in (canonical_root, raw_root):
            try:
                rel_parts = raw_target.relative_to(base).parts
                break
            except ValueError:
                continue
        if rel_parts is None:
            return _PathWalkStatus.TRAVERSAL, raw_target
    else:
        rel_parts = raw_target.parts

    current = canonical_root
    missing = False
    for part in rel_parts:
        if part in ("", "."):
            continue
        if part == "..":
            if current == canonical_root:
                return _PathWalkStatus.TRAVERSAL, current / ".."
            parent = current.parent
            if not _is_within(parent, canonical_root):
                return _PathWalkStatus.TRAVERSAL, parent
            current = parent
            continue
        current = current / part
        if missing:
            # Ancestor was already absent; keep checking remaining segments for '..'.
            continue
        try:
            st = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            missing = True
            continue
        except OSError:
            return _PathWalkStatus.UNINSPECTABLE, current
        if stat.S_ISLNK(st.st_mode):
            return _PathWalkStatus.SYMLINK, current
    return _PathWalkStatus.CLEAR, None


def _has_symlink_escape(candidate: Path, canonical_root: Path) -> tuple[bool, Path | None]:
    """Detect if candidate or any existing ancestor inside root is a symlink escaping root."""
    current = candidate
    checked: list[Path] = []
    while True:
        checked.append(current)
        if current == canonical_root:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent

    for node in checked:
        if node == canonical_root or not _is_within(node, canonical_root):
            continue
        try:
            if node.is_symlink():
                target = node.resolve(strict=False)
                if not _is_within(target, canonical_root):
                    return True, target
        except OSError:
            return True, None
    return False, None


def _parse_operation(operation: FileOperation | str | None) -> FileOperation | None:
    if isinstance(operation, FileOperation):
        return operation
    if not isinstance(operation, str):
        return None
    normalized = operation.strip().upper()
    try:
        return FileOperation(normalized)
    except ValueError:
        return None


def _validate_raw_path(raw: str | Path | None) -> tuple[str | None, str | None]:
    """Validate path without altering leading/trailing whitespace on valid filenames."""
    if raw is None:
        return None, "Path is missing."
    try:
        text = os.fspath(raw)
    except TypeError:
        return None, "Path type is invalid."
    if not isinstance(text, str):
        return None, "Path must be a string or PathLike."
    if "\x00" in text:
        return None, "Path contains a null byte."
    if not text or text.strip() == "":
        return None, "Path is empty or whitespace-only."
    return text, None


class SafeFilePolicy:
    """Centralized, fail-closed filesystem access policy for AgentOS."""

    def __init__(
        self,
        *,
        sensitive_patterns: tuple[str, ...] = DEFAULT_SENSITIVE_PATTERNS,
        artifact_patterns: tuple[str, ...] = DEFAULT_ARTIFACT_PATTERNS,
    ) -> None:
        self._sensitive_patterns = tuple(validate_glob_pattern(p) for p in sensitive_patterns)
        self._artifact_patterns = tuple(validate_glob_pattern(p) for p in artifact_patterns)

    def evaluate(
        self,
        project_root: str | Path | None,
        target_path: str | Path | None,
        operation: FileOperation | str | None,
        policy: FilePolicyConfig | None = None,
    ) -> FileAccessDecision:
        """Evaluate whether ``operation`` on ``target_path`` under ``project_root`` is allowed."""
        parsed_op = _parse_operation(operation)
        op_label = str(operation) if operation is not None else "UNKNOWN"
        if parsed_op is None:
            return FileAccessDecision(
                allowed=False,
                operation=op_label,
                reason_code="UNKNOWN_OPERATION",
                reason=f"Unsupported or missing file operation: {op_label!r}.",
            )

        if policy is None or not isinstance(policy, FilePolicyConfig):
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="MISSING_POLICY_CONFIG",
                reason="Explicit FilePolicyConfig is required; defaulting to DENY.",
            )

        root_text, root_err = _validate_raw_path(project_root)
        if root_err or root_text is None:
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="INVALID_ROOT",
                reason=root_err or "Project root is invalid.",
            )

        target_text, target_err = _validate_raw_path(target_path)
        if target_err or target_text is None:
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="INVALID_PATH",
                reason=target_err or "Target path is invalid.",
            )

        try:
            raw_root = Path(root_text).expanduser()
            raw_root_st = os.lstat(raw_root)
        except OSError as exc:
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="UNRESOLVED_ROOT",
                reason=f"Project root could not be resolved: {type(exc).__name__}.",
            )

        if stat.S_ISLNK(raw_root_st.st_mode) and parsed_op in {
            FileOperation.STAGE,
            FileOperation.LIST,
        }:
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code=(
                    "SYMLINK_STAGE_DENIED"
                    if parsed_op == FileOperation.STAGE
                    else "SYMLINK_LIST_DENIED"
                ),
                reason=f"Project root is a symbolic link; {parsed_op.value} denied.",
            )

        try:
            canonical_root = raw_root.resolve(strict=True)
            root_st = os.lstat(canonical_root)
        except OSError as exc:
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="UNRESOLVED_ROOT",
                reason=f"Project root could not be resolved: {type(exc).__name__}.",
            )

        if not stat.S_ISDIR(root_st.st_mode):
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="INVALID_ROOT",
                reason="Project root is not a real directory.",
                canonical_root=str(canonical_root),
            )

        # R13: Reject any complete '..' parent-directory component BEFORE normalization.
        if _contains_parent_traversal_component(target_text):
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="PATH_TRAVERSAL_DENIED",
                reason=(
                    "Parent-directory traversal ('..') is forbidden; "
                    "use direct project-relative paths."
                ),
                canonical_root=str(canonical_root),
            )

        raw_target = Path(target_text)
        joined = raw_target if raw_target.is_absolute() else (canonical_root / raw_target)
        lexical_path = Path(os.path.normpath(str(joined)))

        # For STAGE and LIST, reject ANY symlink, traversal, or uninspectable component.
        if parsed_op in {FileOperation.STAGE, FileOperation.LIST}:
            walk_status, walk_path = _has_symlink_component_from_root(
                canonical_root, raw_root, raw_target
            )
            if walk_status == _PathWalkStatus.SYMLINK:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code=(
                        "SYMLINK_STAGE_DENIED"
                        if parsed_op == FileOperation.STAGE
                        else "SYMLINK_LIST_DENIED"
                    ),
                    reason=(
                        f"Path traverses or targets a symbolic link; {parsed_op.value} denied."
                    ),
                    canonical_root=str(canonical_root),
                    resolved_path=str(walk_path) if walk_path is not None else None,
                )
            if walk_status == _PathWalkStatus.TRAVERSAL:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="PATH_TRAVERSAL_DENIED",
                    reason=(
                        "Path leaves the authorized project root during component walk; "
                        "denied."
                    ),
                    canonical_root=str(canonical_root),
                )
            if walk_status == _PathWalkStatus.UNINSPECTABLE:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="PATH_INSPECTION_FAILED",
                    reason=(
                        f"Path component could not be safely inspected; {parsed_op.value} denied."
                    ),
                    canonical_root=str(canonical_root),
                )

        escaped, escaped_target = _has_symlink_escape(lexical_path, canonical_root)
        if escaped:
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="SYMLINK_ESCAPE",
                reason="Path traverses a symlink pointing outside the authorized project root.",
                canonical_root=str(canonical_root),
                resolved_path=str(escaped_target) if escaped_target is not None else None,
            )

        try:
            resolved_target = joined.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="UNRESOLVED_PATH",
                reason=f"Target path could not be resolved: {type(exc).__name__}.",
                canonical_root=str(canonical_root),
            )

        if not _is_within(resolved_target, canonical_root):
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="OUTSIDE_ROOT",
                reason="Resolved path is outside the authorized project root.",
                canonical_root=str(canonical_root),
                resolved_path=str(resolved_target),
            )

        rel = resolved_target.relative_to(canonical_root)
        rel_posix = rel.as_posix()

        # Root target handling:
        # - STAGE on root is always denied (root is a directory).
        # - Restricted read scopes never implicitly authorize root LIST.
        if rel_posix == ".":
            if parsed_op == FileOperation.STAGE:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="DIRECTORY_STAGE_DENIED",
                    reason=(
                        "Project root is a directory; STAGE authorizes individual regular "
                        "files only."
                    ),
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=".",
                )
            if parsed_op == FileOperation.LIST:
                if policy.allowed_read_patterns is None or policy.allow_root_list:
                    return FileAccessDecision(
                        allowed=True,
                        operation=parsed_op.value,
                        reason_code="ALLOWED_ROOT_LIST",
                        reason=(
                            "Listing authorized project root is permitted (child entries must "
                            "still be filtered via filter_list_entries; LIST never grants READ)."
                        ),
                        canonical_root=str(canonical_root),
                        resolved_path=str(resolved_target),
                        relative_path=".",
                    )
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="ROOT_LIST_DENIED",
                    reason=(
                        "Root LIST is denied under restricted allowed_read_patterns unless "
                        "allow_root_list=True is explicitly configured."
                    ),
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=".",
                )
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="ROOT_OPERATION_DENIED",
                reason=f"Operation {parsed_op.value} cannot target the project root itself.",
                canonical_root=str(canonical_root),
                resolved_path=str(resolved_target),
                relative_path=".",
            )

        # R7: STAGE target-type enforcement (after containment, before sensitive/scope checks).
        if parsed_op == FileOperation.STAGE:
            try:
                target_st = os.lstat(lexical_path)
            except (FileNotFoundError, NotADirectoryError):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="STAGE_TARGET_MISSING",
                    reason=(
                        "STAGE target does not exist. Deleted-file staging is not supported "
                        "by SafeFilePolicy and requires a separate Git-index-verified operation."
                    ),
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            except OSError as exc:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="STAGE_TARGET_MISSING",
                    reason=f"STAGE target could not be inspected: {type(exc).__name__}.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )

            if stat.S_ISLNK(target_st.st_mode):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="SYMLINK_STAGE_DENIED",
                    reason="STAGE target is a symbolic link; only regular files are permitted.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            if stat.S_ISDIR(target_st.st_mode):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="DIRECTORY_STAGE_DENIED",
                    reason=(
                        "STAGE target is a directory; only individual regular files may be "
                        "authorized for staging."
                    ),
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            if not stat.S_ISREG(target_st.st_mode):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="STAGE_NON_REGULAR_TARGET",
                    reason=(
                        "STAGE target is a special non-regular file; only regular files "
                        "are permitted."
                    ),
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )

        # R8: LIST target-type enforcement (real directories only).
        if parsed_op == FileOperation.LIST:
            try:
                target_st = os.lstat(lexical_path)
            except (FileNotFoundError, NotADirectoryError):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="LIST_TARGET_MISSING",
                    reason="LIST target directory does not exist.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            except OSError as exc:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="LIST_TARGET_MISSING",
                    reason=f"LIST target could not be inspected: {type(exc).__name__}.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )

            if stat.S_ISLNK(target_st.st_mode):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="SYMLINK_LIST_DENIED",
                    reason="LIST target is a symbolic link; only real directories are permitted.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            if not stat.S_ISDIR(target_st.st_mode):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="LIST_TARGET_NOT_DIRECTORY",
                    reason="LIST target is not a directory; only real directories can be listed.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )

        # Sensitive & artifact denylists use sensitive_case_sensitive (default False).
        sensitive_rules = self._sensitive_patterns + policy.extra_sensitive_patterns
        matched_sensitive = _matches_any_rule(
            rel_posix,
            sensitive_rules,
            case_sensitive=policy.sensitive_case_sensitive,
            match_anywhere=True,
        )
        changes_template = parsed_op in {FileOperation.WRITE, FileOperation.STAGE} and bool(
            _ENV_TEMPLATE.search(rel_posix)
        )
        if matched_sensitive is not None and not changes_template:
            return FileAccessDecision(
                allowed=False,
                operation=parsed_op.value,
                reason_code="SENSITIVE_FILE_DENIED",
                reason=f"Path matches protected sensitive pattern '{matched_sensitive}'.",
                canonical_root=str(canonical_root),
                resolved_path=str(resolved_target),
                relative_path=rel_posix,
            )

        artifact_rules = self._artifact_patterns + policy.extra_artifact_patterns
        matched_artifact = _matches_any_rule(
            rel_posix,
            artifact_rules,
            case_sensitive=policy.sensitive_case_sensitive,
            match_anywhere=True,
        )

        # Allow-scope matching uses allow_case_sensitive (default True) so casing never widens.
        if parsed_op == FileOperation.STAGE:
            if matched_artifact is not None:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="FORBIDDEN_STAGE_ARTIFACT",
                    reason=f"Staging runtime/cache artifact '{matched_artifact}' is forbidden.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            if not policy.allowed_write_patterns:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="NO_WRITE_SCOPE",
                    reason="No allowed_write_patterns configured; STAGE defaults to DENY.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            if (
                _matches_any_rule(
                    rel_posix,
                    policy.allowed_write_patterns,
                    case_sensitive=policy.allow_case_sensitive,
                    match_anywhere=False,
                )
                is None
            ):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="OUTSIDE_WRITE_SCOPE",
                    reason="Path is outside configured allowed_write_patterns for STAGE.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            return FileAccessDecision(
                allowed=True,
                operation=parsed_op.value,
                reason_code="ALLOWED_STAGE",
                reason="Path is within write scope and cleared sensitive/artifact checks.",
                canonical_root=str(canonical_root),
                resolved_path=str(resolved_target),
                relative_path=rel_posix,
            )

        if parsed_op == FileOperation.WRITE:
            if matched_artifact is not None:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="FORBIDDEN_WRITE_ARTIFACT",
                    reason=f"Writing runtime/cache artifact '{matched_artifact}' is forbidden.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            if not policy.allowed_write_patterns:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="NO_WRITE_SCOPE",
                    reason="No allowed_write_patterns configured; WRITE defaults to DENY.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            if (
                _matches_any_rule(
                    rel_posix,
                    policy.allowed_write_patterns,
                    case_sensitive=policy.allow_case_sensitive,
                    match_anywhere=False,
                )
                is None
            ):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="OUTSIDE_WRITE_SCOPE",
                    reason="Path is outside configured allowed_write_patterns for WRITE.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            return FileAccessDecision(
                allowed=True,
                operation=parsed_op.value,
                reason_code="ALLOWED_WRITE",
                reason="Path is within authorized write scope.",
                canonical_root=str(canonical_root),
                resolved_path=str(resolved_target),
                relative_path=rel_posix,
            )

        if parsed_op in {FileOperation.SEARCH, FileOperation.LIST}:
            if matched_artifact is not None:
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="EXCLUDED_ARTIFACT",
                    reason=(
                        f"Path matches excluded artifact pattern '{matched_artifact}' "
                        f"for {parsed_op.value}."
                    ),
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            if policy.allowed_read_patterns is not None:
                if (
                    _matches_any_rule(
                        rel_posix,
                        policy.allowed_read_patterns,
                        case_sensitive=policy.allow_case_sensitive,
                        match_anywhere=False,
                    )
                    is None
                ):
                    return FileAccessDecision(
                        allowed=False,
                        operation=parsed_op.value,
                        reason_code="OUTSIDE_READ_SCOPE",
                        reason=(
                            f"Path is outside configured allowed_read_patterns "
                            f"for {parsed_op.value}."
                        ),
                        canonical_root=str(canonical_root),
                        resolved_path=str(resolved_target),
                        relative_path=rel_posix,
                    )
            return FileAccessDecision(
                allowed=True,
                operation=parsed_op.value,
                reason_code=f"ALLOWED_{parsed_op.value}",
                reason=f"Path is permitted for {parsed_op.value}.",
                canonical_root=str(canonical_root),
                resolved_path=str(resolved_target),
                relative_path=rel_posix,
            )

        # FileOperation.READ
        if policy.allowed_read_patterns is not None:
            if (
                _matches_any_rule(
                    rel_posix,
                    policy.allowed_read_patterns,
                    case_sensitive=policy.allow_case_sensitive,
                    match_anywhere=False,
                )
                is None
            ):
                return FileAccessDecision(
                    allowed=False,
                    operation=parsed_op.value,
                    reason_code="OUTSIDE_READ_SCOPE",
                    reason="Path is outside configured allowed_read_patterns for READ.",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
        return FileAccessDecision(
            allowed=True,
            operation=parsed_op.value,
            reason_code="ALLOWED_READ",
            reason="Path is permitted for READ.",
            canonical_root=str(canonical_root),
            resolved_path=str(resolved_target),
            relative_path=rel_posix,
        )

    def filter_list_entries(
        self,
        project_root: str | Path | None,
        entries: Iterable[str | Path],
        policy: FilePolicyConfig | None = None,
    ) -> list[FileAccessDecision]:
        """Filter enumerated child entries so sensitive & out-of-scope names are never exposed.

        Permits both non-symlink child directories and non-symlink child files
        that pass containment, symlink rejection, sensitive/artifact exclusion,
        and ``allowed_read_patterns``. Never grants ``READ``, ``WRITE``, or
        ``STAGE`` access on returned entries.
        """
        if policy is None or not isinstance(policy, FilePolicyConfig):
            return []
        root_text, root_err = _validate_raw_path(project_root)
        if root_err or root_text is None:
            return []
        try:
            raw_root = Path(root_text).expanduser()
            raw_root_st = os.lstat(raw_root)
            if stat.S_ISLNK(raw_root_st.st_mode):
                return []
            canonical_root = raw_root.resolve(strict=True)
            if not stat.S_ISDIR(os.lstat(canonical_root).st_mode):
                return []
        except OSError:
            return []

        allowed: list[FileAccessDecision] = []
        sensitive_rules = self._sensitive_patterns + policy.extra_sensitive_patterns
        artifact_rules = self._artifact_patterns + policy.extra_artifact_patterns
        for entry in entries:
            entry_text, entry_err = _validate_raw_path(entry)
            if entry_err or entry_text is None:
                continue
            # R13: Skip any entry containing '..' before normalization or resolution.
            if _contains_parent_traversal_component(entry_text):
                continue
            raw_target = Path(entry_text)
            walk_status, _ = _has_symlink_component_from_root(
                canonical_root, raw_root, raw_target
            )
            if walk_status != _PathWalkStatus.CLEAR:
                continue
            joined = raw_target if raw_target.is_absolute() else (canonical_root / raw_target)
            lexical_path = Path(os.path.normpath(str(joined)))
            escaped, _ = _has_symlink_escape(lexical_path, canonical_root)
            if escaped:
                continue
            try:
                resolved_target = joined.resolve(strict=False)
            except (OSError, RuntimeError):
                continue
            if not _is_within(resolved_target, canonical_root):
                continue
            rel_posix = resolved_target.relative_to(canonical_root).as_posix()
            if rel_posix == ".":
                continue
            if (
                _matches_any_rule(
                    rel_posix,
                    sensitive_rules,
                    case_sensitive=policy.sensitive_case_sensitive,
                    match_anywhere=True,
                )
                is not None
            ):
                continue
            if (
                _matches_any_rule(
                    rel_posix,
                    artifact_rules,
                    case_sensitive=policy.sensitive_case_sensitive,
                    match_anywhere=True,
                )
                is not None
            ):
                continue
            if (
                policy.allowed_read_patterns is not None
                and _matches_any_rule(
                    rel_posix,
                    policy.allowed_read_patterns,
                    case_sensitive=policy.allow_case_sensitive,
                    match_anywhere=False,
                )
                is None
            ):
                continue
            allowed.append(
                FileAccessDecision(
                    allowed=True,
                    operation=FileOperation.LIST.value,
                    reason_code="ALLOWED_LIST",
                    reason="Child entry is visible for directory listing (does not grant READ).",
                    canonical_root=str(canonical_root),
                    resolved_path=str(resolved_target),
                    relative_path=rel_posix,
                )
            )
        return allowed


# Files that an agent takes as its own instructions, or that run when tests or tools start. A free
# model may not write them. A senior can, and the person sees them in the change.
_STEERS = re.compile(
    r"(?:agents|claude|gemini|copilot-instructions)(?:\.[\w-]+)?\.mdc?|\.?(?:cursor|windsurf)rules|"
    r"conftest\.py|pytest\.ini|tox\.ini|setup\.(?:cfg|py)|noxfile\.py|"
    r"node_modules|\.?venv|"
    r"makefile|gnumakefile|justfile|cmakelists\.txt|requirements[\w.-]*\.txt|package\.json|(?:site|user)customize\.py|.*\.pth|"
    r"\.(?:github|gitlab-ci\.yml|gitattributes|gitignore|gitmodules|mcp\.json|vscode|idea|cursor|claude|"
    r"gemini|copilot|codex|agents?|agentos(?:\.json)?|pre-commit-config\.yaml|husky|envrc)",
)


def steers(path: str) -> bool:
    """Compared as macOS compares names: capitals and joined letters make no difference."""
    parts = (unicodedata.normalize("NFKC", part).casefold() for part in Path(path).parts)
    return any(_STEERS.fullmatch(part) for part in parts)

"""Permission modes (READ_ONLY, PLAN, ASK, AUTO_EDIT) preserving immutable M5 guards.

Stage 0R2 hardening:
- F1: Fail-closed ACP ownership evaluation with stable reason codes
  (``INVALID_WRITE_ROOT``, ``MISSING_WRITE_SCOPE``, ``MISSING_TARGET_PATH``,
  ``OUTSIDE_OWNED_SCOPE``). No implicit ``("**",)`` fallback or implicit ``cwd``.
- F7: Permission-mode mutation requires an internal non-serializable control-plane
  capability (``PermissionModeCapability``) issued only by trusted CLI/TUI human
  interaction paths. ``actor`` strings are audit labels ONLY, never authorization.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ConfigDict


class PermissionMode(StrEnum):
    READ_ONLY = "READ_ONLY"
    PLAN = "PLAN"
    ASK = "ASK"
    AUTO_EDIT = "AUTO_EDIT"


class PermissionCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed: bool
    requires_confirmation: bool = False
    reason: str
    reason_code: str | None = None
    immutable_guard: str | None = None


_ALWAYS_APPROVAL_ACTIONS = frozenset(
    {
        "protected_branch_merge",
        "integration_apply",
        "file_move",
        "show_photo",  # Something of the person itself, not only what a task has made.
        "credential_ops",
        "secret_access",
        "paid_api_call",
    }
)

# Tool kinds defined by the Agent Client Protocol.
_READ_KINDS = frozenset({"read", "search"})
_WRITE_KINDS = frozenset({"edit", "delete", "move"})
# Editor tools use a "command" field for these verbs; any other command is a shell command.
_WRITING_VERBS = frozenset({"create", "delete", "edit", "insert", "rename", "str_replace", "write"})
_EDITOR_VERBS = frozenset(
    {"create", "delete", "edit", "insert", "rename", "str_replace", "view", "write"}
)
_WRITE_TITLE_RE = re.compile(r"\b(write|edit|create|delete|rename|modify|patch|update)\b")
_SHELL_TITLE_RE = re.compile(r"(shell|command|exec|bash|terminal|run_)")
_PATH_KEYS = frozenset(
    {
        "abspath",
        "absolutepath",
        "dest",
        "destination",
        "directorypath",
        "searchdirectory",
        "searchpath",
        "destinationpath",
        "dst",
        "directory",
        "file",
        "filename",
        "filepath",
        "from",
        "newfilepath",
        "newname",
        "newpath",
        "notebookpath",
        "oldfilepath",
        "oldpath",
        "path",
        "output",
        "outputfile",
        "outputpath",
        "relativepath",
        "source",
        "sourcepath",
        "src",
        "target",
        "targetfile",
        "targetdirectory",
        "targetpath",
        "to",
        "uri",
    }
)
# Fields with a known, harmless meaning. A request with any other field is not understood, and
# what is not understood is never allowed without asking.
_NEUTRAL_KEYS = frozenset(
    {
        "casesensitive",
        "content",
        "description",
        "encoding",
        "endline",
        "exclude",
        "explanation",
        "glob",
        "include",
        "insertline",
        "instruction",
        "kind",
        "limit",
        "line",
        "linecount",
        "locations",
        "maxresults",
        "name",
        "offset",
        "pattern",
        "query",
        "rawinput",
        "rawoutput",
        "recursive",
        "regex",
        # Search and view options of the coding agents.
        "a",
        "b",
        "c",
        "i",
        "n",
        "caseinsensitive",
        "contextlines",
        "excludes",
        "extensions",
        "fullpath",
        "headlimit",
        "includes",
        "isregex",
        "isskillfile",
        "matchperline",
        "maxdepth",
        "multiline",
        "outputmode",
        "toolaction",
        "toolsummary",
        "sessionid",
        "startline",
        "status",
        "text",
        "title",
        "tool",
        "toolcallid",
        "type",
        "viewrange",
        "meta",
    }
)
_EDIT_KEYS = frozenset(
    {
        "allowmultiple",
        "artifactmetadata",
        "changes",
        "codecontent",
        "codemarkdownlanguage",
        "emptyfile",
        "isartifact",
        "replacementchunks",
        "replacementcontent",
        "targetcontent",
        "targetlinterrorids",
        "contents",
        "createparents",
        "diff",
        "edits",
        "expectedreplacements",
        "filetext",
        "inserttext",
        "newstr",
        "newstring",
        "newtext",
        "oldstr",
        "oldstring",
        "oldtext",
        "overwrite",
        "patch",
        "replaceall",
    }
)
# The text of a file itself. It may well contain a diff or lines such as "--- Returns".
_FILE_TEXT_KEYS = frozenset(
    {
        "codecontent",
        "content",
        "contents",
        "filetext",
        "inserttext",
        "newstr",
        "newstring",
        "newtext",
        "oldstr",
        "oldstring",
        "oldtext",
        "replacementcontent",
        "targetcontent",
    }
)
# Harmless in a search, but in a change these could name another target.
_UNCLEAR_IN_CHANGES = frozenset({"exclude", "excludes", "glob", "include", "includes", "name"})
# Switches and counts of a search. Text in one of them has no known meaning.
_SWITCH_KEYS = frozenset(
    {
        "a", "b", "c", "i", "n", "caseinsensitive", "casesensitive", "contextlines", "endline",
        "fullpath", "headlimit", "insertline", "isregex", "isskillfile", "limit", "line",
        "linecount", "matchperline", "maxdepth", "maxresults", "multiline", "offset", "recursive",
        "startline",
    }
)  # fmt: skip
_FILE_PATTERN_KEYS = frozenset({"exclude", "excludes", "glob", "include", "includes"})
# Moving or deleting needs a path and nothing else that could be one.
_RELOCATE_KEYS = frozenset(
    {"command", "createparents", "description", "explanation", "kind", "overwrite", "recursive"}
)
_THOUGHT_KEYS = frozenset(
    {"content", "description", "explanation", "kind", "plan", "status", "text", "thought", "title"}
)
_PATH_LIST_KEYS = frozenset({"files", "filepaths", "paths", "targets"})
_PATCH_PATH_RE = re.compile(
    r"^(?:\*\*\* (?:Add|Update|Delete) File: |\*\*\* Move to: |rename (?:from|to) |"
    r"(?:\+\+\+|---) (?:[ab]/)?)(?P<path>[^\t\r\n]+)",
    re.M,
)
# These lines have no other meaning, so they count even inside the text of a file.
_PATCH_COMMAND_RE = re.compile(
    r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (?P<path>[^\t\r\n]+)", re.M
)


def is_file_text(key: object) -> bool:
    """Whether a field holds the text of a file rather than an instruction about it."""
    return _plain_key(key) in _FILE_TEXT_KEYS


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _plain_key(key: object) -> str:
    return re.sub(r"[_\-\s]", "", str(key)).lower()


def _looks_like_path(key: object) -> bool:
    text = str(key)
    return "/" in text or bool(re.search(r"\w\.\w{1,8}$", text))


def _stays_inside(pattern: object) -> bool:
    if isinstance(pattern, list):
        return all(_stays_inside(item) for item in pattern)
    leaves = r"(^|[{,/!])(\.\.(/|$)|~)|(^|[{,!])/"
    return isinstance(pattern, str) and not re.search(leaves, pattern)


def _nested_fields(node: object, depth: int = 0) -> Iterator[dict[str, Any]]:
    """Every group of fields, also inside lists such as ``edits``."""
    if depth > 8:
        return
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    for item in node if isinstance(node, list) else []:
        yield from _nested_fields(item, depth + 1)


def _plain_values(raw_input: dict[str, Any]) -> bool:
    """Whether every field holds what its name promises."""
    return all(_plain_fields(part) for part in _nested_fields(raw_input))


def _plain_fields(fields: dict[str, Any]) -> bool:
    for key, value in fields.items():
        name = _plain_key(key)
        if value is None:
            continue
        if name in _SWITCH_KEYS and not isinstance(value, bool | int | float):
            if not (isinstance(value, str) and value.strip().isdigit()):
                return False
        if name in _FILE_PATTERN_KEYS and not _stays_inside(value):
            return False
        if name == "pattern" and isinstance(value, str) and re.search(r"(^|/)\.\./", value):
            return False
    return True


def _names_files_by_key(node: object, depth: int = 0) -> bool:
    if isinstance(node, list):
        return depth < 8 and any(_names_files_by_key(item, depth + 1) for item in node)
    if not isinstance(node, dict):
        return False
    return any(
        _looks_like_path(key) or (depth < 8 and _names_files_by_key(value, depth + 1))
        for key, value in node.items()
    )


def _field_names(params: dict[str, Any]) -> set[str]:
    """Return every field name used in the request, however deeply it is nested."""
    names: set[str] = set()

    def walk(node: object, depth: int) -> None:
        if depth > 8:
            names.add("nested too deeply")
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
        elif isinstance(node, dict):
            for key, value in node.items():
                if not _looks_like_path(key):
                    names.add(_plain_key(key))
                walk(value, depth + 1)

    walk({k: v for k, v in params.items() if k not in {"toolCall", "options"}}, 0)
    walk(_as_dict(params.get("toolCall")), 0)
    return names


_MODE_CAPABILITY_MARKER = object()
_MODE_AUTHORITY_MARKER = object()
_ISSUED_MODE_CAPABILITIES: WeakKeyDictionary[PermissionModeCapability, tuple[object, str, bool]] = (
    WeakKeyDictionary()
)


class PermissionModeCapability:
    """Opaque, single-use, guard-bound capability for trusted CLI/TUI mode changes.

    Cannot be forged via actor strings, JSON, environment variables, or reused
    across guards.
    Note: Like ``HumanApprovalConfirmation``, an in-process Python capability
    protects against agent/worker/MCP/provider calls through the public API; it
    is not an OS isolation boundary against arbitrary code running inside the
    same Python interpreter.
    """

    __slots__ = ("_marker", "_guard_token", "_origin", "__weakref__")

    def __init__(self, *, _marker: object, _guard_token: object, origin: str) -> None:
        if _marker is not _MODE_CAPABILITY_MARKER:
            raise PermissionError(
                "PermissionModeCapability cannot be instantiated directly; "
                "use the trusted CLI/TUI control-plane authority."
            )
        self._marker = _marker
        self._guard_token = _guard_token
        self._origin = origin

    @property
    def origin(self) -> str:
        return self._origin

    def __repr__(self) -> str:
        return f"<PermissionModeCapability origin={self._origin!r}>"


class PermissionModeAuthority:
    """Single-binding control-plane authority owned strictly by the CLI/TUI host.

    Each ``PermissionGuard`` permits ``claim_control_plane_authority()`` ONCE.
    No module-level public function can mint capabilities for an already-bound
    guard, so providers, workers, MCP handlers, and agent-controlled code cannot
    obtain a mode-change capability through the public API.
    """

    __slots__ = ("_marker", "_guard", "_guard_token", "_origin")

    def __init__(
        self,
        *,
        _marker: object,
        guard: PermissionGuard,
        guard_token: object,
        origin: str,
    ) -> None:
        if _marker is not _MODE_AUTHORITY_MARKER:
            raise PermissionError(
                "PermissionModeAuthority cannot be instantiated directly; "
                "call PermissionGuard.claim_control_plane_authority() once at startup."
            )
        self._marker = _marker
        self._guard = guard
        self._guard_token = guard_token
        self._origin = origin

    def _issue(self) -> PermissionModeCapability:
        cap = PermissionModeCapability(
            _marker=_MODE_CAPABILITY_MARKER,
            _guard_token=self._guard_token,
            origin=self._origin,
        )
        _ISSUED_MODE_CAPABILITIES[cap] = (self._guard_token, self._origin, False)
        return cap

    def set_mode(self, mode: PermissionMode | str, *, actor: str = "human_tui") -> PermissionMode:
        """Change the bound guard's mode using a freshly minted single-use capability."""
        cap = self._issue()
        return self._guard.set_mode(mode, actor=actor, capability=cap)


def _consume_mode_capability(capability: object, expected_guard_token: object) -> str:
    if not isinstance(capability, PermissionModeCapability):
        raise PermissionError(
            "MODE_CAPABILITY_REQUIRED: changing permission mode requires a trusted "
            "CLI/TUI control-plane capability; actor strings are audit labels only."
        )
    if getattr(capability, "_marker", None) is not _MODE_CAPABILITY_MARKER:
        raise PermissionError("MODE_CAPABILITY_INVALID: forged or invalid capability.")
    entry = _ISSUED_MODE_CAPABILITIES.get(capability)
    if entry is None:
        raise PermissionError("MODE_CAPABILITY_INVALID: capability was not issued here.")
    guard_token, origin, consumed = entry
    if guard_token is not expected_guard_token:
        raise PermissionError(
            "MODE_CAPABILITY_WRONG_GUARD: capability is not bound to this PermissionGuard."
        )
    if consumed:
        raise PermissionError("MODE_CAPABILITY_REUSED: capability has already been consumed.")
    _ISSUED_MODE_CAPABILITIES[capability] = (guard_token, origin, True)
    return origin


def validate_write_root_and_scope(
    allowed_write_root: str | Path | None,
    owned_paths: list[str] | tuple[str, ...] | None,
) -> tuple[str | None, tuple[str, ...], str | None, str | None]:
    """Validate an explicit canonical write root and non-empty task-owned path scope.

    Returns ``(canonical_root, validated_patterns, error_code, error_message)``.
    """
    from app.security.file_policy import InvalidGlobPatternError, validate_glob_pattern

    if allowed_write_root is None:
        return None, (), "INVALID_WRITE_ROOT", "Explicit allowed_write_root is required."
    try:
        raw_root_str = os.fspath(allowed_write_root)
    except TypeError:
        return None, (), "INVALID_WRITE_ROOT", "allowed_write_root must be a valid path."
    if not isinstance(raw_root_str, str) or not raw_root_str.strip() or "\x00" in raw_root_str:
        return None, (), "INVALID_WRITE_ROOT", "allowed_write_root is empty or invalid."
    try:
        raw_root = Path(raw_root_str).expanduser()
        raw_st = os.lstat(raw_root)
        if stat.S_ISLNK(raw_st.st_mode):
            return None, (), "INVALID_WRITE_ROOT", "allowed_write_root must not be a symlink."
        canonical_root = raw_root.resolve(strict=True)
        if not stat.S_ISDIR(os.lstat(canonical_root).st_mode):
            return None, (), "INVALID_WRITE_ROOT", "allowed_write_root must be a real directory."
    except OSError:
        return None, (), "INVALID_WRITE_ROOT", "allowed_write_root does not exist or is invalid."

    if owned_paths is None or isinstance(owned_paths, str | bytes):
        return (
            str(canonical_root),
            (),
            "MISSING_WRITE_SCOPE",
            "Explicit non-empty task-owned write scope is required.",
        )
    try:
        raw_items = list(owned_paths)
    except TypeError:
        return (
            str(canonical_root),
            (),
            "MISSING_WRITE_SCOPE",
            "owned_paths must be a non-empty sequence of relative path patterns.",
        )
    if not raw_items:
        return (
            str(canonical_root),
            (),
            "MISSING_WRITE_SCOPE",
            "Explicit non-empty task-owned write scope is required.",
        )

    validated: list[str] = []
    for item in raw_items:
        try:
            pat = validate_glob_pattern(item)
        except InvalidGlobPatternError as exc:
            return (
                str(canonical_root),
                (),
                "MISSING_WRITE_SCOPE",
                f"Invalid owned write pattern rejected: {exc}",
            )
        # Reject blanket repo-wide '**' or '*' patterns that defeat task-scoped ownership.
        if pat in {"**", "*"}:
            return (
                str(canonical_root),
                (),
                "OUTSIDE_OWNED_SCOPE",
                f"Blanket wildcard pattern '{pat}' is forbidden as a task write scope.",
            )
        validated.append(pat)

    return str(canonical_root), tuple(validated), None, None


class PermissionGuard:
    """Enforces mode rules while guaranteeing no mode bypasses M5/security invariants."""

    def __init__(self, mode: PermissionMode = PermissionMode.ASK) -> None:
        self.mode = mode
        self._guard_token = object()
        self._authority_claimed = False
        self.last_mode_actor: str | None = None
        self.last_mode_origin: str | None = None

    def claim_control_plane_authority(
        self, *, origin: str = "trusted_control_plane"
    ) -> PermissionModeAuthority:
        """Bind and return the single control-plane authority for this guard.

        May be called ONCE per ``PermissionGuard`` instance (at CLI/TUI host
        startup). Any subsequent call raises ``MODE_AUTHORITY_ALREADY_BOUND``.
        """
        if self._authority_claimed:
            raise PermissionError(
                "MODE_AUTHORITY_ALREADY_BOUND: control-plane authority for this "
                "PermissionGuard has already been claimed."
            )
        self._authority_claimed = True
        label = origin.strip() if isinstance(origin, str) and origin.strip() else "trusted_ui"
        return PermissionModeAuthority(
            _marker=_MODE_AUTHORITY_MARKER,
            guard=self,
            guard_token=self._guard_token,
            origin=label,
        )

    def set_mode(
        self,
        mode: PermissionMode | str,
        *,
        actor: str = "user",
        capability: PermissionModeCapability | None = None,
    ) -> PermissionMode:
        """Change permission mode strictly via a valid single-use control-plane capability.

        ``actor`` is preserved for audit logging ONLY and is NEVER trusted for authorization.
        """
        origin = _consume_mode_capability(capability, self._guard_token)
        self.mode = mode if isinstance(mode, PermissionMode) else PermissionMode(str(mode).upper())
        self.last_mode_actor = str(actor)
        self.last_mode_origin = origin
        return self.mode

    @staticmethod
    def _classify_acp_action(params: dict[str, Any]) -> str:
        """Classify by the protocol's tool ``kind``. The title is text the agent wrote.

        A misleading title can only make a request stricter, never turn it into a read.
        """
        tool_call = _as_dict(params.get("toolCall"))
        raw_value = tool_call.get("rawInput")
        raw_input = _as_dict(raw_value)
        if raw_value and not raw_input:
            return "shell_exec"  # Plain text could be a command. It has no known meaning.
        asked = {_plain_key(key) for key in raw_input}
        kind = str(tool_call.get("kind") or params.get("kind") or "").strip().lower()
        command = raw_input.get("command", raw_input.get("cmd"))
        verb = command.strip().lower() if isinstance(command, str) else command
        if verb is not None and (not isinstance(verb, str) or verb not in _EDITOR_VERBS):
            return "shell_exec"
        fields = _field_names(params)
        if kind in _READ_KINDS:
            # A read that carries new text, a patch or a write verb is not a read.
            understood = fields <= _NEUTRAL_KEYS | _PATH_KEYS | _PATH_LIST_KEYS | {"command"}
            understood = understood and "content" not in asked and not _names_files_by_key(params)
            understood = understood and _plain_values(raw_input)
            return "file_read" if understood and verb not in _WRITING_VERBS else "shell_exec"
        if kind in _WRITE_KINDS:
            understood = fields <= (
                _NEUTRAL_KEYS | _EDIT_KEYS | _PATH_KEYS | _PATH_LIST_KEYS | {"command"}
            )
            understood = understood and not any(
                _plain_key(key) in _UNCLEAR_IN_CHANGES
                for part in _nested_fields(raw_input)
                for key in part
            )
            understood = understood and _plain_values(raw_input)
            if kind in {"move", "delete"}:
                understood = understood and asked <= _RELOCATE_KEYS | _PATH_KEYS | _PATH_LIST_KEYS
            return "file_write" if understood else "shell_exec"
        if kind == "think":
            harmless = asked <= _THOUGHT_KEYS and not tool_call.get("locations")
            return "plan" if harmless else "shell_exec"
        if not kind:
            title = str(
                tool_call.get("title")
                or tool_call.get("name")
                or params.get("tool")
                or params.get("name")
                or ""
            ).lower()
            if not _SHELL_TITLE_RE.search(title) and _WRITE_TITLE_RE.search(title):
                return "file_write"
        # execute, fetch, switch_mode, other, and anything unknown.
        return "shell_exec"

    @classmethod
    def is_file_edit(cls, params: dict[str, Any]) -> bool:
        """Whether a request only changes files that it names."""
        return cls._classify_acp_action(params) == "file_write"

    @staticmethod
    def _extract_target_paths(params: dict[str, Any]) -> list[str] | None:
        """Collect every path a request mentions, or ``None`` if any of them is unusable."""
        tool_call = _as_dict(params.get("toolCall"))
        found: list[str] = []
        valid = True

        def add(value: object) -> None:
            nonlocal valid
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                valid = False
                return
            if "://" in value:
                if not value.startswith("file://"):
                    valid = False
                    return
                value = unquote(value.removeprefix("file://"))
            if value not in found:
                found.append(value)

        def scan(text: str, pattern: re.Pattern[str]) -> None:
            for match in pattern.finditer(text):
                path = match.group("path").strip()
                if path != "/dev/null":
                    add(path)

        def walk(node: object, depth: int = 0) -> None:
            nonlocal valid
            if depth > 8:
                valid = False
                return
            if isinstance(node, list):
                for item in node:
                    if isinstance(item, str):
                        scan(item, _PATCH_PATH_RE)
                    walk(item, depth + 1)
                return
            if not isinstance(node, dict):
                return
            names_file = any(_plain_key(key) in _PATH_KEYS for key in node)
            for key, value in node.items():
                normalized = _plain_key(key)
                if value is None:
                    continue
                if _looks_like_path(key):
                    add(key)  # {"changes": {"src/a.py": ...}} names files by key.
                if isinstance(value, str) and normalized not in _PATH_KEYS:
                    # Patch text names files wherever it is put. Only the text of a file that
                    # is named next to it is not a patch.
                    literal = names_file and normalized in _FILE_TEXT_KEYS
                    scan(value, _PATCH_COMMAND_RE if literal else _PATCH_PATH_RE)
                if normalized in _PATH_KEYS:
                    add(value)
                elif normalized in _PATH_LIST_KEYS and isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            walk(item, depth + 1)
                        else:
                            add(item)
                elif isinstance(value, dict | list):
                    walk(value, depth + 1)

        walk({k: v for k, v in params.items() if k not in {"toolCall", "options"}})
        walk(tool_call)
        return found if valid else None

    @staticmethod
    def _searches_workspace(params: dict[str, Any]) -> bool:
        """A search without a folder covers the agent's workspace, unless a pattern leaves it."""
        tool_call = _as_dict(params.get("toolCall"))
        if str(tool_call.get("kind") or "").lower() != "search":
            return False
        raw = _as_dict(tool_call.get("rawInput"))
        names = {_plain_key(key) for key in raw}
        # Only a search in file contents has these. Its pattern is text to find, not a path.
        in_contents = names & {"outputmode", "isregex", "include", "includes", "matchperline"}
        patterns = [
            value
            for key, value in raw.items()
            if _plain_key(key) == "glob" or (_plain_key(key) == "pattern" and not in_contents)
        ]
        if in_contents and "pattern" in names:
            patterns.append("")
        return bool(patterns) and all(
            _stays_inside(value) for value in patterns
        )

    @staticmethod
    def _path_denial(decision: Any) -> PermissionCheckResult:
        escape_codes = {
            "PATH_ESCAPE",
            "PATH_TRAVERSAL_DENIED",
            "SYMLINK_ESCAPE_DENIED",
            "SYMLINK_WRITE_DENIED",
            "OUTSIDE_PROJECT_ROOT",
        }
        code = decision.reason_code or "OUTSIDE_OWNED_SCOPE"
        return PermissionCheckResult(
            allowed=False,
            reason=decision.reason,
            reason_code="OUTSIDE_OWNED_SCOPE" if code == "OUTSIDE_WRITE_SCOPE" else code,
            immutable_guard="project_boundary" if code in escape_codes else "file_ownership",
        )

    def evaluate_acp_permission(
        self,
        params: dict[str, Any],
        *,
        allowed_write_root: str | Path | None = None,
        owned_paths: list[str] | tuple[str, ...] | None = None,
        read_root: str | Path | None = None,
    ) -> PermissionCheckResult:
        """Fail-closed evaluation of an ACP permission request against mode and task scope."""
        from app.security.file_policy import FileOperation, FilePolicyConfig, SafeFilePolicy

        params = _as_dict(params)
        action = self._classify_acp_action(params)
        missing_path = PermissionCheckResult(
            allowed=False,
            reason="The request does not name a valid file path.",
            reason_code="MISSING_TARGET_PATH",
            immutable_guard="file_ownership",
        )
        if action == "file_read":
            root = read_root or allowed_write_root
            paths = self._extract_target_paths(params)
            if root and paths == [] and self._searches_workspace(params):
                paths = [str(root)]
            if not root or not paths:
                return missing_path
            for path in paths:
                if Path(path).expanduser().resolve() == Path(root).resolve():
                    # Listing the workspace itself; its files are still checked one by one.
                    continue
                decision = SafeFilePolicy().evaluate(
                    root, path, FileOperation.READ, FilePolicyConfig()
                )
                if not decision.allowed:
                    return self._path_denial(decision)
        if action in {"file_write", "patch_apply"}:
            canonical_root, validated_patterns, err_code, err_msg = validate_write_root_and_scope(
                allowed_write_root, owned_paths
            )
            if err_code is not None or canonical_root is None:
                guard_name = (
                    "project_boundary" if err_code == "INVALID_WRITE_ROOT" else "file_ownership"
                )
                return PermissionCheckResult(
                    allowed=False,
                    reason=err_msg or "Write scope validation failed.",
                    reason_code=err_code,
                    immutable_guard=guard_name,
                )
            paths = self._extract_target_paths(params)
            if not paths:
                return missing_path
            for path in paths:
                decision = SafeFilePolicy().evaluate(
                    canonical_root,
                    path,
                    FileOperation.WRITE,
                    FilePolicyConfig(allowed_write_patterns=validated_patterns),
                )
                if not decision.allowed:
                    return self._path_denial(decision)

        return self.check(
            action,
            actor_kind="senior_agent",
            within_owned_paths=True,
            within_project_root=True,
            explicit_approval=False,
        )

    @staticmethod
    def check_self_grant_forbidden(actor_kind: str, target_action: str) -> PermissionCheckResult:
        if actor_kind in {"worker", "inference_worker", "coding_agent"}:
            return PermissionCheckResult(
                allowed=False,
                reason=f"Worker cannot self-grant permission for '{target_action}'.",
                reason_code="SELF_GRANT_FORBIDDEN",
                immutable_guard="no_self_grant",
            )
        return PermissionCheckResult(allowed=True, reason="Non-worker actor.")

    def check(
        self,
        action: str,
        *,
        actor_kind: str = "senior_agent",
        within_owned_paths: bool = False,
        within_project_root: bool = True,
        explicit_approval: bool = False,
    ) -> PermissionCheckResult:
        # Immutable security invariants — NO permission mode may bypass these.
        if not within_project_root:
            return PermissionCheckResult(
                allowed=False,
                reason="Action escapes authorized project root boundary.",
                reason_code="OUTSIDE_PROJECT_ROOT",
                immutable_guard="project_boundary",
            )
        if action in {"secret_access", "credential_ops"} and actor_kind not in {
            "user",
            "orchestrator",
            "cli",
        }:
            return PermissionCheckResult(
                allowed=False,
                reason=f"Actor '{actor_kind}' is denied '{action}' under credential isolation.",
                reason_code="CREDENTIAL_ISOLATION",
                immutable_guard="credential_isolation",
            )
        if action == "shell_exec" and actor_kind == "inference_worker":
            return PermissionCheckResult(
                allowed=False,
                reason="Inference-only workers cannot execute shell commands.",
                reason_code="INFERENCE_SHELL_BAN",
                immutable_guard="inference_worker_shell_ban",
            )
        if action in {"file_write", "patch_apply"} and not within_owned_paths:
            return PermissionCheckResult(
                allowed=False,
                reason="Write path is outside task FileOwnership scope.",
                reason_code="OUTSIDE_OWNED_SCOPE",
                immutable_guard="file_ownership",
            )
        if action in _ALWAYS_APPROVAL_ACTIONS and not explicit_approval:
            return PermissionCheckResult(
                allowed=False,
                requires_confirmation=True,
                reason=f"'{action}' always requires explicit approval regardless of mode.",
                reason_code="EXPLICIT_APPROVAL_REQUIRED",
                immutable_guard="explicit_approval_gate",
            )

        # Read and planning actions are allowed in every mode.
        if action in {"file_read", "plan", "search", "graph_query", "inspect_diff"}:
            return PermissionCheckResult(allowed=True, reason=f"Allowed in {self.mode.value} mode.")

        # Mode-specific rules for mutating / execution actions.
        if self.mode == PermissionMode.READ_ONLY:
            return PermissionCheckResult(
                allowed=False,
                reason=f"Action '{action}' denied in READ_ONLY mode.",
                reason_code="DENIED_READ_ONLY",
            )
        if self.mode == PermissionMode.PLAN:
            return PermissionCheckResult(
                allowed=False,
                reason=f"Action '{action}' denied in PLAN mode (planning only).",
                reason_code="DENIED_PLAN_MODE",
            )
        if self.mode == PermissionMode.ASK:
            if explicit_approval:
                return PermissionCheckResult(
                    allowed=True, reason="Explicitly approved in ASK mode."
                )
            return PermissionCheckResult(
                allowed=False,
                requires_confirmation=True,
                reason=f"Action '{action}' requires user confirmation in ASK mode.",
                reason_code="CONFIRMATION_REQUIRED",
            )
        # AUTO_EDIT: allow scoped workspace edits within owned paths; still confirm shell_exec.
        if action == "show_picture":
            return PermissionCheckResult(
                allowed=True, reason="Only what AgentOS made in this task, to an allowed model."
            )
        if action in {"file_write", "patch_apply"} and actor_kind != "inference_worker":
            return PermissionCheckResult(
                allowed=True,
                reason="Scoped owned-path edit permitted in AUTO_EDIT mode.",
            )
        if explicit_approval:
            return PermissionCheckResult(allowed=True, reason="Explicitly approved.")
        return PermissionCheckResult(
            allowed=False,
            requires_confirmation=True,
            reason=f"Action '{action}' requires confirmation in AUTO_EDIT mode.",
            reason_code="CONFIRMATION_REQUIRED",
        )

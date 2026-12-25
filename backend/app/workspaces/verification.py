"""Fail-closed, explicitly approved verification runner (Stage 0.2, B-01 / G1-01).

No verification command can execute unless a dedicated, unexpired, unrevoked
human ``VerificationCommandApproval`` matches the exact canonical repository
root, configuration SHA-256 digest, canonical executable path, ordered argv
list, canonical working directory, and explicit verification scopes immediately
before spawning the process.

Important: approval + sanitized environment is NOT OS-level sandboxing. Native
macOS verification commands execute with the current user's OS privileges.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import os
import shlex
import shutil
import signal
import stat
import tempfile
import time
import tomllib
import uuid
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import IntegrationCheck, IntegrationProposal
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.file_policy import _contains_parent_traversal_component, _PathWalkStatus
from app.security.redaction import SecretRedactor
from app.security.sandbox import sandboxed, with_own_temp
from app.workspaces.verification_approval import (
    REASON_APPROVAL_DENIED,
    REASON_APPROVAL_REQUIRED,
    REASON_APPROVAL_REVOKED,
    REASON_EXECUTABLE_NOT_FOUND,
    REASON_INVALID_COMMAND_CONFIG,
    REASON_OUTPUT_LIMIT_EXCEEDED,
    REASON_REDACTION_FAILED,
    REASON_SHELL_EXECUTION_FORBIDDEN,
    REASON_TIMED_OUT,
    REASON_VERIFICATION_CWD_DENIED,
    REASON_VERIFICATION_SCOPE_DENIED,
    VerificationApprovalService,
    VerificationCommandBinding,
    build_redacted_preview,
    prompt_verification_approval,
)

CheckType = Literal[
    "format",
    "lint",
    "typecheck",
    "unit_tests",
    "integration_tests",
    "build",
    "security",
    "custom",
    # Makes a part of the result. A plan names it, never the configuration of a project.
    "program",
]

VALID_CHECK_TYPES: frozenset[str] = frozenset(
    {
        "format",
        "lint",
        "typecheck",
        "unit_tests",
        "integration_tests",
        "build",
        "security",
        "custom",
    }
)

DEFAULT_TIMEOUT_SECONDS = 60
MAX_TIMEOUT_SECONDS = 120
MAX_PROGRAM_SECONDS = 600  # Cutting a video takes longer than a test.
PROGRAM_SCOPE = "program"
VERSION_SCOPE = "version-"
# The checks of a project on a change that no senior has read: what changed since this commit.
SINCE_SCOPE = "changed-since-"
MAX_COMBINED_OUTPUT_BYTES = 1_048_576  # 1 MiB hard cap across stdout + stderr
_STREAM_CHUNK_BYTES = 4096

# Bounded post-deadline / output-cap cleanup budgets (separate from execution deadline).
# Process creation (create_subprocess_exec) occurs immediately before the deadline starts.
# Worst-case post-trigger cleanup allowance:
#   TERMINATE_GRACE_SECONDS + KILL_WAIT_SECONDS + CLEANUP_DRAIN_SECONDS = 1.5s
#   (+ up to CLEANUP_DRAIN_SECONDS if cancelled reader tasks must be awaited again).
TERMINATE_GRACE_SECONDS = 0.5
KILL_WAIT_SECONDS = 0.5
CLEANUP_DRAIN_SECONDS = 0.5
_GROUP_POLL_INTERVAL_SECONDS = 0.05


class VerificationCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_type: CheckType
    command: str | None = None
    argv: list[str] | None = None
    working_dir: str | None = None
    scopes: list[str] | None = None
    # A clone of the working folder in which a program runs. Only AgentOS sets this.
    # It is no part of what a yes is for, because a new one is made for each run.
    runs_in: str | None = Field(default=None, exclude=True)
    timeout_seconds: int = Field(default=DEFAULT_TIMEOUT_SECONDS, ge=1, le=MAX_PROGRAM_SECONDS)
    shell: bool = False


@dataclass(frozen=True)
class _CommandOutcome:
    """Explicit outcome record for one configured verification command."""

    check: IntegrationCheck
    check_type: str
    command_binding_digest: str | None
    status: str
    executed: bool
    exit_code: int | None
    reason_code: str | None
    approval_id: str | None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _validate_real_directory(path: Path) -> Path | None:
    try:
        raw_st = os.lstat(path)
        if stat.S_ISLNK(raw_st.st_mode):
            return None
        canonical = path.resolve(strict=True)
        canon_st = os.lstat(canonical)
        if not stat.S_ISDIR(canon_st.st_mode):
            return None
        return canonical
    except OSError:
        return None


def _check_subpath_no_symlinks(canonical_root: Path, rel_path: str) -> _PathWalkStatus:
    current = canonical_root
    for part in Path(rel_path).parts:
        if part in ("", "."):
            continue
        if part == "..":
            return _PathWalkStatus.TRAVERSAL
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return _PathWalkStatus.CLEAR
        except OSError:
            return _PathWalkStatus.UNINSPECTABLE
        if stat.S_ISLNK(st.st_mode):
            return _PathWalkStatus.SYMLINK
    return _PathWalkStatus.CLEAR


def _resolve_working_dir(
    canonical_root: Path,
    requested_cwd: str | Path | None,
) -> tuple[Path | None, str | None]:
    """Ensure working_dir is a real, non-symlink directory contained inside repo root."""
    if requested_cwd is None:
        return canonical_root, None
    raw_text = str(requested_cwd)
    if not raw_text or "\x00" in raw_text or raw_text.strip() == "":
        return None, REASON_VERIFICATION_CWD_DENIED
    if _contains_parent_traversal_component(raw_text):
        return None, REASON_VERIFICATION_CWD_DENIED

    req_path = Path(raw_text)
    if req_path.is_absolute():
        try:
            rel_str = req_path.relative_to(canonical_root).as_posix()
        except ValueError:
            return None, REASON_VERIFICATION_CWD_DENIED
    else:
        rel_str = req_path.as_posix()

    if rel_str in ("", "."):
        return canonical_root, None

    if _check_subpath_no_symlinks(canonical_root, rel_str) != _PathWalkStatus.CLEAR:
        return None, REASON_VERIFICATION_CWD_DENIED

    candidate = canonical_root / rel_str
    real_dir = _validate_real_directory(candidate)
    if real_dir is None or not _is_within(real_dir, canonical_root):
        return None, REASON_VERIFICATION_CWD_DENIED
    return real_dir, None


def _parse_argv(spec: VerificationCommand) -> tuple[list[str] | None, str | None]:
    """Normalize a command specification into a strict argv list (never shell)."""
    if spec.shell:
        return None, REASON_SHELL_EXECUTION_FORBIDDEN

    if spec.argv is not None:
        if spec.command is not None:
            return None, REASON_INVALID_COMMAND_CONFIG
        if not spec.argv or any(
            not isinstance(item, str) or "\x00" in item for item in spec.argv
        ):
            return None, REASON_INVALID_COMMAND_CONFIG
        if not spec.argv[0].strip():
            return None, REASON_INVALID_COMMAND_CONFIG
        return list(spec.argv), None

    if spec.command is None or not isinstance(spec.command, str) or "\x00" in spec.command:
        return None, REASON_INVALID_COMMAND_CONFIG
    if not spec.command.strip():
        return None, REASON_INVALID_COMMAND_CONFIG

    try:
        tokens = shlex.split(spec.command, posix=True)
    except ValueError:
        return None, REASON_INVALID_COMMAND_CONFIG
    if not tokens or not tokens[0].strip():
        return None, REASON_INVALID_COMMAND_CONFIG
    return tokens, None


def _resolve_executable(executable_token: str, trusted_path: str) -> tuple[str | None, str | None]:
    """Resolve executable token strictly against the sanitized PATH to a canonical file."""
    if not executable_token or "\x00" in executable_token:
        return None, REASON_INVALID_COMMAND_CONFIG

    has_sep = "/" in executable_token or os.sep in executable_token
    if has_sep:
        located = executable_token
    else:
        found = shutil.which(executable_token, path=trusted_path)
        if found is None:
            return None, REASON_EXECUTABLE_NOT_FOUND
        located = found

    try:
        resolved = Path(located).resolve(strict=True)
        st = os.lstat(resolved)
    except FileNotFoundError:
        return None, REASON_EXECUTABLE_NOT_FOUND
    except OSError:
        return None, REASON_INVALID_COMMAND_CONFIG

    if not stat.S_ISREG(st.st_mode) or not os.access(resolved, os.X_OK):
        return None, REASON_INVALID_COMMAND_CONFIG
    return str(resolved), None


def _as_named(token: str, executable_path: str) -> str:
    """How to start a program that was approved as ``executable_path``.

    The Python of a virtual environment is a link. Started as the file behind it, it would not
    know its own packages. So it is started by its name, if that still leads to the same file.
    """
    named = Path(os.path.abspath(token)) if "/" in token else None
    if named is None or not (named.parent.parent / "pyvenv.cfg").is_file():
        return executable_path
    try:
        return str(named) if str(named.resolve(strict=True)) == executable_path else executable_path
    except OSError:
        return executable_path


def _safe_redact(redactor: SecretRedactor, text: str) -> tuple[str | None, bool]:
    try:
        return redactor.redact_text(text), True
    except Exception:
        return None, False


def _compute_config_digest(sources: list[tuple[str, bytes]]) -> str:
    hasher = hashlib.sha256()
    for label, payload in sorted(sources, key=lambda pair: pair[0]):
        hasher.update(label.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(str(len(payload)).encode("ascii"))
        hasher.update(b"\x00")
        hasher.update(payload)
        hasher.update(b"\x00")
    return hasher.hexdigest()


def _parse_config_entry(
    key: str,
    raw_val: object,
    default_timeout: int,
) -> tuple[VerificationCommand | None, str | None]:
    key = {"tests": "unit_tests", "test": "unit_tests"}.get(key, key)
    if key not in VALID_CHECK_TYPES:
        return None, REASON_INVALID_COMMAND_CONFIG
    capped_default = max(1, min(default_timeout, MAX_TIMEOUT_SECONDS))

    if isinstance(raw_val, str):
        return (
            VerificationCommand(
                check_type=key,  # type: ignore[arg-type]
                command=raw_val,
                timeout_seconds=capped_default,
            ),
            None,
        )
    if isinstance(raw_val, list) and all(isinstance(item, str) for item in raw_val):
        return (
            VerificationCommand(
                check_type=key,  # type: ignore[arg-type]
                argv=list(raw_val),
                timeout_seconds=capped_default,
            ),
            None,
        )
    if isinstance(raw_val, dict):
        if raw_val.get("shell") is True:
            return None, REASON_SHELL_EXECUTION_FORBIDDEN
        # These say that AgentOS runs a program in the sandbox. A project cannot claim that.
        scopes = raw_val.get("scopes")
        if isinstance(scopes, list) and any(
            str(item) == PROGRAM_SCOPE or str(item).startswith((VERSION_SCOPE, SINCE_SCOPE))
            for item in scopes
        ):
            return None, REASON_INVALID_COMMAND_CONFIG
        # Reject untrusted env overrides in repository config.
        if "env" in raw_val:
            return None, REASON_INVALID_COMMAND_CONFIG
        raw_timeout = raw_val.get("timeout_seconds", capped_default)
        if not isinstance(raw_timeout, int) or isinstance(raw_timeout, bool) or raw_timeout < 1:
            return None, REASON_INVALID_COMMAND_CONFIG
        # Untrusted config cannot raise hard timeout maximum.
        clamped_timeout = min(raw_timeout, MAX_TIMEOUT_SECONDS)
        try:
            cmd = VerificationCommand(
                check_type=key,  # type: ignore[arg-type]
                command=raw_val.get("command"),
                argv=raw_val.get("argv"),
                working_dir=raw_val.get("working_dir"),
                scopes=raw_val.get("scopes"),
                timeout_seconds=clamped_timeout,
                shell=False,
            )
            return cmd, None
        except Exception:
            return None, REASON_INVALID_COMMAND_CONFIG
    return None, REASON_INVALID_COMMAND_CONFIG


class _OutputLimitExceeded(Exception):
    """Raised synchronously when combined stdout + stderr output exceeds the byte cap."""


class _BoundedOutputCollector:
    """Shared byte-budgeted collector for concurrent stdout and stderr readers."""

    def __init__(self, max_output_bytes: int) -> None:
        self.max_output_bytes = max_output_bytes
        self.stdout_chunks: list[bytes] = []
        self.stderr_chunks: list[bytes] = []
        self.total_bytes = 0
        self.exceeded = False

    def append(self, stream_name: Literal["stdout", "stderr"], chunk: bytes) -> None:
        """Account for chunk synchronously between awaits; raise immediately on overflow."""
        remaining = self.max_output_bytes - self.total_bytes
        bucket = self.stdout_chunks if stream_name == "stdout" else self.stderr_chunks
        if len(chunk) > remaining:
            if remaining > 0:
                bucket.append(chunk[:remaining])
                self.total_bytes += remaining
            self.exceeded = True
            raise _OutputLimitExceeded()
        bucket.append(chunk)
        self.total_bytes += len(chunk)

    def stdout_text(self) -> str:
        return b"".join(self.stdout_chunks).decode("utf-8", "replace")

    def stderr_text(self) -> str:
        return b"".join(self.stderr_chunks).decode("utf-8", "replace")


def _group_alive(target_pgid: int) -> bool:
    """Return True if any process in the target process group appears alive."""
    try:
        os.killpg(target_pgid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, OSError):
        return False


def _consume_task_exceptions(tasks: set[asyncio.Task[Any]]) -> None:
    """Retrieve exceptions from completed tasks to prevent unretrieved-exception warnings."""
    for task in tasks:
        if task.done() and not task.cancelled():
            try:
                task.exception()
            except Exception:
                pass


async def _terminate_process_group(
    proc: asyncio.subprocess.Process,
    *,
    pgid: int | None = None,
) -> None:
    """Best-effort bounded termination of the entire process group (including descendants).

    Does NOT return early when ``proc.returncode is not None``, because descendants in
    the same process group may still be alive and holding inherited stdout/stderr pipes.
    """
    if pgid is not None:
        target_pgid = pgid
    else:
        try:
            target_pgid = os.getpgid(proc.pid)
        except (ProcessLookupError, PermissionError, OSError):
            target_pgid = proc.pid

    loop = asyncio.get_running_loop()

    try:
        os.killpg(target_pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass

    grace_end = loop.time() + TERMINATE_GRACE_SECONDS
    if proc.returncode is None:
        remaining = max(0.0, grace_end - loop.time())
        try:
            await asyncio.wait_for(proc.wait(), timeout=remaining)
        except TimeoutError:
            pass
    while _group_alive(target_pgid) and loop.time() < grace_end:
        remaining = max(0.0, grace_end - loop.time())
        await asyncio.sleep(min(_GROUP_POLL_INTERVAL_SECONDS, remaining))

    if proc.returncode is None or _group_alive(target_pgid):
        try:
            os.killpg(target_pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        kill_end = loop.time() + KILL_WAIT_SECONDS
        if proc.returncode is None:
            remaining = max(0.0, kill_end - loop.time())
            try:
                await asyncio.wait_for(proc.wait(), timeout=remaining)
            except TimeoutError:
                pass
        while _group_alive(target_pgid) and loop.time() < kill_end:
            remaining = max(0.0, kill_end - loop.time())
            await asyncio.sleep(min(_GROUP_POLL_INTERVAL_SECONDS, remaining))


async def _execute_bounded_exec(
    executable_path: str,
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    max_output_bytes: int,
) -> tuple[str, int | None, str, str, str | None]:
    """Launch an argv-only child process under one overall monotonic execution deadline.

    Process creation (``create_subprocess_exec``) occurs immediately before the deadline
    starts. Once spawned, ``stdout`` draining, ``stderr`` draining, and ``proc.wait()``
    run concurrently and share a single ``deadline = loop.time() + timeout_seconds``.

    Post-trigger cleanup (process-group termination + bounded reader draining) uses
    separate bounded allowances (``TERMINATE_GRACE_SECONDS``, ``KILL_WAIT_SECONDS``,
    ``CLEANUP_DRAIN_SECONDS``).
    """
    proc = await asyncio.create_subprocess_exec(
        executable_path,
        *args,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        pgid = os.getpgid(proc.pid)
    except (ProcessLookupError, PermissionError, OSError):
        pgid = proc.pid

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    collector = _BoundedOutputCollector(max_output_bytes)

    async def _drain(
        stream: asyncio.StreamReader | None,
        stream_name: Literal["stdout", "stderr"],
    ) -> None:
        if stream is None:
            return
        while True:
            chunk = await stream.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            collector.append(stream_name, chunk)

    stdout_task: asyncio.Task[None] = asyncio.create_task(_drain(proc.stdout, "stdout"))
    stderr_task: asyncio.Task[None] = asyncio.create_task(_drain(proc.stderr, "stderr"))
    wait_task: asyncio.Task[int] = asyncio.create_task(proc.wait())
    all_tasks: set[asyncio.Task[Any]] = {stdout_task, stderr_task, wait_task}

    async def _cleanup_all() -> None:
        await _terminate_process_group(proc, pgid=pgid)
        unfinished = {task for task in all_tasks if not task.done()}
        if unfinished:
            _done, still_pending = await asyncio.wait(
                unfinished, timeout=CLEANUP_DRAIN_SECONDS
            )
            if still_pending:
                for task in still_pending:
                    task.cancel()
                await asyncio.wait(still_pending, timeout=CLEANUP_DRAIN_SECONDS)
        _consume_task_exceptions(all_tasks)

    timed_out = False
    output_exceeded = False
    unexpected_error: BaseException | None = None
    pending: set[asyncio.Task[Any]] = set(all_tasks)

    try:
        while pending:
            remaining = deadline - loop.time()
            if remaining <= 0:
                timed_out = True
                break
            done, pending = await asyncio.wait(
                pending,
                timeout=remaining,
                return_when=asyncio.FIRST_EXCEPTION,
            )
            if not done:
                timed_out = True
                break
            for task in done:
                if task.cancelled():
                    continue
                exc = task.exception()
                if exc is None:
                    continue
                if isinstance(exc, _OutputLimitExceeded):
                    output_exceeded = True
                else:
                    unexpected_error = exc
                break
            if output_exceeded or unexpected_error is not None:
                break
    except asyncio.CancelledError:
        await asyncio.shield(_cleanup_all())
        raise

    if timed_out or output_exceeded or unexpected_error is not None or proc.returncode is None:
        await asyncio.shield(_cleanup_all())
    else:
        _consume_task_exceptions(all_tasks)
        # What it started and left behind must not go on working in the copy.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)

    if output_exceeded or collector.exceeded:
        return (
            "OUTPUT_LIMIT_EXCEEDED",
            None,
            collector.stdout_text(),
            collector.stderr_text(),
            REASON_OUTPUT_LIMIT_EXCEEDED,
        )
    if timed_out:
        return (
            "TIMED_OUT",
            None,
            collector.stdout_text(),
            collector.stderr_text() or f"Timed out after {timeout_seconds}s",
            REASON_TIMED_OUT,
        )
    if unexpected_error is not None:
        return ("BLOCKED", None, "", REASON_INVALID_COMMAND_CONFIG, REASON_INVALID_COMMAND_CONFIG)
    status = "PASSED" if proc.returncode == 0 else "FAILED"
    return (status, proc.returncode, collector.stdout_text(), collector.stderr_text(), None)


def _run_coro_sync(coro: Coroutine[Any, Any, Any]) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    running: list[tuple[asyncio.AbstractEventLoop, asyncio.Task[Any]]] = []

    async def main() -> Any:
        task = asyncio.current_task()
        assert task is not None
        running.append((asyncio.get_running_loop(), task))
        return await coro

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(asyncio.run, main())
        try:
            return future.result()
        except KeyboardInterrupt:
            # End the command now. Leaving the ``with`` waits only until that is done.
            for loop, task in running:
                loop.call_soon_threadsafe(task.cancel)
            raise


def _said(check: IntegrationCheck) -> str:
    return "\n".join(text for text in (check.stdout, check.stderr) if text)


class VerificationRunner:
    """Executes verification commands ONLY after explicit human approval revalidation."""

    def __init__(
        self,
        db: Session,
        *,
        default_timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        max_output_bytes: int = MAX_COMBINED_OUTPUT_BYTES,
        env_sanitizer: SubprocessEnvSanitizer | None = None,
        redactor: SecretRedactor | None = None,
        approval_service: VerificationApprovalService | None = None,
    ) -> None:
        self.db = db
        self.default_timeout_seconds = max(1, min(default_timeout_seconds, MAX_TIMEOUT_SECONDS))
        self.max_output_bytes = max(1, min(max_output_bytes, MAX_COMBINED_OUTPUT_BYTES))
        self.env_sanitizer = env_sanitizer or SubprocessEnvSanitizer()
        self.redactor = redactor or SecretRedactor()
        self.approval_service = approval_service or VerificationApprovalService(
            db, redactor=self.redactor
        )

    def discover_commands_with_digest(
        self,
        project_root: str | Path,
    ) -> tuple[list[VerificationCommand], list[str], str, str | None]:
        """Discover verification commands and SHA-256 digest without executing anything."""
        canonical_root = _validate_real_directory(Path(project_root))
        if canonical_root is None:
            return [], [], "", REASON_VERIFICATION_CWD_DENIED

        sources: list[tuple[str, bytes]] = []
        commands: list[VerificationCommand] = []

        agentos_json = canonical_root / ".agentos.json"
        if agentos_json.is_file() and not agentos_json.is_symlink():
            try:
                raw_bytes = agentos_json.read_bytes()
            except OSError:
                return [], [".agentos.json"], "", REASON_INVALID_COMMAND_CONFIG
            sources.append((".agentos.json", raw_bytes))
            try:
                data = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return (
                    [],
                    [".agentos.json"],
                    _compute_config_digest(sources),
                    REASON_INVALID_COMMAND_CONFIG,
                )
            if not isinstance(data, dict):
                return (
                    [],
                    [".agentos.json"],
                    _compute_config_digest(sources),
                    REASON_INVALID_COMMAND_CONFIG,
                )
            raw_checks = data.get("verification")
            if raw_checks is not None:
                if not isinstance(raw_checks, dict):
                    return (
                        [],
                        [".agentos.json"],
                        _compute_config_digest(sources),
                        REASON_INVALID_COMMAND_CONFIG,
                    )
                for key, val in raw_checks.items():
                    if not val:
                        continue
                    cmd, err = _parse_config_entry(str(key), val, self.default_timeout_seconds)
                    if err or cmd is None:
                        return [], [".agentos.json"], _compute_config_digest(sources), err
                    commands.append(cmd)
                return (
                    commands,
                    [".agentos.json"],
                    _compute_config_digest(sources),
                    None,
                )

        pyproject = canonical_root / "pyproject.toml"
        if pyproject.is_file() and not pyproject.is_symlink():
            try:
                raw_bytes = pyproject.read_bytes()
            except OSError:
                return [], ["pyproject.toml"], "", REASON_INVALID_COMMAND_CONFIG
            sources.append(("pyproject.toml", raw_bytes))
            try:
                data = tomllib.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return (
                    [],
                    ["pyproject.toml"],
                    _compute_config_digest(sources),
                    REASON_INVALID_COMMAND_CONFIG,
                )
            raw_checks = data.get("tool", {}).get("agentos", {}).get("verification")
            if raw_checks is not None:
                if not isinstance(raw_checks, dict):
                    return (
                        [],
                        ["pyproject.toml"],
                        _compute_config_digest(sources),
                        REASON_INVALID_COMMAND_CONFIG,
                    )
                for key, val in raw_checks.items():
                    if not val:
                        continue
                    cmd, err = _parse_config_entry(str(key), val, self.default_timeout_seconds)
                    if err or cmd is None:
                        return [], ["pyproject.toml"], _compute_config_digest(sources), err
                    commands.append(cmd)
                return (
                    commands,
                    ["pyproject.toml"],
                    _compute_config_digest(sources),
                    None,
                )

        digest = _compute_config_digest(sources) if sources else hashlib.sha256(b"").hexdigest()
        return [], [label for label, _ in sources], digest, None

    def discover_commands(self, project_root: str | Path) -> list[VerificationCommand]:
        """Backward-compatible wrapper returning discovered commands (never executes)."""
        cmds, _, _, err = self.discover_commands_with_digest(project_root)
        if err is not None:
            return []
        return cmds

    def _keep_check(self, check: IntegrationCheck) -> None:
        """Save it with its proposal. A first run, before the review, has none yet."""
        if check.proposal_id is None:
            check.id = str(uuid.uuid4())
            return
        self.db.add(check)
        self.db.flush()

    def _record_non_executed(
        self,
        *,
        proposal_id: str | None,
        check_type: str,
        preview: str,
        working_dir: str,
        status: str,
        reason_code: str,
        started: float,
        binding: VerificationCommandBinding | None = None,
        approval_id: str | None = None,
    ) -> tuple[IntegrationCheck, str]:
        safe_preview, ok = _safe_redact(self.redactor, preview)
        if not ok or safe_preview is None:
            safe_preview = "[REDACTED]"
            status = "BLOCKED"
            reason_code = REASON_REDACTION_FAILED
        duration = round(time.monotonic() - started, 4)
        check = IntegrationCheck(
            proposal_id=proposal_id,
            check_type=check_type,
            command=safe_preview,
            working_dir=working_dir,
            exit_code=None,
            status=status,
            duration_seconds=duration,
            stdout="",
            stderr=reason_code,
            executed_at=datetime.now(UTC),
        )
        self._keep_check(check)
        approval_obj = None
        if approval_id is not None:
            from app.database.models import VerificationCommandApproval

            approval_obj = self.db.get(VerificationCommandApproval, approval_id)
        self.approval_service.record_execution_audit(
            approval_obj,
            binding=binding,
            status=status,
            exit_code=None,
            reason_code=reason_code,
            proposal_id=proposal_id,
        )
        return check, reason_code

    def _run_command(
        self,
        proposal_id: str | None,
        spec: VerificationCommand,
        *,
        repo_root: str | Path,
        working_dir: str | Path | None,
        config_sources: tuple[str, ...],
        config_sha256: str,
        approval_id: str | None = None,
        required_scopes: tuple[str, ...] | None = None,
        interactive_tty: bool = False,
        human_actor: str | None = None,
        now: datetime | None = None,
    ) -> _CommandOutcome:
        started = time.monotonic()

        def _non_exec_outcome(
            row: IntegrationCheck,
            code: str,
            *,
            digest: str | None = None,
            aid: str | None = None,
        ) -> _CommandOutcome:
            return _CommandOutcome(
                check=row,
                check_type=row.check_type,
                command_binding_digest=digest,
                status=row.status,
                executed=False,
                exit_code=None,
                reason_code=code,
                approval_id=aid,
            )

        # Step 1: Resolve and validate canonical repository root & working directory.
        canonical_root = _validate_real_directory(Path(repo_root))
        if canonical_root is None:
            row, code = self._record_non_executed(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                preview="[blocked:invalid-repo-root]",
                working_dir=str(working_dir or repo_root),
                status="BLOCKED",
                reason_code=REASON_VERIFICATION_CWD_DENIED,
                started=started,
            )
            return _non_exec_outcome(row, code)

        effective_cwd_req = spec.working_dir if spec.working_dir is not None else working_dir
        canonical_cwd, cwd_err = _resolve_working_dir(canonical_root, effective_cwd_req)
        if cwd_err or canonical_cwd is None:
            row, code = self._record_non_executed(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                preview="[blocked:invalid-cwd]",
                working_dir=str(effective_cwd_req or canonical_root),
                status="BLOCKED",
                reason_code=REASON_VERIFICATION_CWD_DENIED,
                started=started,
            )
            return _non_exec_outcome(row, code)

        # Step 2: Parse & normalize argv (never shell).
        argv, parse_err = _parse_argv(spec)
        if parse_err or argv is None:
            row, code = self._record_non_executed(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                preview="[blocked:invalid-command]",
                working_dir=str(canonical_cwd),
                status="BLOCKED",
                reason_code=parse_err or REASON_INVALID_COMMAND_CONFIG,
                started=started,
            )
            return _non_exec_outcome(row, code)

        # Build redacted preview safely (fail closed if redaction raises).
        try:
            preview = build_redacted_preview(argv, self.redactor)
        except Exception:
            row, code = self._record_non_executed(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                preview="[REDACTED]",
                working_dir=str(canonical_cwd),
                status="BLOCKED",
                reason_code=REASON_REDACTION_FAILED,
                started=started,
            )
            return _non_exec_outcome(row, code)

        # Step 7 (prepared early for trusted PATH resolution): sanitized child env.
        sanitized_env = self.env_sanitizer.sanitize(EnvProfile.VERIFICATION)
        trusted_path = sanitized_env.get("PATH", "")

        # Step 3: Resolve canonical executable identity strictly via trusted PATH.
        executable_path, exec_err = _resolve_executable(argv[0], trusted_path)
        if exec_err or executable_path is None:
            row, code = self._record_non_executed(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                preview=preview,
                working_dir=str(canonical_cwd),
                status="BLOCKED",
                reason_code=exec_err or REASON_INVALID_COMMAND_CONFIG,
                started=started,
            )
            return _non_exec_outcome(row, code)

        # Step 4: Construct immutable command binding.
        effective_scopes = tuple(sorted(set(spec.scopes or [spec.check_type])))
        if required_scopes is not None and not set(required_scopes).issubset(set(effective_scopes)):
            row, code = self._record_non_executed(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                preview=preview,
                working_dir=str(canonical_cwd),
                status="BLOCKED",
                reason_code=REASON_VERIFICATION_SCOPE_DENIED,
                started=started,
            )
            return _non_exec_outcome(row, code)

        try:
            binding = VerificationCommandBinding.create(
                canonical_repo_root=str(canonical_root),
                config_sources=config_sources,
                config_sha256=config_sha256,
                executable_path=executable_path,
                argv=argv,
                canonical_working_dir=str(canonical_cwd),
                scopes=effective_scopes,
                redactor=self.redactor,
            )
        except Exception:
            row, code = self._record_non_executed(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                preview="[REDACTED]",
                working_dir=str(canonical_cwd),
                status="BLOCKED",
                reason_code=REASON_REDACTION_FAILED,
                started=started,
            )
            return _non_exec_outcome(row, code)

        # Step 5: Authorize immediately before execution (never spawn before valid approval).
        approval, reason_code = self.approval_service.validate_for_execution(
            binding, approval_id=approval_id, now=now
        )
        if approval is None:
            # An expired approval, or one for an older version of the command or its config,
            # needs a new request. A refusal or a revocation by a person stands.
            if approval_id is None and reason_code not in {
                REASON_APPROVAL_DENIED,
                REASON_APPROVAL_REVOKED,
            }:
                pending = self.approval_service.request_approval(
                    binding,
                    proposal_id=proposal_id,
                    requested_by="verification_runner",
                    now=now,
                )
                if interactive_tty and human_actor:
                    confirmation = prompt_verification_approval(pending)
                    if confirmation is not None:
                        approval = self.approval_service.grant_approval(
                            pending.id,
                            approved_by=human_actor,
                            confirmation=confirmation,
                            actor_type="human_cli",
                            now=now,
                        )
                        # Revalidate immediately after grant before spawn.
                        approval, reason_code = self.approval_service.validate_for_execution(
                            binding, approval_id=approval.id, now=now
                        )
                if approval is None:
                    row, code = self._record_non_executed(
                        proposal_id=proposal_id,
                        check_type=spec.check_type,
                        preview=binding.argv_redacted_preview,
                        working_dir=str(canonical_cwd),
                        status="SKIPPED",
                        reason_code=reason_code or REASON_APPROVAL_REQUIRED,
                        started=started,
                        binding=binding,
                        approval_id=pending.id,
                    )
                    return _non_exec_outcome(
                        row,
                        code,
                        digest=binding.command_binding_digest,
                        aid=pending.id,
                    )
            if approval is None:
                row, code = self._record_non_executed(
                    proposal_id=proposal_id,
                    check_type=spec.check_type,
                    preview=binding.argv_redacted_preview,
                    working_dir=str(canonical_cwd),
                    status="SKIPPED",
                    reason_code=reason_code or REASON_APPROVAL_REQUIRED,
                    started=started,
                    binding=binding,
                )
                return _non_exec_outcome(row, code, digest=binding.command_binding_digest)

        # Step 6, 7, 8: Shell-free argv execution with sanitized env & bounded timeout/output.
        longest = MAX_PROGRAM_SECONDS if spec.check_type == "program" else MAX_TIMEOUT_SECONDS
        effective_timeout = max(1, min(spec.timeout_seconds, longest))
        with tempfile.TemporaryDirectory(prefix="agentos-program-") as scratch:
            started_as, env = [_as_named(argv[0], executable_path), *argv[1:]], sanitized_env
            place = canonical_cwd
            if spec.check_type == "program":
                # Agents wrote it, so macOS keeps it in a clone of the copy and off the network.
                place = Path(spec.runs_in) if spec.runs_in else canonical_cwd
                env = with_own_temp(sanitized_env, Path(scratch))
                started_as = sandboxed(started_as, [place, Path(scratch)])
            status, exit_code, raw_stdout, raw_stderr, exec_reason = _run_coro_sync(
                _execute_bounded_exec(
                    started_as[0],
                    started_as[1:],
                    cwd=place,
                    env=env,
                    timeout_seconds=effective_timeout,
                    max_output_bytes=self.max_output_bytes,
                )
            )
        duration = round(time.monotonic() - started, 4)

        # Step 9: Redact stdout/stderr BEFORE persistence (fail closed on redaction error).
        safe_stdout, out_ok = _safe_redact(self.redactor, raw_stdout)
        safe_stderr, err_ok = _safe_redact(self.redactor, raw_stderr)
        if not out_ok or not err_ok or safe_stdout is None or safe_stderr is None:
            safe_stdout = ""
            safe_stderr = REASON_REDACTION_FAILED
            status = "BLOCKED"
            exit_code = None
            exec_reason = REASON_REDACTION_FAILED

        check = IntegrationCheck(
            proposal_id=proposal_id,
            check_type=spec.check_type,
            command=binding.argv_redacted_preview,
            working_dir=str(canonical_cwd),
            exit_code=exit_code,
            status=status,
            duration_seconds=duration,
            stdout=safe_stdout,
            stderr=safe_stderr,
            executed_at=datetime.now(UTC),
        )
        self._keep_check(check)
        self.approval_service.record_execution_audit(
            approval,
            binding=binding,
            status=status,
            exit_code=exit_code,
            reason_code=exec_reason,
            proposal_id=proposal_id,
        )
        return _CommandOutcome(
            check=check,
            check_type=check.check_type,
            command_binding_digest=binding.command_binding_digest,
            status=status,
            executed=True,
            exit_code=exit_code,
            reason_code=exec_reason,
            approval_id=approval.id,
        )

    def run_for_proposal(
        self,
        proposal: IntegrationProposal | None,
        *,
        working_dir: str | Path,
        repo_root: str | Path | None = None,
        commands: list[VerificationCommand] | None = None,
        skip_execution: bool = False,
        approval_id: str | None = None,
        required_scopes: tuple[str, ...] | None = None,
        interactive_tty: bool = False,
        human_actor: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Run explicitly approved verification commands; default-deny and truthful reporting."""
        effective_root = repo_root if repo_root is not None else working_dir
        if skip_execution:
            return {
                "lint": "not_run",
                "typecheck": "not_run",
                "tests": "not_run",
                "security": "not_run",
                "status": "SKIPPED",
                "all_passed": False,
                "failed_checks": [],
                "reason_codes": ["VERIFICATION_SKIPPED"],
                "checks": [],
            }

        if commands is not None:
            specs = list(commands)
            config_sources: tuple[str, ...] = ("explicit",)
            canonical_payload = json.dumps(
                [cmd.model_dump(mode="json") for cmd in specs],
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            config_sha256 = hashlib.sha256(canonical_payload).hexdigest()
            discover_err: str | None = None
        else:
            specs, src_list, config_sha256, discover_err = self.discover_commands_with_digest(
                effective_root
            )
            config_sources = tuple(src_list)

        if discover_err is not None:
            row, code = self._record_non_executed(
                proposal_id=proposal.id if proposal is not None else None,
                check_type="custom",
                preview="[blocked:config]",
                working_dir=str(working_dir),
                status="BLOCKED",
                reason_code=discover_err,
                started=time.monotonic(),
            )
            return {
                "lint": "not_run",
                "typecheck": "not_run",
                "tests": "not_run",
                "security": "not_run",
                "status": "INVALID_CONFIG",
                "all_passed": False,
                "failed_checks": ["custom"],
                "reason_codes": [code],
                "checks": [
                    {
                        "id": row.id,
                        "check_type": row.check_type,
                        "command": row.command,
                        "command_binding_digest": None,
                        "exit_code": row.exit_code,
                        "status": row.status,
                        "executed": False,
                        "reason_code": code,
                        "duration_seconds": row.duration_seconds,
                        "approval_id": None,
                    }
                ],
            }

        configured_commands = list(specs)
        if not configured_commands:
            return {
                "lint": "not_run",
                "typecheck": "not_run",
                "tests": "not_run",
                "security": "not_run",
                "status": "NOT_CONFIGURED",
                "all_passed": False,
                "failed_checks": [],
                "reason_codes": ["VERIFICATION_NOT_CONFIGURED"],
                "checks": [],
            }

        command_outcomes: list[_CommandOutcome] = []
        for spec in configured_commands:
            command_outcomes.append(
                self._run_command(
                    proposal.id if proposal is not None else None,
                    spec,
                    repo_root=effective_root,
                    working_dir=working_dir,
                    config_sources=config_sources,
                    config_sha256=config_sha256,
                    approval_id=approval_id,
                    required_scopes=required_scopes,
                    interactive_tty=interactive_tty,
                    human_actor=human_actor,
                    now=now,
                )
            )

        status_by_type: dict[str, str] = {
            "lint": "not_run",
            "typecheck": "not_run",
            "tests": "not_run",
            "security": "not_run",
        }
        failed_checks: list[str] = []
        reason_codes: list[str] = []
        for outcome in command_outcomes:
            norm_status = outcome.status.lower()
            bucket = (
                "tests"
                if outcome.check_type in ("unit_tests", "integration_tests")
                else outcome.check_type
            )
            prev = status_by_type.get(bucket, "not_run")
            if prev in ("not_run", "passed"):
                status_by_type[bucket] = norm_status
            if not (outcome.status == "PASSED" and outcome.executed and outcome.exit_code == 0):
                failed_checks.append(outcome.check_type)
            if outcome.reason_code:
                reason_codes.append(outcome.reason_code)

        all_passed = (
            bool(configured_commands)
            and len(command_outcomes) == len(configured_commands)
            and all(
                outcome.status == "PASSED"
                and outcome.executed is True
                and outcome.exit_code == 0
                for outcome in command_outcomes
            )
        )
        executed = [outcome.executed for outcome in command_outcomes]
        return {
            **status_by_type,
            "status": "PASSED" if all_passed else "FAILED" if all(executed) else "SKIPPED",
            "all_passed": all_passed,
            "failed_checks": failed_checks,
            "reason_codes": reason_codes,
            "checks": [
                {
                    "id": outcome.check.id,
                    "check_type": outcome.check_type,
                    "command": outcome.check.command,
                    "command_binding_digest": outcome.command_binding_digest,
                    "exit_code": outcome.exit_code,
                    "status": outcome.status,
                    "executed": outcome.executed,
                    "reason_code": outcome.reason_code,
                    # Kept with the proposal otherwise.
                    **({"said": _said(outcome.check)} if proposal is None else {}),
                    "duration_seconds": outcome.check.duration_seconds,
                    "approval_id": outcome.approval_id,
                }
                for outcome in command_outcomes
            ],
        }

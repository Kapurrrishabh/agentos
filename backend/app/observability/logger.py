"""Structured, size-rotated, redacted JSONL logger with restrictive 0600 permissions."""

from __future__ import annotations

import errno
import json
import os
import stat
import threading
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.paths import AppPaths, resolve_app_paths
from app.security.redaction import SecretRedactor

DEFAULT_LOG_FILENAME = "agentos.jsonl"


class LogPathError(RuntimeError):
    """Raised when a log path is unsafe or cannot be made private."""

    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


def _ensure_private_file(path: Path, mode: int = 0o600) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise LogPathError(
            "Cannot inspect log path.", reason_code="LOG_PERMISSION_ENFORCEMENT_FAILED"
        ) from exc
    if stat.S_ISLNK(metadata.st_mode):
        raise LogPathError("Refusing symlink log path.", reason_code="LOG_PATH_UNSAFE")
    try:
        os.chmod(path, mode, follow_symlinks=False)
        actual = path.stat(follow_symlinks=False).st_mode & 0o777
    except OSError as exc:
        raise LogPathError(
            "Cannot enforce private log permissions.",
            reason_code="LOG_PERMISSION_ENFORCEMENT_FAILED",
        ) from exc
    if actual & 0o077:
        raise LogPathError(
            "Log file remains accessible outside the current user.",
            reason_code="LOG_PERMISSION_ENFORCEMENT_FAILED",
        )


class StructuredLogger:
    """Thread-safe rotating JSONL logger writing strictly redacted records at mode ``0600``."""

    def __init__(
        self,
        app_paths: AppPaths | None = None,
        *,
        log_filename: str = DEFAULT_LOG_FILENAME,
        max_bytes: int = 5 * 1024 * 1024,
        backup_count: int = 3,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.paths = app_paths or resolve_app_paths()
        self.paths.ensure_directories()
        self.paths.logs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.paths.logs_dir, 0o700)
        self.log_path = self.paths.logs_dir / log_filename
        self.max_bytes = max(256, max_bytes)
        self.backup_count = max(1, backup_count)
        self.redactor = redactor or SecretRedactor()
        self._lock = threading.Lock()

    def register_secret(self, secret: str) -> None:
        """Register an exact runtime secret value so it is redacted from all log records."""
        if secret:
            self.redactor.register(secret)

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        _ensure_private_file(self.log_path, 0o600)
        if not self.log_path.exists():
            return
        if self.log_path.stat().st_size + incoming_bytes <= self.max_bytes:
            return
        # Remove oldest rotated log if over backup_count.
        for idx in range(self.backup_count, 0, -1):
            src = self.log_path if idx == 1 else self.log_path.with_name(
                f"{self.log_path.name}.{idx - 1}"
            )
            dst = self.log_path.with_name(f"{self.log_path.name}.{idx}")
            if src.exists():
                os.replace(src, dst)
                _ensure_private_file(dst, 0o600)

    def log(
        self,
        event: str,
        *,
        level: str = "INFO",
        component: str = "agentos",
        fields: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        safe_event = self.redactor.redact_text(event)
        safe_component = self.redactor.redact_text(component)
        safe_fields = self.redactor.redact_value(dict(fields or {}))
        record: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": level.upper(),
            "component": safe_component,
            "event": safe_event,
            "fields": safe_fields,
        }
        line = json.dumps(record, sort_keys=True, separators=(",", ":"), default=str) + "\n"
        encoded = line.encode("utf-8")
        with self._lock:
            self.paths.logs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._rotate_if_needed(len(encoded))
            flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                fd = os.open(str(self.log_path), flags, 0o600)
            except OSError as exc:
                if exc.errno == errno.ELOOP or self.log_path.is_symlink():
                    raise LogPathError(
                        "Refusing symlink log path.", reason_code="LOG_PATH_UNSAFE"
                    ) from exc
                raise LogPathError(
                    "Cannot open private log file.",
                    reason_code="LOG_PERMISSION_ENFORCEMENT_FAILED",
                ) from exc
            try:
                os.write(fd, encoded)
            finally:
                os.close(fd)
            _ensure_private_file(self.log_path, 0o600)
        return record


def read_jsonl_logs(log_path: str | Path, *, limit: int = 100) -> list[dict[str, Any]]:
    """Read the last ``limit`` JSONL entries from ``log_path``."""
    path = Path(log_path)
    if not path.is_file():
        return []
    raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if limit > 0:
        raw_lines = raw_lines[-limit:]
    entries: list[dict[str, Any]] = []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            entries.append(obj)
    return entries


def follow_jsonl_logs(
    log_path: str | Path,
    *,
    start_at_end: bool = False,
    poll_interval: float = 0.05,
    max_seconds: float | None = None,
    max_events: int | None = None,
    stop_event: threading.Event | None = None,
) -> Iterator[str]:
    """Yield JSONL lines as they are written; supports bounded exits and rotation."""
    path = Path(log_path)
    deadline = (time.monotonic() + max_seconds) if max_seconds is not None else None
    offset = path.stat().st_size if (start_at_end and path.is_file()) else 0
    emitted = 0

    while True:
        if stop_event is not None and stop_event.is_set():
            return
        if max_events is not None and emitted >= max_events:
            return
        if deadline is not None and time.monotonic() >= deadline:
            return

        if path.is_file():
            try:
                size = path.stat().st_size
                if size < offset:
                    # File was rotated or truncated.
                    offset = 0
                if size > offset:
                    with path.open("r", encoding="utf-8", errors="replace") as stream:
                        stream.seek(offset)
                        while True:
                            line = stream.readline()
                            if not line:
                                break
                            if not line.endswith("\n"):
                                # Incomplete trailing write; retry on next poll.
                                break
                            offset = stream.tell()
                            stripped = line.rstrip("\n")
                            if stripped:
                                emitted += 1
                                yield stripped
                                if max_events is not None and emitted >= max_events:
                                    return
            except OSError:
                pass

        if stop_event is not None:
            if stop_event.wait(poll_interval):
                return
        else:
            time.sleep(poll_interval)


_default_loggers: dict[Path, StructuredLogger] = {}


def log_event(
    event: str,
    *,
    level: str = "INFO",
    component: str = "agentos",
    fields: Mapping[str, Any] | None = None,
) -> None:
    """Write one record to the AgentOS log. A logging problem never breaks the work itself."""
    try:
        paths = resolve_app_paths()
        logger = _default_loggers.get(paths.logs_dir)
        if logger is None:
            logger = _default_loggers.setdefault(paths.logs_dir, StructuredLogger(paths))
        logger.log(event, level=level, component=component, fields=fields)
    except (OSError, LogPathError, ValueError):
        return

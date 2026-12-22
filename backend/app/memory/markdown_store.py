"""Atomic local Markdown memory & native rule-file store with revision hashes and history."""

from __future__ import annotations

import fcntl
import hashlib
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from app.paths import AppPaths, deterministic_project_state_id, resolve_project_state_dir
from app.workspaces.ownership import normalize_project_path

SHARED_MEMORY_DEFAULTS: dict[str, str] = {
    "PROJECT.md": "# Project Memory\n\nDescribe purpose, stack, features, and entry points.\n",
    "ARCHITECTURE.md": "# Architecture\n\nDocument components, API contracts, and data flow.\n",
    "CURRENT_STATE.md": "# Current State\n\nActive objectives, branch, and blockers.\n",
    "DECISIONS.md": "# Decisions Log\n\nAccepted engineering decisions and rationales.\n",
    "CONVENTIONS.md": "# Conventions\n\nNaming, coding standards, tests, and restrictions.\n",
    "TASK_INDEX.md": "# Task Index\n\nParent tasks, subtasks, pending, blocked, and completed.\n",
}

AGENT_MEMORY_DEFAULTS: dict[str, str] = {
    "codex.md": "# Codex Agent Memory\n\nEngineering observations and limitations.\n",
    "antigravity.md": "# Antigravity Agent Memory\n\nWorkspace observations and limitations.\n",
    "copilot.md": "# Copilot Agent Memory\n\nReview findings and execution notes.\n",
    "inference-workers.md": (
        "# Inference Workers Memory\n\nObserved model capabilities and quirks.\n"
    ),
}

RULE_DEFAULTS: dict[str, str] = {
    "common.md": (
        "# Common Rules\n\n"
        "- Never bypass AgentOS task states, approvals, or ownership guards.\n"
        "- Submit shared memory updates via MemoryUpdateProposal.\n"
    ),
    "coding.md": "# Coding Rules\n\n- Keep changes minimal, typed, tested, and lint-clean.\n",
    "security.md": (
        "# Security Rules\n\n"
        "- Never expose API keys or secrets.\n"
        "- Never modify files outside declared task ownership.\n"
        "- Never run destructive Git commands or enable paid APIs automatically.\n"
    ),
    "memory.md": "# Memory Rules\n\n- Read compact context; propose concise durable updates.\n",
}

NATIVE_RULE_TEMPLATES: dict[str, str] = {
    "AGENTS.md": (
        "# AgentOS Shared Engineering Contract\n\n"
        "Before editing, bootstrap context from `.agentos/memory/` "
        "and `.agentos/rules/common.md`.\n"
        "Respect active file ownership and submit memory updates as proposals.\n"
    ),
    "GEMINI.md": (
        "# Antigravity Supplementary Instructions\n\n"
        "Follow `AGENTS.md` and `.agentos/rules/security.md`. Keep changes scoped and verified.\n"
    ),
    ".github/copilot-instructions.md": (
        "# GitHub Copilot Instructions\n\n"
        "Follow `AGENTS.md` and `.agentos/rules/coding.md`. "
        "Run tests before proposing integration.\n"
    ),
}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class MarkdownMemoryStore:
    """Manages external AgentOS memory/rules/context state plus optional repo native rules.

    Stage 2 boundary:
    - All AgentOS-generated state (``memory/``, ``rules/``, ``context/``) lives outside
      the target repository under ``~/Library/Application Support/AgentOS/projects/<id>/``
      (or ``AGENTOS_HOME/projects/<id>/``).
    - User-authored native rule templates (``AGENTS.md``, ``GEMINI.md``,
      ``.github/copilot-instructions.md``) stay under ``project_root`` only when explicitly
      requested via ``write_native_rules=True`` and never overwrite existing files.
    """

    def __init__(
        self,
        project_root: str | Path,
        *,
        project_id: str | None = None,
        state_dir: str | Path | None = None,
        app_paths: AppPaths | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.project_id = project_id or deterministic_project_state_id(self.project_root)
        if state_dir is not None:
            raw_state = Path(state_dir).expanduser()
            if raw_state.is_symlink():
                from app.paths import ProjectStatePathError

                raise ProjectStatePathError(
                    "Project state directory must not be a symlink.",
                    reason_code="PROJECT_STATE_PATH_INVALID",
                )
            self.agentos_dir = raw_state.resolve(strict=False)
        else:
            self.agentos_dir = resolve_project_state_dir(
                self.project_id,
                app_paths=app_paths,
                create=False,
            )
        self.memory_dir = self.agentos_dir / "memory"
        self.rules_dir = self.agentos_dir / "rules"
        self.context_dir = self.agentos_dir / "context"

    def initialize(self, *, write_native_rules: bool = False) -> list[str]:
        """Create external state directories and default files without overwriting existing ones."""
        created: list[str] = []
        for d in (
            self.memory_dir / "tasks",
            self.memory_dir / "agents",
            self.memory_dir / "providers",
            self.memory_dir / "sessions",
            self.memory_dir / "proposals",
            self.memory_dir / "history",
            self.rules_dir / "providers",
            self.context_dir,
        ):
            self._private_folder(d)

        for name, content in SHARED_MEMORY_DEFAULTS.items():
            path = self.memory_dir / name
            if not path.exists():
                self.atomic_write(path, content)
                created.append(f".agentos/memory/{name}")
        for name, content in AGENT_MEMORY_DEFAULTS.items():
            path = self.memory_dir / "agents" / name
            if not path.exists():
                self.atomic_write(path, content)
                created.append(f".agentos/memory/agents/{name}")
        for name, content in RULE_DEFAULTS.items():
            path = self.rules_dir / name
            if not path.exists():
                self.atomic_write(path, content)
                created.append(f".agentos/rules/{name}")

        if write_native_rules:
            for rel, content in NATIVE_RULE_TEMPLATES.items():
                path = self.project_root / rel
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    self.atomic_write(path, content)
                    created.append(rel)
        return created

    def resolve_safe_path(self, rel_path: str) -> Path:
        raw = rel_path.replace("\\", "/")
        if raw.startswith(".agentos/"):
            sub = raw[len(".agentos/") :]
            norm, _ = normalize_project_path(sub, self.agentos_dir, allow_glob=False)
            candidate = (self.agentos_dir / norm).resolve(strict=False)
            if not candidate.is_relative_to(self.agentos_dir.resolve(strict=False)):
                raise ValueError(f"Memory path escapes external state directory: {rel_path}")
            return candidate
        norm, _ = normalize_project_path(rel_path, self.project_root, allow_glob=False)
        return (self.project_root / norm).resolve()

    def atomic_write(self, path: Path, content: str, *, archive_previous: bool = False) -> str:
        self._private_folder(path.parent)
        if archive_previous and path.exists():
            # The folder is part of the name, and O_EXCL never replaces a file that exists.
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            name = "-".join((*self._place_of(path), path.stem))
            history = self.memory_dir / "history"
            self._private_folder(history)
            backup = history / f"{name}.{stamp}.{uuid4().hex[:6]}.md"
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(path.read_text(encoding="utf-8", errors="replace"))

        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".agentos_tmp_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            os.replace(tmp_name, path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return sha256_text(content)

    def _place_of(self, path: Path) -> tuple[str, ...]:
        """The folders of ``path`` inside the memory, so that equal file names stay apart."""
        try:
            return path.parent.relative_to(self.memory_dir).parts
        except ValueError:
            return ()

    def _private_folder(self, folder: Path) -> None:
        """Create ``folder``. Inside the memory, it and its parents are only for this user.

        ``mkdir(parents=True)`` alone would create the parents readable for others.
        """
        folder.mkdir(parents=True, exist_ok=True)
        while folder.is_relative_to(self.agentos_dir):
            os.chmod(folder, 0o700)
            folder = folder.parent

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Let one process at a time compare and replace memory files of this project."""
        self._private_folder(self.memory_dir)
        fd = os.open(self.memory_dir / ".write.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as handle:
            os.fchmod(fd, 0o600)  # Earlier versions created it readable for others.
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def read_with_hash(self, rel_path: str) -> tuple[str, str | None]:
        path = self.resolve_safe_path(rel_path)
        if not path.is_file():
            return "", None
        content = path.read_text(encoding="utf-8", errors="replace")
        return content, sha256_text(content)

    def write_task_memory(self, task_id: str, content: str) -> str:
        path = self.memory_dir / "tasks" / f"{task_id}.md"
        return self.atomic_write(path, content, archive_previous=True)

    def read_task_memory(self, task_id: str) -> str:
        path = self.memory_dir / "tasks" / f"{task_id}.md"
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def list_history(self, limit: int = 20) -> list[str]:
        hist_dir = self.memory_dir / "history"
        if not hist_dir.is_dir():
            return []
        files = sorted(
            hist_dir.glob("*.md"), key=lambda path: path.stat().st_mtime_ns, reverse=True
        )[:limit]
        return [f.name for f in files]

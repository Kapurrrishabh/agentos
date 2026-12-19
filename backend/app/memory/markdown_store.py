"""Atomic local Markdown memory & native rule-file store with revision hashes and history."""

from __future__ import annotations

import hashlib
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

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
    """Manages `<project_root>/.agentos/memory/`, rules, and optional native rule templates."""

    def __init__(self, project_root: str | Path) -> None:
        self.project_root = Path(project_root).resolve()
        self.agentos_dir = self.project_root / ".agentos"
        self.memory_dir = self.agentos_dir / "memory"
        self.rules_dir = self.agentos_dir / "rules"
        self.context_dir = self.agentos_dir / "context"

    def initialize(self, *, write_native_rules: bool = False) -> list[str]:
        """Create directory structure and default files without overwriting existing content."""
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
            d.mkdir(parents=True, exist_ok=True)

        for name, content in SHARED_MEMORY_DEFAULTS.items():
            path = self.memory_dir / name
            if not path.exists():
                self.atomic_write(path, content)
                created.append(str(path.relative_to(self.project_root)))
        for name, content in AGENT_MEMORY_DEFAULTS.items():
            path = self.memory_dir / "agents" / name
            if not path.exists():
                self.atomic_write(path, content)
                created.append(str(path.relative_to(self.project_root)))
        for name, content in RULE_DEFAULTS.items():
            path = self.rules_dir / name
            if not path.exists():
                self.atomic_write(path, content)
                created.append(str(path.relative_to(self.project_root)))

        if write_native_rules:
            for rel, content in NATIVE_RULE_TEMPLATES.items():
                path = self.project_root / rel
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    self.atomic_write(path, content)
                    created.append(rel)
        return created

    def resolve_safe_path(self, rel_path: str) -> Path:
        norm, _ = normalize_project_path(rel_path, self.project_root, allow_glob=False)
        return (self.project_root / norm).resolve()

    def atomic_write(self, path: Path, content: str, *, archive_previous: bool = False) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        if archive_previous and path.exists():
            ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            backup = self.memory_dir / "history" / f"{path.stem}.{ts}.md"
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text(path.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")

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
        files = sorted(hist_dir.glob("*.md"), reverse=True)[:limit]
        return [f.name for f in files]

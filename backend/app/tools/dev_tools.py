"""Shared permission-controlled development tools reusing M5 ownership, Git, and verification."""

from __future__ import annotations

import subprocess
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.tools.code_intel import _is_safe_project_file
from app.tools.registry import ToolRegistry
from app.tools.schemas import (
    DataSensitivity,
    ToolCostClass,
    ToolPermissionClass,
    ToolProvenance,
    ToolSpec,
)
from app.workspaces.ownership import normalize_project_path


class SharedDevToolService:
    """Safe repository development tools bounded to `project_root`."""

    def __init__(self, project_root: str | Path) -> None:
        self.project_root = Path(project_root).resolve()

    def _safe_path(self, rel_path: str) -> Path:
        norm, _kind = normalize_project_path(rel_path, self.project_root, allow_glob=False)
        candidate = (self.project_root / norm).resolve()
        candidate.relative_to(self.project_root)
        if not _is_safe_project_file(candidate, self.project_root):
            raise PermissionError(f"Access denied to excluded or sensitive path: {norm}")
        return candidate

    def read_file(self, path: str, *, max_chars: int = 8000) -> dict[str, object]:
        target = self._safe_path(path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {path}")
        content = target.read_text(encoding="utf-8", errors="replace")
        return {
            "path": str(target.relative_to(self.project_root)),
            "content": content[:max_chars],
            "truncated": len(content) > max_chars,
        }

    def list_directory(self, path: str = ".") -> dict[str, object]:
        base = self.project_root if path in {"", "."} else self._safe_path(path)
        if not base.is_dir():
            raise NotADirectoryError(f"Not a directory: {path}")
        entries: list[str] = []
        for child in sorted(base.iterdir()):
            if child.name.startswith(".env") or child.name in {".git", ".venv", "__pycache__"}:
                continue
            entries.append(child.name + ("/" if child.is_dir() else ""))
        return {"path": str(base.relative_to(self.project_root)), "entries": entries}

    def search_code(self, query: str, *, max_hits: int = 30) -> dict[str, object]:
        hits: list[dict[str, object]] = []
        q_low = query.lower()
        for path in sorted(self.project_root.rglob("*")):
            if not path.is_file() or not _is_safe_project_file(path, self.project_root):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, line in enumerate(text.splitlines(), start=1):
                if q_low in line.lower():
                    hits.append(
                        {
                            "path": str(path.relative_to(self.project_root)),
                            "line": idx,
                            "text": line[:200],
                        }
                    )
                    if len(hits) >= max_hits:
                        return {"query": query, "hits": hits, "truncated": True}
        return {"query": query, "hits": hits, "truncated": False}

    def _git(self, args: list[str]) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.project_root),
            capture_output=True,
            text=True,
            check=False,
        )
        return (proc.stdout + proc.stderr).strip()

    def git_status(self) -> dict[str, object]:
        return {"status": self._git(["status", "--short"])}

    def git_diff(self) -> dict[str, object]:
        return {"diff": self._git(["diff"])[:12000]}

    def git_history(self, *, count: int = 10) -> dict[str, object]:
        return {"log": self._git(["log", f"-{max(1, min(count, 50))}", "--oneline"])}

    def inspect_dependencies(self) -> dict[str, object]:
        found: dict[str, str] = {}
        for fname in ("pyproject.toml", "requirements.txt", "package.json"):
            candidate = self.project_root / fname
            if candidate.is_file() and _is_safe_project_file(candidate, self.project_root):
                found[fname] = candidate.read_text(encoding="utf-8", errors="replace")[:4000]
        return {"files": found}

    def _run_checked(self, argv: list[str], *, timeout: int = 60) -> dict[str, object]:
        proc = subprocess.run(
            argv,
            cwd=str(self.project_root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "command": " ".join(argv),
            "exit_code": proc.returncode,
            "stdout": proc.stdout[:4000],
            "stderr": proc.stderr[:2000],
        }


class _PathIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str


class _DirIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = "."


class _SearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    max_hits: int = Field(default=30, ge=1, le=100)


class _EmptyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _HistoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int = Field(default=10, ge=1, le=50)


class _PatchProposalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    patch: str


class _ReviewReqIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str


class _DevOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: dict[str, object]


def register_dev_tools(registry: ToolRegistry, service: SharedDevToolService) -> None:
    """Register shared dev tools with strict permission classes (no worker shell exec)."""
    prov = ToolProvenance(source="shared_dev_tools", owner="agentos_workspace")

    def _spec(
        tid: str,
        name: str,
        desc: str,
        inp: type[BaseModel],
        perm: ToolPermissionClass,
    ) -> ToolSpec:
        return ToolSpec(
            id=tid,
            name=name,
            description=desc,
            input_schema=inp,
            output_schema=_DevOut,
            permission_class=perm,
            data_sensitivity=DataSensitivity.INTERNAL,
            cost_class=ToolCostClass.FREE_LOCAL,
            category="dev",
            provenance=prov,
        )

    registry.register(
        _spec(
            "dev.read_file",
            "read_file",
            "Read a project file safely (excludes secrets, .venv, .git).",
            _PathIn,
            ToolPermissionClass.READ_ONLY,
        ),
        lambda args, _ctx: _DevOut(data=service.read_file(args.path)),
    )
    registry.register(
        _spec(
            "dev.list_directory",
            "list_directory",
            "List safe directory entries inside project root.",
            _DirIn,
            ToolPermissionClass.READ_ONLY,
        ),
        lambda args, _ctx: _DevOut(data=service.list_directory(args.path)),
    )
    registry.register(
        _spec(
            "dev.search_code",
            "search_code",
            "Search safe source files inside project root.",
            _SearchIn,
            ToolPermissionClass.READ_ONLY,
        ),
        lambda args, _ctx: _DevOut(data=service.search_code(args.query, max_hits=args.max_hits)),
    )
    registry.register(
        _spec(
            "dev.git_status",
            "git_status",
            "Inspect short Git status.",
            _EmptyIn,
            ToolPermissionClass.READ_ONLY,
        ),
        lambda _args, _ctx: _DevOut(data=service.git_status()),
    )
    registry.register(
        _spec(
            "dev.git_diff",
            "git_diff",
            "Inspect current Git diff.",
            _EmptyIn,
            ToolPermissionClass.READ_ONLY,
        ),
        lambda _args, _ctx: _DevOut(data=service.git_diff()),
    )
    registry.register(
        _spec(
            "dev.git_history",
            "git_history",
            "Inspect recent Git commits.",
            _HistoryIn,
            ToolPermissionClass.READ_ONLY,
        ),
        lambda args, _ctx: _DevOut(data=service.git_history(count=args.count)),
    )
    registry.register(
        _spec(
            "dev.inspect_dependencies",
            "inspect_dependencies",
            "Inspect project dependency manifests.",
            _EmptyIn,
            ToolPermissionClass.READ_ONLY,
        ),
        lambda _args, _ctx: _DevOut(data=service.inspect_dependencies()),
    )
    registry.register(
        _spec(
            "dev.run_tests",
            "run_tests",
            "Run approved pytest verification (approval required; denied to inference workers).",
            _EmptyIn,
            ToolPermissionClass.COMMAND_EXEC,
        ),
        lambda _args, _ctx: _DevOut(data=service._run_checked(["pytest", "-q"])),
    )
    registry.register(
        _spec(
            "dev.run_lint",
            "run_lint",
            "Run approved Ruff lint check (approval required; denied to inference workers).",
            _EmptyIn,
            ToolPermissionClass.COMMAND_EXEC,
        ),
        lambda _args, _ctx: _DevOut(data=service._run_checked(["ruff", "check", "."])),
    )
    registry.register(
        _spec(
            "dev.run_format_check",
            "run_format_check",
            "Run approved Ruff format check (approval required; denied to inference workers).",
            _EmptyIn,
            ToolPermissionClass.COMMAND_EXEC,
        ),
        lambda _args, _ctx: _DevOut(data=service._run_checked(["ruff", "format", "--check", "."])),
    )
    registry.register(
        _spec(
            "dev.submit_patch_proposal",
            "submit_patch_proposal",
            "Submit a patch proposal without mutating repository files directly.",
            _PatchProposalIn,
            ToolPermissionClass.LOCAL_DEV,
        ),
        lambda args, _ctx: _DevOut(
            data={
                "status": "proposed",
                "path": normalize_project_path(
                    args.path, service.project_root, allow_glob=False
                )[0],
                "bytes": len(args.patch),
            }
        ),
    )
    registry.register(
        _spec(
            "dev.request_code_review",
            "request_code_review",
            "Request senior independent code review.",
            _ReviewReqIn,
            ToolPermissionClass.LOCAL_DEV,
        ),
        lambda args, _ctx: _DevOut(data={"status": "review_requested", "summary": args.summary}),
    )

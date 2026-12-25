"""Shared permission-controlled development tools reusing M5 ownership, Git, and verification."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.security.file_policy import FileOperation, FilePolicyConfig, SafeFilePolicy
from app.security.git import ShownFiles, run_git
from app.security.redaction import SecretRedactor
from app.tools.registry import ToolRegistry
from app.tools.schemas import (
    DataSensitivity,
    ToolCostClass,
    ToolPermissionClass,
    ToolProvenance,
    ToolSpec,
)

# Nobody asks about more than this, and reading and checking it for secrets takes too long.
MAX_FILE_BYTES = 1_000_000


class SharedDevToolService:
    """Safe repository development tools bounded to `project_root` via SafeFilePolicy."""

    def __init__(
        self,
        project_root: str | Path,
        *,
        policy_config: FilePolicyConfig | None = None,
        redactor: SecretRedactor | None = None,
        stays: Callable[[str], bool] | None = None,
    ) -> None:
        self.stays = stays  # Files that a free model may not see, by their name.
        self.project_root = Path(project_root).resolve()
        self.policy_config = policy_config or FilePolicyConfig()
        self.file_policy = SafeFilePolicy()
        self.redactor = redactor or SecretRedactor()

    def _safe_path(self, rel_path: str, operation: FileOperation = FileOperation.READ) -> Path:
        decision = self.file_policy.evaluate(
            self.project_root, rel_path, operation, self.policy_config
        )
        if not decision.allowed or decision.resolved_path is None:
            raise PermissionError(
                f"Access denied ({decision.reason_code}): {decision.reason}"
            )
        return Path(decision.resolved_path)

    def read_file(self, path: str, *, max_chars: int = 8000) -> dict[str, object]:
        target = self._safe_path(path, FileOperation.READ)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {path}")
        if path not in ShownFiles(self.project_root, but=self.stays):
            raise PermissionError(
                "Access denied (GIT_IGNORED): Git does not list this file, or it is private."
            )
        if target.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("The file is too large to read. Search for a part of it instead.")
        content = self.redactor.redact_text(target.read_text(encoding="utf-8", errors="replace"))
        return {
            "path": str(target.relative_to(self.project_root)),
            "content": content[:max_chars],
            "truncated": len(content) > max_chars,
        }

    def list_directory(self, path: str = ".") -> dict[str, object]:
        base = self._safe_path(path, FileOperation.LIST)
        if not base.is_dir():
            raise NotADirectoryError(f"Not a directory: {path}")
        raw_candidates: list[str] = []
        dir_names: set[str] = set()
        for child in sorted(base.iterdir()):
            rel = str(child.relative_to(self.project_root))
            raw_candidates.append(rel)
            if child.is_dir():
                dir_names.add(rel)
        allowed = self.file_policy.filter_list_entries(
            self.project_root, raw_candidates, self.policy_config
        )
        shown = ShownFiles(self.project_root, but=self.stays)
        entries: list[str] = []
        for decision in allowed:
            if not decision.allowed or not decision.relative_path:
                continue
            rel = decision.relative_path
            if not (shown.holds(rel) if rel in dir_names else rel in shown):
                continue
            name = Path(rel).name
            entries.append(name + ("/" if rel in dir_names else ""))
        return {"path": str(base.relative_to(self.project_root)), "entries": entries}

    def search_code(self, query: str, *, max_hits: int = 30) -> dict[str, object]:
        hits: list[dict[str, object]] = []
        q_low = query.lower()
        if not q_low.strip():
            raise ValueError("Nothing to search for.")
        shown = ShownFiles(self.project_root, but=self.stays)
        for rel in self._files():
            if rel not in shown:
                continue  # A link to a file that Git ignores.
            decision = self.file_policy.evaluate(
                self.project_root, rel, FileOperation.SEARCH, self.policy_config
            )
            if not decision.allowed or decision.resolved_path is None:
                continue
            target = Path(decision.resolved_path)
            try:
                if target.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = target.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if q_low not in text.lower():
                continue
            # A key can span lines, and none of them looks like a secret alone. So a line only
            # counts if it is still there after the whole file was cleaned.
            clean = set(self.redactor.redact_text(text).splitlines())
            for idx, line in enumerate(text.splitlines(), start=1):
                if q_low in line.lower():
                    safe = line if line in clean else self.redactor.redact_text(line)
                    if safe not in clean or q_low not in safe.lower():
                        continue
                    hits.append(
                        {
                            "path": decision.relative_path or rel,
                            "line": idx,
                            "text": safe[:200],
                        }
                    )
                    if len(hits) >= max_hits:
                        return {"query": query, "hits": hits, "truncated": True}
        return {"query": query, "hits": hits, "truncated": False}

    def _files(self) -> list[str]:
        """What Git tracks or would track. Outside Git, everything that is not hidden."""
        listed = run_git(
            self.project_root,
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            check=False,
        )
        if listed.returncode == 0:
            return sorted(name for name in set(listed.stdout.split("\0")) if name)
        return sorted(
            str(path.relative_to(self.project_root))
            for path in self.project_root.rglob("[!.]*")
            if path.is_file()
        )

    def _git(self, args: list[str]) -> str:
        proc = run_git(self.project_root, *args, check=False)
        return (proc.stdout + proc.stderr).strip()

    def git_status(self) -> dict[str, object]:
        return {"status": self._git(["status", "--short"])}

    def git_diff(self) -> dict[str, object]:
        return {"diff": self.redactor.redact_text(self._git(["diff"])[:12000])}

    def git_history(self, *, count: int = 10) -> dict[str, object]:
        return {"log": self._git(["log", f"-{max(1, min(count, 50))}", "--oneline"])}

    def inspect_dependencies(self) -> dict[str, object]:
        found: dict[str, str] = {}
        for fname in ("pyproject.toml", "requirements.txt", "package.json"):
            decision = self.file_policy.evaluate(
                self.project_root, fname, FileOperation.READ, self.policy_config
            )
            if decision.allowed and decision.resolved_path is not None:
                target = Path(decision.resolved_path)
                if target.is_file():
                    found[fname] = self.redactor.redact_text(
                        target.read_text(encoding="utf-8", errors="replace")[:4000]
                    )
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


def register_reading_tools(registry: ToolRegistry, service: SharedDevToolService) -> None:
    """Register what only reads files of the project."""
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

    register_reading_tools(registry, service)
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
                "path": service.file_policy.evaluate(
                    service.project_root,
                    args.path,
                    FileOperation.WRITE,
                    FilePolicyConfig(allowed_write_patterns=("**",)),
                ).relative_path
                or str(
                    service._safe_path(args.path, FileOperation.READ).relative_to(
                        service.project_root
                    )
                ),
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

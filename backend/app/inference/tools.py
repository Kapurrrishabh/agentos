"""Permission-controlled tool executor for inference workers reusing M5 ownership and locks."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import Session

from app.database.models import AuditLog, Project, Task, Workspace
from app.inference.context_manager import ContextManager
from app.inference.schemas.request import ToolCallProposal, ToolDefinition
from app.workspaces.locks import LockConflictError, WorkspaceLockManager
from app.workspaces.ownership import (
    FileOwnershipManager,
    InvalidOwnershipPathError,
    normalize_project_path,
)

ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "list_files",
        "search_code",
        "get_task_context",
        "get_project_summary",
        "inspect_git_diff",
        "propose_patch",
        "submit_test_cases",
        "submit_documentation",
        "request_review",
    }
)


class ToolExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call_id: str
    tool_name: str
    status: Literal["ok", "denied", "error"]
    output: dict[str, object]
    error: str | None = None


class ReadFileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str


class ListFilesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = ""


class SearchCodeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    path: str = ""


class EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposePatchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    patch: str


class SubmitContentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    content: str


class RequestReviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str


ARG_SCHEMAS: dict[str, type[BaseModel]] = {
    "read_file": ReadFileArgs,
    "list_files": ListFilesArgs,
    "search_code": SearchCodeArgs,
    "get_task_context": EmptyArgs,
    "get_project_summary": EmptyArgs,
    "inspect_git_diff": EmptyArgs,
    "propose_patch": ProposePatchArgs,
    "submit_test_cases": SubmitContentArgs,
    "submit_documentation": SubmitContentArgs,
    "request_review": RequestReviewArgs,
}


def default_tool_definitions() -> list[ToolDefinition]:
    return [
        ToolDefinition(
            name=name,
            description=f"AgentOS controlled tool: {name}",
            parameters_schema=schema.model_json_schema(),
        )
        for name, schema in ARG_SCHEMAS.items()
    ]


class InferenceToolExecutor:
    """Validates and executes allowlisted tool proposals under M5 ownership and lock guards."""

    def __init__(
        self,
        db: Session,
        *,
        ownership_manager: FileOwnershipManager | None = None,
        lock_manager: WorkspaceLockManager | None = None,
        context_manager: ContextManager | None = None,
    ) -> None:
        self.db = db
        self.ownership_manager = ownership_manager or FileOwnershipManager(db)
        self.lock_manager = lock_manager or WorkspaceLockManager(db)
        self.context_manager = context_manager or ContextManager()

    def _audit(
        self,
        *,
        workspace_id: str | None,
        task_id: str | None,
        tool_name: str,
        result: str,
        metadata: dict[str, object],
    ) -> None:
        self.db.add(
            AuditLog(
                actor_type="inference_worker",
                actor_id=task_id,
                action=f"inference_tool_{tool_name}",
                resource_type="workspace",
                resource_id=workspace_id or (task_id or "none"),
                result=result,
                metadata_json=metadata,
            )
        )
        self.db.commit()

    def execute(
        self,
        proposal: ToolCallProposal,
        *,
        project_id: str,
        task_id: str | None = None,
        workspace_id: str | None = None,
    ) -> ToolExecutionResult:
        if proposal.name not in ALLOWED_TOOLS:
            self._audit(
                workspace_id=workspace_id,
                task_id=task_id,
                tool_name=proposal.name,
                result="denied",
                metadata={"reason": "tool_not_allowlisted"},
            )
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="denied",
                output={},
                error=f"Tool '{proposal.name}' is not allowed for inference workers.",
            )

        schema = ARG_SCHEMAS[proposal.name]
        try:
            args = schema.model_validate(proposal.arguments)
        except ValidationError as exc:
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="error",
                output={},
                error=f"Invalid tool arguments: {exc}",
            )

        project = self.db.get(Project, project_id)
        if project is None:
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="error",
                output={},
                error="Project not found",
            )
        workspace = self.db.get(Workspace, workspace_id) if workspace_id else None
        task = self.db.get(Task, task_id) if task_id else None
        root = Path(workspace.worktree_path if workspace else project.root_path).resolve()

        # Write-oriented proposals enforce M5 FileOwnershipManager + WorkspaceLockManager checks
        if proposal.name in {"propose_patch", "submit_test_cases", "submit_documentation"}:
            target_path = args.path
            try:
                norm, _kind = normalize_project_path(target_path, root, allow_glob=False)
            except InvalidOwnershipPathError as exc:
                self._audit(
                    workspace_id=workspace_id,
                    task_id=task_id,
                    tool_name=proposal.name,
                    result="denied",
                    metadata={"path": target_path, "reason": str(exc)},
                )
                return ToolExecutionResult(
                    call_id=proposal.call_id,
                    tool_name=proposal.name,
                    status="denied",
                    output={},
                    error=str(exc),
                )

            if workspace is not None:
                if not self.ownership_manager.is_write_authorized(
                    workspace_id=workspace.id,
                    target_path=norm,
                    project_root=project.root_path,
                    worktree_root=root,
                ):
                    self._audit(
                        workspace_id=workspace.id,
                        task_id=task_id,
                        tool_name=proposal.name,
                        result="denied",
                        metadata={"path": norm, "reason": "outside_file_ownership"},
                    )
                    return ToolExecutionResult(
                        call_id=proposal.call_id,
                        tool_name=proposal.name,
                        status="denied",
                        output={},
                        error=f"Write proposal for '{norm}' denied by active file ownership.",
                    )
                if task is not None:
                    try:
                        # Check non-conflicting lock availability without mutating repo files
                        lock = self.lock_manager.acquire(
                            project_id=project.id,
                            workspace_id=workspace.id,
                            task_id=task.id,
                            resource_path=norm,
                            lock_type="write",
                        )
                        self.lock_manager.release(lock.id, task_id=task.id)
                    except LockConflictError as exc:
                        return ToolExecutionResult(
                            call_id=proposal.call_id,
                            tool_name=proposal.name,
                            status="denied",
                            output={},
                            error=str(exc),
                        )

            self._audit(
                workspace_id=workspace_id,
                task_id=task_id,
                tool_name=proposal.name,
                result="accepted_proposal",
                metadata={"path": norm},
            )
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="ok",
                output={"path": norm, "status": "proposal_recorded", "requires_approval": True},
            )

        if proposal.name == "read_file":
            try:
                norm, _ = normalize_project_path(args.path, root, allow_glob=False)  # type: ignore[attr-defined]
            except InvalidOwnershipPathError as exc:
                return ToolExecutionResult(
                    call_id=proposal.call_id,
                    tool_name=proposal.name,
                    status="denied",
                    output={},
                    error=str(exc),
                )
            full = (root / norm).resolve()
            if not full.is_file():
                return ToolExecutionResult(
                    call_id=proposal.call_id,
                    tool_name=proposal.name,
                    status="error",
                    output={},
                    error=f"File not found: {norm}",
                )
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="ok",
                output=self.context_manager.get_file_excerpt(full),
            )

        if proposal.name == "list_files":
            rel = str(getattr(args, "path", "") or "")
            target = root
            if rel:
                try:
                    norm, _ = normalize_project_path(rel, root, allow_glob=False)
                except InvalidOwnershipPathError as exc:
                    return ToolExecutionResult(
                        call_id=proposal.call_id,
                        tool_name=proposal.name,
                        status="denied",
                        output={},
                        error=str(exc),
                    )
                target = (root / norm).resolve()
            files = sorted(
                str(p.relative_to(root))
                for p in target.rglob("*")
                if ".git" not in p.parts and "__pycache__" not in p.parts and p.is_file()
            )[:100]
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="ok",
                output={"files": files},
            )

        if proposal.name == "search_code":
            query = str(getattr(args, "query", ""))
            hits: list[dict[str, object]] = []
            for p in root.rglob("*"):
                if (
                    not p.is_file()
                    or ".git" in p.parts
                    or "__pycache__" in p.parts
                    or ".venv" in p.parts
                ):
                    continue
                if p.stat().st_size > 200_000:
                    continue
                text = p.read_text(encoding="utf-8", errors="ignore")
                if query in text:
                    hits.append({"path": str(p.relative_to(root))})
                    if len(hits) >= 30:
                        break
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="ok",
                output={"matches": hits},
            )

        if proposal.name == "get_project_summary":
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="ok",
                output={"summary": self.context_manager.get_repository_summary(root)},
            )

        if proposal.name == "get_task_context":
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="ok",
                output={
                    "task_id": task.id if task else None,
                    "name": task.name if task else None,
                    "description": task.description if task else None,
                    "acceptance_criteria": task.acceptance_criteria if task else [],
                },
            )

        if proposal.name == "inspect_git_diff":
            proc = subprocess.run(
                ["git", "diff", "HEAD"],
                cwd=root,
                check=False,
                capture_output=True,
                text=True,
            )
            return ToolExecutionResult(
                call_id=proposal.call_id,
                tool_name=proposal.name,
                status="ok",
                output={"diff": proc.stdout[:4000]},
            )

        # request_review
        self._audit(
            workspace_id=workspace_id,
            task_id=task_id,
            tool_name=proposal.name,
            result="review_requested",
            metadata={"summary": getattr(args, "summary", "")},
        )
        return ToolExecutionResult(
            call_id=proposal.call_id,
            tool_name=proposal.name,
            status="ok",
            output={"status": "review_requested", "summary": getattr(args, "summary", "")},
        )

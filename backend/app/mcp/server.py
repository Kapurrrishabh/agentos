"""Local AgentOS MCP server (JSON-RPC 2.0 over stdio) reusing core services."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.database.models import Artifact, AuditLog, Project, Task, Workspace
from app.delegation.service import DelegationRequest, DelegationService
from app.inference.context_manager import ContextManager
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter
from app.inference.worker_pool import InferenceWorkerPool
from app.memory.coordinator import MemoryCoordinator, MemoryUpdateProposalInput
from app.memory.graph_store import ProjectGraphStore
from app.memory.markdown_store import MarkdownMemoryStore
from app.workspaces.integration import GitIntegrationManager
from app.workspaces.ownership import FileOwnershipManager, normalize_project_path
from app.workspaces.proposals import IntegrationProposalService

MCP_PROTOCOL_VERSION = "2025-11-25"


class _TaskIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str


class _ProjectIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str


class _SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    query: str


class _ApiContractArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    name: str | None = None


class _SubmitPatchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    workspace_id: str
    path: str
    patch: str


class _SubmitTestResultArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    command: str
    exit_code: int
    summary: str = ""


class _RequestReviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    summary: str
    caller_session_id: str | None = None


class _InspectDiffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    task_id: str
    workspace_id: str


class _SubmitIntegrationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    task_id: str
    workspace_id: str
    target_branch: str | None = None
    run_verification: bool = True


class _CancelDelegationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    caller_session_id: str | None = None


class _AwaitDelegationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    timeout_seconds: float = Field(default=30.0, gt=0.0, le=300.0)


class _GraphContextArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    query: str
    hops: int = Field(default=2, ge=1, le=3)


class _GetMemoryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    target_file: str = ".agentos/memory/PROJECT.md"


class _ModelCapsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: str
    provider_type: str | None = None


TOOL_SCHEMAS: dict[str, tuple[str, type[BaseModel]]] = {
    "agentos.delegate_subtask": (
        "Create and run a bounded child task delegated to an economical inference worker.",
        DelegationRequest,
    ),
    "agentos.get_delegation_status": (
        "Return persisted status and worker run reference for a delegated child task.",
        _TaskIdArgs,
    ),
    "agentos.get_delegation_result": (
        "Return persisted artifact result and usage metrics for a delegated child task.",
        _TaskIdArgs,
    ),
    "agentos.await_delegation": (
        "Return current or completed delegation result within timeout.",
        _AwaitDelegationArgs,
    ),
    "agentos.cancel_delegation": (
        "Cancel an incomplete delegated child task (verified against caller identity).",
        _CancelDelegationArgs,
    ),
    "agentos.get_task_context": (
        "Return targeted task description, criteria, and metadata.",
        _TaskIdArgs,
    ),
    "agentos.get_project_context": (
        "Return compact indexed project summary without dumping full repo contents.",
        _ProjectIdArgs,
    ),
    "agentos.search_project_files": (
        "Search project files for a literal query string within the project root.",
        _SearchArgs,
    ),
    "agentos.get_api_contract": (
        "Retrieve persisted API contract artifacts for a project.",
        _ApiContractArgs,
    ),
    "agentos.submit_patch": (
        "Record a patch proposal after verifying active M5 file ownership and path containment.",
        _SubmitPatchArgs,
    ),
    "agentos.submit_test_result": (
        "Record an untrusted agent-reported test observation (does not bypass verification gates).",
        _SubmitTestResultArgs,
    ),
    "agentos.request_review": (
        "Request an independent code review for a task.",
        _RequestReviewArgs,
    ),
    "agentos.inspect_diff": (
        "Inspect task branch diff, changed files, and SHA-256 diff hash.",
        _InspectDiffArgs,
    ),
    "agentos.submit_for_integration": (
        "Create an M5 integration proposal (never auto-merges or pushes).",
        _SubmitIntegrationArgs,
    ),
    "agentos.get_task_status": (
        "Alias returning persisted status and worker run reference for a task.",
        _TaskIdArgs,
    ),
    "agentos.get_worker_result": (
        "Return persisted worker execution artifact for a delegated task.",
        _TaskIdArgs,
    ),
    "agentos.get_graph_context": (
        "Query local LadybugDB project knowledge graph for relevant entities and links.",
        _GraphContextArgs,
    ),
    "agentos.get_memory": (
        "Read a scoped local Markdown memory document with its SHA-256 hash.",
        _GetMemoryArgs,
    ),
    "agentos.propose_memory_update": (
        "Submit a validated MemoryUpdateProposal to the central MemoryCoordinator.",
        MemoryUpdateProposalInput,
    ),
    "agentos.get_model_capabilities": (
        "Inspect verified capability metadata for a registered inference model.",
        _ModelCapsArgs,
    ),
    "agentos.get_routing_decision": (
        "Return persisted routing explanations for a task.",
        _TaskIdArgs,
    ),
}


class AgentOSMCPServer:
    """Standards-compliant MCP JSON-RPC 2.0 server backed directly by AgentOS services."""

    def __init__(
        self,
        db: Session,
        *,
        worker_pool: InferenceWorkerPool | None = None,
    ) -> None:
        self.db = db
        self.worker_pool = worker_pool
        self.delegation = DelegationService(db, worker_pool=worker_pool)
        self.context_manager = ContextManager()
        self.ownership = FileOwnershipManager(db)
        self.git_manager = GitIntegrationManager(db)
        self.proposals = IntegrationProposalService(db)
        self.initialized = False

    def list_tools(self) -> list[dict[str, object]]:
        return [
            {
                "name": name,
                "description": desc,
                "inputSchema": schema.model_json_schema(),
            }
            for name, (desc, schema) in TOOL_SCHEMAS.items()
        ]

    async def call_tool(self, name: str, arguments: dict[str, object]) -> dict[str, object]:
        spec = TOOL_SCHEMAS.get(name)
        if spec is None:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Unknown MCP tool: {name}"}],
            }
        _desc, schema = spec
        try:
            args = schema.model_validate(arguments or {})
        except ValidationError as exc:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Invalid arguments: {exc}"}],
            }

        try:
            payload = await self._dispatch(name, args)
            return {
                "isError": False,
                "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
                "structuredContent": payload,
            }
        except Exception as exc:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
            }

    async def _dispatch(self, name: str, args: BaseModel) -> dict[str, object]:
        if name == "agentos.delegate_subtask":
            req = (
                args
                if isinstance(args, DelegationRequest)
                else DelegationRequest.model_validate(args.model_dump())
            )
            return await self.delegation.delegate_and_execute(req)

        if name == "agentos.get_delegation_status":
            return self.delegation.get_status(args.task_id)  # type: ignore[attr-defined]

        if name == "agentos.get_delegation_result":
            return self.delegation.get_result(args.task_id)  # type: ignore[attr-defined]

        if name == "agentos.await_delegation":
            return self.delegation.get_result(args.task_id)  # type: ignore[attr-defined]

        if name == "agentos.cancel_delegation":
            return self.delegation.cancel(
                args.task_id,  # type: ignore[attr-defined]
                caller_session_id=args.caller_session_id,  # type: ignore[attr-defined]
            )

        if name == "agentos.get_task_context":
            task = self.db.get(Task, args.task_id)  # type: ignore[attr-defined]
            if task is None:
                raise ValueError("Task not found")
            return {
                "task_id": task.id,
                "parent_task_id": task.parent_task_id,
                "project_id": task.project_id,
                "name": task.name,
                "description": task.description,
                "status": task.status,
                "acceptance_criteria": list(task.acceptance_criteria or []),
            }

        if name == "agentos.get_project_context":
            project = self.db.get(Project, args.project_id)  # type: ignore[attr-defined]
            if project is None:
                raise ValueError("Project not found")
            return {
                "project_id": project.id,
                "name": project.name,
                "default_branch": project.default_branch,
                "summary": self.context_manager.get_repository_summary(project.root_path),
            }

        if name == "agentos.search_project_files":
            project = self.db.get(Project, args.project_id)  # type: ignore[attr-defined]
            if project is None:
                raise ValueError("Project not found")
            root = Path(project.root_path).resolve()
            query = str(args.query)  # type: ignore[attr-defined]
            matches: list[str] = []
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
                if query in p.read_text(encoding="utf-8", errors="ignore"):
                    matches.append(str(p.relative_to(root)))
                    if len(matches) >= 30:
                        break
            return {"matches": matches}

        if name == "agentos.get_api_contract":
            contracts = (
                self.db.query(Artifact)
                .filter(
                    Artifact.project_id == args.project_id,  # type: ignore[attr-defined]
                    Artifact.artifact_type == "api_contract",
                )
                .all()
            )
            return {
                "contracts": [
                    {"id": c.id, "file_path": c.file_path, "metadata": c.metadata_json}
                    for c in contracts
                ]
            }

        if name == "agentos.submit_patch":
            task = self.db.get(Task, args.task_id)  # type: ignore[attr-defined]
            ws = self.db.get(Workspace, args.workspace_id)  # type: ignore[attr-defined]
            if task is None or ws is None:
                raise ValueError("Task or workspace not found")
            if ws.project_id != task.project_id:
                raise PermissionError("Workspace belongs to a different project")
            project = self.db.get(Project, task.project_id)
            if project is None:
                raise ValueError("Project not found")
            norm, _ = normalize_project_path(args.path, ws.worktree_path, allow_glob=False)  # type: ignore[attr-defined]
            if not self.ownership.is_write_authorized(
                workspace_id=ws.id,
                target_path=norm,
                project_root=project.root_path,
                worktree_root=ws.worktree_path,
            ):
                raise PermissionError(f"Path '{norm}' is outside active file ownership")
            artifact = Artifact(
                project_id=project.id,
                task_id=task.id,
                artifact_type="patch_proposal",
                file_path=norm,
                metadata_json={"path": norm, "patch": args.patch, "requires_verification": True},  # type: ignore[attr-defined]
            )
            self.db.add(artifact)
            self.db.commit()
            return {"artifact_id": artifact.id, "path": norm, "status": "proposal_recorded"}

        if name == "agentos.submit_test_result":
            task = self.db.get(Task, args.task_id)  # type: ignore[attr-defined]
            if task is None:
                raise ValueError("Task not found")
            artifact = Artifact(
                project_id=task.project_id,
                task_id=task.id,
                artifact_type="agent_reported_test",
                metadata_json={
                    "command": args.command,  # type: ignore[attr-defined]
                    "exit_code": args.exit_code,  # type: ignore[attr-defined]
                    "summary": args.summary,  # type: ignore[attr-defined]
                    "verified_by_agentos": False,
                },
            )
            self.db.add(artifact)
            self.db.commit()
            return {"artifact_id": artifact.id, "verified_by_agentos": False}

        if name == "agentos.request_review":
            task = self.db.get(Task, args.task_id)  # type: ignore[attr-defined]
            if task is None:
                raise ValueError("Task not found")
            self.db.add(
                AuditLog(
                    actor_type="session" if args.caller_session_id else "orchestrator",  # type: ignore[attr-defined]
                    actor_id=args.caller_session_id,  # type: ignore[attr-defined]
                    action="review_requested",
                    resource_type="task",
                    resource_id=task.id,
                    result="pending",
                    metadata_json={"summary": args.summary},  # type: ignore[attr-defined]
                )
            )
            self.db.commit()
            return {"task_id": task.id, "status": "review_requested"}

        if name == "agentos.inspect_diff":
            project = self.db.get(Project, args.project_id)  # type: ignore[attr-defined]
            task = self.db.get(Task, args.task_id)  # type: ignore[attr-defined]
            ws = self.db.get(Workspace, args.workspace_id)  # type: ignore[attr-defined]
            if project is None or task is None or ws is None:
                raise ValueError("Project, task, or workspace not found")
            info = self.git_manager.inspect_branch(project, task, ws)
            return {
                "source_branch": info["source_branch"],
                "target_branch": info["target_branch"],
                "changed_files": info["changed_files"],
                "diff_hash": info["diff_hash"],
                "diff_text": info["diff_text"],
            }

        # agentos.submit_for_integration
        if name == "agentos.submit_for_integration":
            proposal = self.proposals.create_proposal(
                project_id=args.project_id,  # type: ignore[attr-defined]
                task_id=args.task_id,  # type: ignore[attr-defined]
                workspace_id=args.workspace_id,  # type: ignore[attr-defined]
                target_branch=args.target_branch,  # type: ignore[attr-defined]
                run_verification=args.run_verification,  # type: ignore[attr-defined]
            )
            return self.proposals.get_summary(proposal.id)

        if name == "agentos.get_task_status":
            return self.delegation.get_status(args.task_id)  # type: ignore[attr-defined]

        if name == "agentos.get_worker_result":
            return self.delegation.get_result(args.task_id)  # type: ignore[attr-defined]

        if name == "agentos.get_graph_context":
            project = self.db.get(Project, args.project_id)  # type: ignore[attr-defined]
            if project is None:
                raise ValueError("Project not found")
            store = ProjectGraphStore(project.root_path)
            try:
                matches = store.query_by_text(project.id, args.query, limit=15)  # type: ignore[attr-defined]
                return {"matches": matches, "stats": store.stats()}
            finally:
                store.close()

        if name == "agentos.get_memory":
            project = self.db.get(Project, args.project_id)  # type: ignore[attr-defined]
            if project is None:
                raise ValueError("Project not found")
            md = MarkdownMemoryStore(project.root_path)
            content, digest = md.read_with_hash(args.target_file)  # type: ignore[attr-defined]
            return {"target_file": args.target_file, "sha256": digest, "content": content[:4000]}  # type: ignore[attr-defined]

        if name == "agentos.propose_memory_update":
            data = (
                args
                if isinstance(args, MemoryUpdateProposalInput)
                else MemoryUpdateProposalInput.model_validate(args.model_dump())
            )
            row = MemoryCoordinator(self.db).submit_proposal(data)
            return {"proposal_id": row.id, "status": row.status, "proposal_file": row.proposal_file}

        if name == "agentos.get_model_capabilities":
            info = InferenceModelRegistry(self.db).get_model(
                args.model_id,  # type: ignore[attr-defined]
                provider_type=args.provider_type,  # type: ignore[attr-defined]
            )
            if info is None:
                raise ValueError(f"Model not found: {args.model_id}")  # type: ignore[attr-defined]
            return info.model_dump(mode="json")

        # agentos.get_routing_decision
        decisions = InferenceRouter(self.db).explain_task(args.task_id)  # type: ignore[attr-defined]
        return {
            "decisions": [
                {
                    "id": d.id,
                    "mode": d.routing_mode,
                    "selected_provider": d.selected_provider,
                    "selected_model": d.selected_model,
                    "reason": d.selection_reason,
                }
                for d in decisions
            ]
        }

    async def handle_message(self, message: dict[str, object]) -> dict[str, object] | None:
        msg_id = message.get("id")
        method = str(message.get("method") or "")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        if method == "notifications/initialized":
            self.initialized = True
            return None

        if method == "initialize":
            self.initialized = True
            requested_version = str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": requested_version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "agentos-mcp", "version": "0.1.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": self.list_tools()}}

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            result = await self.call_tool(tool_name, tool_args)
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    async def serve_stdio_async(
        self, stdin: TextIO | None = None, stdout: TextIO | None = None
    ) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for line in in_stream:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except ValueError:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
                out_stream.write(json.dumps(err) + "\n")
                out_stream.flush()
                continue
            resp = await self.handle_message(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp) + "\n")
                out_stream.flush()

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        asyncio.run(self.serve_stdio_async(stdin=stdin, stdout=stdout))

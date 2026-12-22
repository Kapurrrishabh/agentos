"""Canonical token-bounded SessionBootstrapEngine feeding coding agents and inference APIs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import Artifact, AuditLog, Project, Task, Workspace
from app.inference.context_manager import ContextManager
from app.memory.graph_store import ProjectGraphStore
from app.memory.markdown_store import MarkdownMemoryStore, sha256_text


class ContextBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    task_id: str | None = None
    agent_id: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    session_id: str | None = None
    global_rules: str = ""
    security_constraints: str = ""
    provider_rules: str = ""
    project_summary: str = ""
    task_memory: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    file_ownership: list[str] = Field(default_factory=list)
    graph_context: list[dict[str, str]] = Field(default_factory=list)
    relevant_files: list[dict[str, str]] = Field(default_factory=list)
    decisions_excerpt: str = ""
    api_contracts: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0
    bundle_checksum: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class SessionBootstrapEngine:
    """Assembles prioritized, token-bounded ContextBundle without dropping security or criteria."""

    def __init__(
        self,
        db: Session,
        *,
        context_manager: ContextManager | None = None,
    ) -> None:
        self.db = db
        self.context_manager = context_manager or ContextManager()
        self._bundle_cache: dict[str, ContextBundle] = {}

    def build_bundle(
        self,
        *,
        project_id: str,
        task_id: str | None = None,
        agent_id: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        session_id: str | None = None,
        max_input_tokens: int = 2000,
        graph_store: ProjectGraphStore | None = None,
        relevant_file_paths: list[str] | None = None,
        persist_artifacts: bool = True,
    ) -> ContextBundle:
        project = self.db.get(Project, project_id)
        if project is None:
            raise ValueError(f"Project not found: {project_id}")

        store = MarkdownMemoryStore(project.root_path, project_id=project.id)
        if persist_artifacts:
            store.initialize()

        global_rules, _ = store.read_with_hash(".agentos/rules/common.md")
        security_rules, _ = store.read_with_hash(".agentos/rules/security.md")
        provider_rules = ""
        if provider_id:
            provider_rules, _ = store.read_with_hash(
                f".agentos/rules/providers/{provider_id.lower()}.md"
            )
        project_summary, _ = store.read_with_hash(".agentos/memory/PROJECT.md")
        decisions, _ = store.read_with_hash(".agentos/memory/DECISIONS.md")

        task_memory = ""
        acceptance_criteria: list[str] = []
        ownership_paths: list[str] = []
        graph_context: list[dict[str, str]] = []

        if task_id:
            task = self.db.get(Task, task_id)
            if task is not None:
                task_memory = store.read_task_memory(task.id) or (
                    f"# {task.name}\n\n{task.description}\n"
                )
                acceptance_criteria = list(task.acceptance_criteria or [])
                if task.workspace_id:
                    ws = self.db.get(Workspace, task.workspace_id)
                    if ws is not None:
                        ownership_paths = [
                            str(p) for p in (ws.file_ownership_json or {}).get("write_paths", [])
                        ]
                if graph_store is not None:
                    graph_context = graph_store.query_neighborhood(
                        project.id, f"task:{task.id}", hops=2, limit=20
                    )

        # Relevant file excerpts under remaining character budget
        # The estimator counts UTF-8 bytes plus 10%, so a token budget is worth this many bytes.
        char_budget = max(800, max_input_tokens * 10 // 11)
        used = (
            len(global_rules)
            + len(security_rules)
            + len(provider_rules)
            + len(project_summary)
            + len(task_memory)
            + len(json.dumps(acceptance_criteria))
        )
        # Never drop security rules or acceptance criteria; trim optional excerpts first
        if used + len(decisions) > char_budget:
            decisions = decisions[: max(0, char_budget - used)]
        used += len(decisions)

        files_payload: list[dict[str, str]] = []
        root = Path(project.root_path).resolve()
        for rel in relevant_file_paths or []:
            if used >= char_budget:
                break
            candidate = (root / rel).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_file():
                continue
            try:
                excerpt_info = self.context_manager.get_file_excerpt(candidate, project_root=root)
            except PermissionError:
                continue  # A file that no model may see, such as one with keys.
            remaining = char_budget - used
            excerpt = excerpt_info["excerpt"][:remaining]
            used += len(excerpt)
            files_payload.append(
                {"path": rel, "sha256": excerpt_info["sha256"], "excerpt": excerpt}
            )

        contracts = [
            c.file_path or c.id
            for c in self.db.query(Artifact)
            .filter(Artifact.project_id == project.id, Artifact.artifact_type == "api_contract")
            .all()
        ]

        bundle = ContextBundle(
            project_id=project.id,
            task_id=task_id,
            agent_id=agent_id,
            provider_id=provider_id,
            model_id=model_id,
            session_id=session_id,
            global_rules=global_rules,
            security_constraints=security_rules,
            provider_rules=provider_rules,
            project_summary=project_summary,
            task_memory=task_memory,
            acceptance_criteria=acceptance_criteria,
            file_ownership=ownership_paths,
            graph_context=graph_context,
            relevant_files=files_payload,
            decisions_excerpt=decisions,
            api_contracts=contracts,
            estimated_tokens=max(1, (used * 11 + 9) // 10),
        )
        checksum = sha256_text(
            json.dumps(bundle.model_dump(exclude={"bundle_checksum", "created_at"}), sort_keys=True)
        )
        bundle.bundle_checksum = checksum
        self._bundle_cache[checksum] = bundle

        if persist_artifacts:
            manifest_path = store.context_dir / "bootstrap_manifest.json"
            store.atomic_write(
                manifest_path,
                json.dumps(
                    {
                        "project_id": project.id,
                        "task_id": task_id,
                        "session_id": session_id,
                        "bundle_checksum": checksum,
                        "estimated_tokens": bundle.estimated_tokens,
                        "updated_at": bundle.created_at,
                    },
                    indent=2,
                ),
            )
        self.db.add(
            AuditLog(
                actor_type="session" if session_id else "orchestrator",
                actor_id=session_id,
                action="session_bootstrapped",
                resource_type="project",
                resource_id=project.id,
                result="ready",
                metadata_json={
                    "task_id": task_id,
                    "bundle_checksum": checksum,
                    "estimated_tokens": bundle.estimated_tokens,
                },
            )
        )
        self.db.commit()
        return bundle

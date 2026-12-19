"""Incremental local Python AST & SQLite-projection indexer for LadybugDB."""

from __future__ import annotations

import ast
import hashlib
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models import (
    Agent,
    Artifact,
    GraphSyncState,
    Project,
    Provider,
    Task,
    TaskDependency,
    Workspace,
)
from app.memory.graph_store import ProjectGraphStore

IGNORED_PARTS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        ".agentos",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)
MAX_INDEX_FILE_BYTES = 512 * 1024


def _is_ignored(rel: Path) -> bool:
    if any(part in IGNORED_PARTS for part in rel.parts):
        return True
    name = rel.name.lower()
    if (
        name.startswith(".env")
        or "secret" in name
        or name.endswith(".pem")
        or name.endswith(".key")
    ):
        return True
    return False


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ProjectIndexer:
    """Indexes repository files (Python AST) and SQLite task/agent entities into LadybugDB."""

    def __init__(self, db: Session, graph_store: ProjectGraphStore) -> None:
        self.db = db
        self.graph = graph_store

    def index_project(self, project: Project, *, full_rebuild: bool = False) -> dict[str, object]:
        root = Path(project.root_path).resolve()
        if full_rebuild:
            self.graph.rebuild_reset()

        project_node_id = f"project:{project.id}"
        self.graph.upsert_node(
            node_id=project_node_id,
            project_id=project.id,
            node_type="Project",
            name=project.name,
            path="",
        )

        # Build module lookup map first for resolving local Python imports
        py_files: list[Path] = []
        module_to_rel: dict[str, str] = {}
        all_files: list[Path] = []

        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if _is_ignored(rel):
                continue
            try:
                if path.stat().st_size > MAX_INDEX_FILE_BYTES:
                    continue
            except OSError:
                continue
            all_files.append(path)
            if path.suffix == ".py":
                py_files.append(path)
                rel_posix = rel.as_posix()
                mod_name = rel_posix[:-3].replace("/", ".")
                if mod_name.endswith(".__init__"):
                    mod_name = mod_name[: -len(".__init__")]
                module_to_rel[mod_name] = rel_posix
                module_to_rel[path.stem] = rel_posix

        indexed_files = 0
        skipped_unchanged = 0
        seen_dirs: set[str] = set()
        aggregate_hash = hashlib.sha256()

        for path in all_files:
            rel_posix = path.relative_to(root).as_posix()
            digest = _sha256_file(path)
            aggregate_hash.update(f"{rel_posix}:{digest}\n".encode())
            file_node_id = f"file:{project.id}:{rel_posix}"

            parent_rel = path.relative_to(root).parent.as_posix()
            parent_node_id = project_node_id
            if parent_rel and parent_rel != ".":
                if parent_rel not in seen_dirs:
                    seen_dirs.add(parent_rel)
                    self.graph.upsert_node(
                        node_id=f"dir:{project.id}:{parent_rel}",
                        project_id=project.id,
                        node_type="Directory",
                        name=Path(parent_rel).name,
                        path=parent_rel,
                    )
                    self.graph.upsert_edge(
                        src_id=project_node_id,
                        dst_id=f"dir:{project.id}:{parent_rel}",
                        rel_type="CONTAINS",
                        evidence=parent_rel,
                    )
                parent_node_id = f"dir:{project.id}:{parent_rel}"

            # Incremental hash check
            if not full_rebuild and self.graph.get_file_hash(file_node_id) == digest:
                skipped_unchanged += 1
                continue

            is_test = (
                path.name.startswith("test_")
                or path.name.endswith("_test.py")
                or "tests" in path.parts
            )
            self.graph.delete_file_subtree(file_node_id)
            self.graph.upsert_node(
                node_id=file_node_id,
                project_id=project.id,
                node_type="Test" if is_test else "File",
                name=path.name,
                path=rel_posix,
                content_hash=digest,
                metadata={"suffix": path.suffix},
            )
            self.graph.upsert_edge(
                src_id=parent_node_id,
                dst_id=file_node_id,
                rel_type="CONTAINS",
                evidence=rel_posix,
            )

            if path.suffix == ".py":
                self._index_python_ast(
                    project_id=project.id,
                    file_path=path,
                    rel_posix=rel_posix,
                    file_node_id=file_node_id,
                    is_test=is_test,
                    module_to_rel=module_to_rel,
                )
            indexed_files += 1

        self._project_sqlite_entities(project)
        stats = self.graph.stats()
        source_hash = aggregate_hash.hexdigest()

        sync = (
            self.db.query(GraphSyncState)
            .filter(GraphSyncState.project_id == project.id)
            .one_or_none()
        )
        now = datetime.now(UTC)
        if sync is None:
            sync = GraphSyncState(
                project_id=project.id,
                indexed_revision=1,
                source_hash=source_hash,
                node_count=stats["nodes"],
                edge_count=stats["edges"],
                last_successful_index=now,
                pending_sync_state="synced",
                updated_at=now,
            )
            self.db.add(sync)
        else:
            sync.indexed_revision += 1
            sync.source_hash = source_hash
            sync.node_count = stats["nodes"]
            sync.edge_count = stats["edges"]
            sync.last_successful_index = now
            sync.pending_sync_state = "synced"
            sync.last_error = None
            sync.updated_at = now
            self.db.add(sync)
        self.db.commit()

        return {
            "project_id": project.id,
            "indexed_files": indexed_files,
            "skipped_unchanged": skipped_unchanged,
            "nodes": stats["nodes"],
            "edges": stats["edges"],
            "revision": sync.indexed_revision,
            "source_hash": source_hash,
        }

    def _index_python_ast(
        self,
        *,
        project_id: str,
        file_path: Path,
        rel_posix: str,
        file_node_id: str,
        is_test: bool,
        module_to_rel: dict[str, str],
    ) -> None:
        try:
            tree = ast.parse(file_path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            return

        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                cls_id = f"class:{project_id}:{rel_posix}:{node.name}"
                self.graph.upsert_node(
                    node_id=cls_id,
                    project_id=project_id,
                    node_type="Class",
                    name=node.name,
                    path=rel_posix,
                    metadata={"line": node.lineno},
                )
                self.graph.upsert_edge(
                    src_id=file_node_id,
                    dst_id=cls_id,
                    rel_type="DEFINES",
                    evidence=f"line {node.lineno}",
                    source="python_ast",
                )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_id = f"func:{project_id}:{rel_posix}:{node.name}"
                self.graph.upsert_node(
                    node_id=fn_id,
                    project_id=project_id,
                    node_type="Function",
                    name=node.name,
                    path=rel_posix,
                    metadata={"line": node.lineno},
                )
                self.graph.upsert_edge(
                    src_id=file_node_id,
                    dst_id=fn_id,
                    rel_type="DEFINES",
                    evidence=f"line {node.lineno}",
                    source="python_ast",
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    target_rel = module_to_rel.get(alias.name)
                    if target_rel and target_rel != rel_posix:
                        self._link_import(
                            project_id,
                            file_node_id,
                            target_rel,
                            is_test,
                            f"import {alias.name} (L{node.lineno})",
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                target_rel = module_to_rel.get(node.module)
                if target_rel and target_rel != rel_posix:
                    self._link_import(
                        project_id,
                        file_node_id,
                        target_rel,
                        is_test,
                        f"from {node.module} import ... (L{node.lineno})",
                    )

    def _link_import(
        self,
        project_id: str,
        file_node_id: str,
        target_rel: str,
        is_test: bool,
        evidence: str,
    ) -> None:
        target_id = f"file:{project_id}:{target_rel}"
        if self.graph.get_file_hash(target_id) is None:
            self.graph.upsert_node(
                node_id=target_id,
                project_id=project_id,
                node_type="File",
                name=Path(target_rel).name,
                path=target_rel,
            )
        self.graph.upsert_edge(
            src_id=file_node_id,
            dst_id=target_id,
            rel_type="TESTS" if is_test else "IMPORTS",
            evidence=evidence,
            source="python_ast",
        )

    def _project_sqlite_entities(self, project: Project) -> None:
        for provider in self.db.query(Provider).all():
            self.graph.upsert_node(
                node_id=f"provider:{provider.id}",
                project_id=project.id,
                node_type="Provider",
                name=provider.provider_type,
                metadata={"health": provider.health_status},
            )
        for agent in self.db.query(Agent).all():
            self.graph.upsert_node(
                node_id=f"agent:{agent.id}",
                project_id=project.id,
                node_type="Agent",
                name=agent.logical_role,
            )
        tasks = self.db.query(Task).filter(Task.project_id == project.id).all()
        for task in tasks:
            tid = f"task:{task.id}"
            self.graph.upsert_node(
                node_id=tid,
                project_id=project.id,
                node_type="Task",
                name=task.name,
                metadata={"status": task.status, "role": task.role_required},
            )
            if task.parent_task_id:
                self.graph.upsert_edge(
                    src_id=f"task:{task.parent_task_id}",
                    dst_id=tid,
                    rel_type="DELEGATED_TO",
                    evidence="parent_task_id",
                    source="sqlite",
                )
            if task.assigned_agent_id:
                self.graph.upsert_edge(
                    src_id=tid,
                    dst_id=f"agent:{task.assigned_agent_id}",
                    rel_type="ASSIGNED_TO",
                    evidence="assigned_agent_id",
                    source="sqlite",
                )
            if task.workspace_id:
                ws = self.db.get(Workspace, task.workspace_id)
                if ws is not None:
                    ws_id = f"workspace:{ws.id}"
                    self.graph.upsert_node(
                        node_id=ws_id,
                        project_id=project.id,
                        node_type="Workspace",
                        name=ws.branch_name,
                        path=ws.worktree_path,
                    )
                    self.graph.upsert_edge(
                        src_id=tid,
                        dst_id=ws_id,
                        rel_type="EXECUTED_IN",
                        evidence=ws.branch_name,
                        source="sqlite",
                    )
                    for wp in (ws.file_ownership_json or {}).get("write_paths", []):
                        norm = str(wp).rstrip("/")
                        if norm and norm != ".":
                            fid = f"file:{project.id}:{norm}"
                            self.graph.upsert_node(
                                node_id=fid,
                                project_id=project.id,
                                node_type="File",
                                name=Path(norm).name,
                                path=norm,
                            )
                            self.graph.upsert_edge(
                                src_id=tid,
                                dst_id=fid,
                                rel_type="WRITES",
                                evidence="file_ownership",
                                source="sqlite",
                            )
        for dep in (
            self.db.query(TaskDependency)
            .join(Task, TaskDependency.task_id == Task.id)
            .filter(Task.project_id == project.id)
            .all()
        ):
            self.graph.upsert_edge(
                src_id=f"task:{dep.task_id}",
                dst_id=f"task:{dep.depends_on_task_id}",
                rel_type="DEPENDS_ON",
                evidence=dep.dependency_type,
                source="sqlite",
            )
        for art in self.db.query(Artifact).filter(Artifact.project_id == project.id).all():
            aid = f"artifact:{art.id}"
            self.graph.upsert_node(
                node_id=aid,
                project_id=project.id,
                node_type="Artifact",
                name=art.artifact_type,
                path=art.file_path or "",
            )
            if art.task_id:
                self.graph.upsert_edge(
                    src_id=f"task:{art.task_id}",
                    dst_id=aid,
                    rel_type="PRODUCES",
                    evidence=art.artifact_type,
                    source="sqlite",
                )

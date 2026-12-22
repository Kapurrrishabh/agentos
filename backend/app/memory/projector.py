"""Bring the knowledge graph and the context files up to date with what SQLite records.

Runs after steps, at the start of a session, and on request. Events are taken in order. Each one
only names what changed, and the facts are read again, so running this twice, or after a crash,
gives the same result. If the graph cannot be used, the files are still written from SQLite, and
the events wait for the graph.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.events import (
    CHANGE_CHANGED,
    EVENT_KINDS,
    ISSUE_CHANGED,
    MEMORY_MERGED,
    PLAN_MADE,
    TASK_CHANGED,
)
from app.database.models import (
    GraphSyncState,
    IntegrationProposal,
    MemoryOutbox,
    MemoryProposal,
    Project,
    ProjectIssue,
    Task,
)
from app.memory.context_files import ContextFiles
from app.memory.graph_store import ProjectGraphStore
from app.memory.indexer import ProjectIndexer, source_state, step_of, task_node
from app.observability.logger import log_event
from app.paths import resolve_project_state_dir

MAX_TRIES = 5


class ProjectionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    processed: int = 0
    failed: int = 0
    waiting: int = 0
    files_written: list[str] = Field(default_factory=list)
    limited: str | None = None


def _state_file(project: Project) -> Path:
    return resolve_project_state_dir(project.id, create=True) / "graph" / "indexed-sources"


def code_changed(project: Project) -> bool:
    """Whether the code is not what the graph describes."""
    try:
        indexed = _state_file(project).read_text(encoding="utf-8")
    except OSError:
        return True
    return indexed != source_state(Path(project.root_path).resolve())


@contextmanager
def open_graph(project: Project) -> Iterator[ProjectGraphStore | None]:
    """The project's graph, or ``None`` if it cannot be used now, for example while locked."""
    try:
        graph = ProjectGraphStore(project.root_path, project_id=project.id)
    except Exception as exc:  # Whatever is wrong with it, nothing else may depend on it.
        log_event(
            "graph_not_available",
            level="WARNING",
            component="memory",
            fields={"project_id": project.id, "error": f"{type(exc).__name__}: {exc}"},
        )
        yield None
        return
    try:
        yield graph
    finally:
        graph.close()


class Projector:
    def __init__(self, db: Session, project: Project) -> None:
        self.db = db
        self.project = project

    def waiting(self) -> list[MemoryOutbox]:
        return (
            self.db.query(MemoryOutbox)
            .filter(
                MemoryOutbox.project_id == self.project.id,
                MemoryOutbox.projection_state.in_(("pending", "failed")),
                MemoryOutbox.retry_count < MAX_TRIES,
            )
            .order_by(MemoryOutbox.sequence, MemoryOutbox.created_at)
            .all()
        )

    def run(self, *, index_code: bool | None = None) -> ProjectionReport:
        """Process what is waiting. The code is indexed first if it changed or never was.

        It can change without an event: a person edits, commits, switches a branch or pulls.
        """
        report = ProjectionReport()
        events = self.waiting()
        known = self.db.query(GraphSyncState).filter_by(project_id=self.project.id).count() > 0
        if index_code is None:
            index_code = code_changed(self.project) if known else bool(events)
        with open_graph(self.project) as graph:
            if graph is not None and known and not index_code:
                index_code = graph.stats()["nodes"] == 0  # Its file was lost or replaced.
            if graph is not None and index_code:
                self._index(graph, report)
            touched = set()
            for event in events:
                touched.update(self._project(graph, event, report))
            self.db.commit()
            files = ContextFiles(self.db, self.project)
            if events or index_code or not files.manifest()["files"]:
                report.files_written = files.refresh(graph=graph, task_ids=touched)
                report.limited = files.limited
        return report

    def _index(self, graph: ProjectGraphStore, report: ProjectionReport) -> None:
        try:
            # Taken before, so that a change during the indexing is seen the next time.
            state = source_state(Path(self.project.root_path).resolve())
            ProjectIndexer(self.db, graph).index_project(self.project)
            ContextFiles(self.db, self.project).store.atomic_write(_state_file(self.project), state)
        except Exception as exc:
            self.db.rollback()
            report.limited = f"{type(exc).__name__}: {exc}"

    def _project(
        self, graph: ProjectGraphStore | None, event: MemoryOutbox, report: ProjectionReport
    ) -> set[str]:
        """Handle one event. Returns the tasks it is about."""
        tasks: set[str] = set()
        try:
            if event.event_type not in EVENT_KINDS:
                raise ValueError(f"Unknown memory event: {event.event_type}")
            tasks = self._tasks_of(event)
            if graph is None:
                event.last_error = "graph_store_unavailable"
                report.waiting += 1
                return tasks
            self._to_graph(graph, event, tasks)
        except Exception as exc:
            # Never marked as done: a lost event would leave the memory wrong without a trace.
            event.retry_count += 1
            event.projection_state = "failed"
            event.last_error = f"{type(exc).__name__}: {exc}"[:500]
            report.failed += 1
            return tasks
        event.projection_state = "completed"
        event.processed_at = datetime.now(UTC)
        event.last_error = None
        report.processed += 1
        return tasks

    def _tasks_of(self, event: MemoryOutbox) -> set[str]:
        source = event.source_record_id
        if event.event_type in {TASK_CHANGED, PLAN_MADE}:
            return {source}
        if event.event_type == CHANGE_CHANGED:
            change = self.db.get(IntegrationProposal, source)
            return {change.task_id} if change is not None else set()
        if event.event_type == ISSUE_CHANGED:
            issue = self.db.get(ProjectIssue, source)
            return {issue.task_id} if issue is not None and issue.task_id else set()
        return set()

    def _to_graph(self, graph: ProjectGraphStore, event: MemoryOutbox, tasks: set[str]) -> None:
        for task_id in tasks:
            task = self.db.get(Task, task_id)
            if task is not None:
                self._task_node(graph, task)
        if event.event_type == CHANGE_CHANGED:
            change = self.db.get(IntegrationProposal, event.source_record_id)
            if change is not None:
                self._change(graph, change, event)
        elif event.event_type == ISSUE_CHANGED:
            issue = self.db.get(ProjectIssue, event.source_record_id)
            if issue is not None:
                self._issue(graph, issue, event)
        elif event.event_type == MEMORY_MERGED:
            decision = self.db.get(MemoryProposal, event.source_record_id)
            if decision is not None:
                self._decision(graph, decision, event)

    def _node(
        self, graph: ProjectGraphStore, node_id: str, kind: str, name: str, **facts: object
    ) -> None:
        graph.upsert_node(
            node_id=node_id,
            project_id=self.project.id,
            node_type=kind,
            name=name[:200],
            metadata=facts,
        )

    def _edge(
        self,
        graph: ProjectGraphStore,
        a: str,
        b: str,
        kind: str,
        evidence: str,
        event: MemoryOutbox,
    ) -> None:
        graph.upsert_edge(
            src_id=a,
            dst_id=b,
            rel_type=kind,
            evidence=evidence[:300],
            source=f"event:{event.sequence}",
        )

    def _task_node(self, graph: ProjectGraphStore, task: Task) -> None:
        graph.upsert_node(**task_node(task))
        parent = self.db.get(Task, task.parent_task_id) if task.parent_task_id else None
        if parent is not None:
            graph.upsert_node(**task_node(parent))
            graph.upsert_edge(**step_of(task))

    def _file(self, graph: ProjectGraphStore, name: str) -> str:
        """The node of a file. One that is not indexed yet gets a node without a hash."""
        node = f"file:{self.project.id}:{name}"
        if graph._rows("MATCH (n:Entity {id: $id}) RETURN n.id", {"id": node}):
            return node
        graph.upsert_node(
            node_id=node,
            project_id=self.project.id,
            node_type="File",
            name=Path(name).name,
            path=name,
        )
        return node

    def _change(
        self, graph: ProjectGraphStore, change: IntegrationProposal, event: MemoryOutbox
    ) -> None:
        run = f"verification:{change.id}"
        checks = (change.verification_json or {}).get("checks") or []
        self._node(
            graph,
            run,
            "VerificationRun",
            f"Change {change.id[:8]}: {change.status}",
            status=change.status,
            revision=change.head_commit,
            checks=[f"{c.get('check_type')}: {c.get('status')}" for c in checks],
            fact_kind="observed",
        )
        task = f"task:{change.task_id}"
        self._edge(graph, task, run, "VERIFIED_BY", change.status, event)
        for name in (change.changed_files_json or [])[:100]:
            self._edge(graph, task, self._file(graph, name), "AFFECTS", change.head_commit, event)
        if change.merge_commit:
            commit = f"commit:{self.project.id}:{change.merge_commit}"
            undone = (change.error_message or "").startswith("Taken back in ")
            self._node(
                graph,
                commit,
                "Commit",
                change.merge_commit[:12],
                status="reverted" if undone else "merged",
                target=change.target_branch,
            )
            self._edge(graph, task, commit, "PRODUCES", change.target_branch, event)

    def _issue(self, graph: ProjectGraphStore, issue: ProjectIssue, event: MemoryOutbox) -> None:
        node = f"issue:{issue.id}"
        self._node(
            graph,
            node,
            "Issue",
            issue.title,
            status=issue.state,
            severity=issue.severity,
            fact_kind=issue.fact_kind,
            revision=issue.revision,
            evidence=issue.evidence,
        )
        for name in issue.files_json or []:
            if (Path(self.project.root_path) / name).is_file():
                self._edge(graph, node, self._file(graph, name), "FOUND_IN", issue.source, event)
        if issue.task_id and issue.state == "VERIFIED":
            self._edge(
                graph, f"task:{issue.task_id}", node, "FIXES", issue.evidence or "verified", event
            )

    def _decision(
        self, graph: ProjectGraphStore, decision: MemoryProposal, event: MemoryOutbox
    ) -> None:
        node = f"decision:{decision.id}"
        self._node(
            graph,
            node,
            "Decision",
            " ".join(decision.proposed_content.split()),
            status="accepted",
            fact_kind=decision.confidence.lower(),
            file=decision.target_file,
        )
        if decision.task_id and self.db.get(Task, decision.task_id) is not None:
            task = self.db.get(Task, decision.task_id)
            assert task is not None
            self._task_node(graph, task)
            self._edge(graph, f"task:{task.id}", node, "DECIDED_BY", decision.evidence, event)


def update_memory(db: Session, project: Project) -> ProjectionReport:
    """Run the projector where a failure must not disturb the work that was just done."""
    try:
        return Projector(db, project).run()
    except Exception as exc:
        db.rollback()
        log_event(
            "memory_not_updated",
            level="WARNING",
            component="memory",
            fields={"project_id": project.id, "error": f"{type(exc).__name__}: {exc}"},
        )
        return ProjectionReport(limited=str(exc))

"""Choose what one worker needs to know about the project for one step, and record the choice.

Every worker of a project draws on the same revision of the shared context, but gets only the
parts for its role: related code from the graph, open issues and decisions about its files, and
the state of the checks. The parts are data. What was given, its hashes and what was left out is
kept in ``context_records``, so that it can be measured and explained later.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.events import context_revision
from app.database.models import (
    ContextRecord,
    MemoryProposal,
    Project,
    ProjectIssue,
    Task,
)
from app.inference.free_models import is_api_senior
from app.memory.context_files import YOURS, ContextFiles
from app.memory.graph_store import ProjectGraphStore
from app.memory.issues import UNSOLVED
from app.memory.markdown_store import sha256_text
from app.memory.projector import code_changed, open_graph
from app.orchestration.contract import contract_of

DEFAULT_BUDGET = 6000
# Which shared files a role may need. The first ones are the most important.
_FILES_FOR = {
    "architecture": ("PROJECT_OVERVIEW.md", "ARCHITECTURE_MAP.md", "DECISIONS.md"),
    "code_review": ("DECISIONS.md", "VERIFICATION_STATUS.md"),
    "simple_research": ("PROJECT_OVERVIEW.md", "DECISIONS.md"),
    "code_explanation": ("PROJECT_OVERVIEW.md",),
    "general_reasoning": ("PROJECT_OVERVIEW.md",),
    "test_generation": ("VERIFICATION_STATUS.md",),
    "verification": ("VERIFICATION_STATUS.md",),
    "code_generation": ("DECISIONS.md",),
    "documentation": ("PROJECT_OVERVIEW.md", "DECISIONS.md"),
}
# Files that say nothing yet, so that a new project costs no tokens.
_EMPTY = ("None recorded.", "No agent has worked here yet.")


class ContextPacket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = ""
    revision: int = 0
    sources: list[dict[str, object]] = Field(default_factory=list)
    omitted: list[str] = Field(default_factory=list)
    graph_facts: int = 0
    state: str = "current"
    unchanged: bool = False


class PacketBuilder:
    def __init__(self, db: Session, project: Project) -> None:
        self.db = db
        self.project = project
        self.files = ContextFiles(db, project)

    def build(
        self,
        task: Task,
        *,
        worker: str,
        relevant_files: list[str],
        budget: int = DEFAULT_BUDGET,
        known_checksum: str | None = None,
    ) -> ContextPacket:
        """Assemble the packet for ``task`` within ``budget`` characters.

        ``known_checksum`` is what the same session was given before. If nothing changed since,
        it is told so in one line instead of getting everything again.
        """
        started = time.monotonic()
        kind = contract_of(task).task_type
        packet = ContextPacket(revision=context_revision(self.db, self.project.id))
        parts: list[str] = []
        left = budget

        def add(title: str, text: str, reason: str, *, must: bool = False) -> None:
            nonlocal left
            text = text.strip()
            if not text:
                return
            block = f"### {title}\n{text}"
            if len(block) > left and not must:
                whole_lines = block[: max(0, left)].rsplit("\n", 1)[0]
                if len(whole_lines) < 200:
                    packet.omitted.append(title)
                    return
                block = whole_lines + "\n[shortened]"
                packet.omitted.append(f"{title} (part)")
            left -= len(block)
            parts.append(block)
            packet.sources.append(
                {
                    "name": title,
                    "hash": sha256_text(text)[:16],
                    "bytes": len(block.encode()),
                    "reason": reason,
                }
            )

        # Never cut: what is known to be wrong here, and decisions that limit the work.
        # An API model at senior level is hosted on a free plan, too.
        hosted = worker == "inference" or is_api_senior(worker)
        issues = self._issues(task, relevant_files, for_free=hosted)
        add("Open issues", issues, "about these files", must=True)
        if worker == "inference" and task.role_required != "maker":
            from app.services.photos import about_photos  # That one needs this package, too.

            # Parts of a text get this with their rules, and a senior in its prompt.
            photos = about_photos(self.db, task)
            add("Photos of the person", photos, "named in the request", must=True)
        facts = self._graph_facts(relevant_files, packet)
        add("Related code", facts, "from the knowledge graph")
        add("Decisions", self._decisions(relevant_files), "accepted for this project")
        for name in _FILES_FOR.get(kind, ()):
            if name == "DECISIONS.md":
                continue  # Already chosen by relevance above.
            found = self.files.read(name)
            if found is None:
                packet.omitted.append(f"{name} (missing or edited)")
                continue
            if not any(mark in found[0] for mark in _EMPTY):
                body = found[0].split("\n", 1)[-1]
                notes = "\n".join(part.strip() for part in YOURS.findall(body)).strip()
                body = YOURS.sub("", body).replace("## Yours", "").strip()
                if notes:
                    body += f"\n\nNotes of the person:\n{notes}"
                add(name, body, f"for {kind}")
        packet.text = "\n\n".join(parts)
        checksum = sha256_text(packet.text)
        if known_checksum is not None and known_checksum == checksum and packet.text:
            packet.unchanged = True
            packet.text = f"The project context is unchanged since revision {packet.revision}."
        self._record(task, worker, packet, checksum, relevant_files, started)
        return packet

    def _issues(self, task: Task, files: list[str], *, for_free: bool = False) -> str:
        rows = (
            self.db.query(ProjectIssue)
            .filter(ProjectIssue.project_id == self.project.id, ProjectIssue.state.in_(UNSOLVED))
            .order_by(ProjectIssue.created_at)
            .all()
        )
        about = [
            row for row in rows if row.task_id == task.id or set(row.files_json or []) & set(files)
        ]
        order = {"high": 0, "medium": 1, "low": 2}
        about.sort(key=lambda row: order.get(row.severity, 3))
        if for_free and about:
            # What a person or a senior found wrong can repeat what stands in a private file.
            from app.services.private_files import PrivateFiles

            private = PrivateFiles.of(self.db, task, Path(self.project.root_path))
            about = [row for row in about if private.in_remark(row.title) is None]
        return "\n".join(
            f"- [{row.severity}, {row.state}] {' '.join(row.title.split())} "
            f"({', '.join(row.files_json or []) or 'no file'})"
            for row in about[:20]
        )

    def _decisions(self, files: list[str]) -> str:
        rows = (
            self.db.query(MemoryProposal)
            .filter(MemoryProposal.project_id == self.project.id, MemoryProposal.status == "merged")
            .order_by(MemoryProposal.resolved_at.desc())
            .limit(50)
            .all()
        )
        names = {name.rsplit("/", 1)[-1] for name in files} | set(files)
        # Decisions that name one of the files come first, then the newest.
        rows.sort(key=lambda row: not any(name in row.proposed_content for name in names))
        return "\n".join(f"- {' '.join(row.proposed_content.split())[:400]}" for row in rows[:8])

    def _graph_facts(self, files: list[str], packet: ContextPacket) -> str:
        if not files:
            return ""
        if code_changed(self.project):
            # Old facts would look like current ones. The worker reads the files instead.
            packet.state = "limited"
            packet.omitted.append("Related code (changed since it was read)")
            return ""
        lines: list[str] = []
        with open_graph(self.project) as graph:
            if graph is None:
                packet.state = "limited"
                packet.omitted.append("Related code (graph not available)")
                return ""
            try:
                lines = self._read_graph(graph, files)
            except Exception:  # The source files are given anyway, so the step can go on.
                packet.state = "limited"
                packet.omitted.append("Related code (graph could not be read)")
        packet.graph_facts = len(lines)
        return "\n".join(lines)

    def _read_graph(self, graph: ProjectGraphStore, files: list[str]) -> list[str]:
        pid = self.project.id
        defined: dict[str, list[str]] = {}
        for item in graph.definitions(pid, files):
            defined.setdefault(item["path"], []).append(f"{item['name']} (line {item['line']})")
        lookups: list[tuple[str, Callable[[str], list[dict[str, str]]]]] = [
            ("is used by", lambda name: graph.query_importers(pid, name)),
            ("is tested by", lambda name: graph.query_tests_for_module(pid, name)),
        ]
        lines = []
        for name in files[:6]:
            if name in defined:
                lines.append(f"- {name} defines {', '.join(defined[name][:12])}")
            for words, look_up in lookups:
                paths = sorted({row["path"] for row in look_up(name)})
                if paths:
                    lines.append(f"- {name} {words} {', '.join(paths[:8])}")
        # What was done to these files before, and what was found in them.
        for name in files[:6]:
            node = f"file:{pid}:{name}"
            kinds = ("AFFECTS", "FOUND_IN", "FIXES", "DECIDED_BY")
            for item in graph.query_neighborhood(pid, node, hops=1, limit=6, rel_types=kinds):
                if item["node_type"] == "Task":
                    lines.append(f"- {name} was changed by: {item['name'].split('] ')[-1]}")
        return list(dict.fromkeys(lines))

    def _record(
        self,
        task: Task,
        worker: str,
        packet: ContextPacket,
        checksum: str,
        relevant_files: list[str],
        started: float,
    ) -> None:
        earlier = (
            self.db.query(ContextRecord)
            .filter_by(task_id=task.id)
            .order_by(ContextRecord.created_at.desc())
            .first()
        )
        sources = [{"name": "packet", "hash": checksum}, *packet.sources]
        hit = earlier is not None and (earlier.sources_json or [{}])[0].get("hash") == checksum
        size = len(packet.text.encode())
        self.db.add(
            ContextRecord(
                project_id=self.project.id,
                task_id=task.id,
                worker=worker,
                context_revision=packet.revision,
                sources_json=sources,
                omitted_json=packet.omitted,
                bytes_loaded=size,
                estimated_tokens=(size * 11 + 9) // 10,
                full_context_tokens=self._full_context(relevant_files),
                graph_facts=packet.graph_facts,
                cache_hit=hit,
                milliseconds=int((time.monotonic() - started) * 1000),
                state=packet.state,
            )
        )
        self.db.commit()

    def _full_context(self, _relevant: list[str]) -> int:
        """Estimated size of all shared files together: what a worker would read without this."""
        files: dict[str, dict[str, object]] = self.files.manifest()["files"]  # type: ignore[assignment]
        size = sum(int(str(entry.get("bytes") or 0)) for entry in files.values())
        return (size * 11 + 9) // 10


def packet_checksum(db: Session, task: Task) -> str | None:
    """The checksum of the last packet for ``task``, to tell a resumed session what is new."""
    row = (
        db.query(ContextRecord)
        .filter_by(task_id=task.id)
        .order_by(ContextRecord.created_at.desc())
        .first()
    )
    return str((row.sources_json or [{}])[0].get("hash")) if row is not None else None

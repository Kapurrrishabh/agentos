# ruff: noqa: F811 - fixtures of other test files are used by name
"""Shared project memory: events, graph, context files and packets (sections 7.1 to 7.7)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import app.cli as cli
from app.database.events import MEMORY_MERGED, context_revision, make_event
from app.database.models import (
    ContextRecord,
    IntegrationProposal,
    MemoryOutbox,
    Project,
    ProjectIssue,
    Task,
)
from app.memory.context_files import FILES, YOURS_END, YOURS_START, ContextFiles
from app.memory.packet import PacketBuilder
from app.memory.projector import Projector, open_graph, update_memory
from app.services.project_service import ensure_project
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_ordinary_projects import EDIT, last_proposal
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

ASK = "Fix the crash in subtraction in calc.py"
FINDING = "FINDING: high | src/calc.py | sub ignores negative numbers\nSECURITY: none"


@pytest.fixture
def project(repo: Path, production_db: Session) -> Project:
    (repo / "src" / "app.py").write_text("from calc import add\n\n\ndef main():\n    add(1, 2)\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    0\n"
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "more")
    return ensure_project(production_db, repo)


def merged(term: Terminal, db: Session) -> IntegrationProposal:
    short = last_proposal(db)
    term.type(f"/approve {short} --accept-unverified --yes")
    out = term.type(f"/apply {short} --allow-protected --yes")
    assert "Merged into main" in out, out
    db.expire_all()
    return db.query(IntegrationProposal).order_by(IntegrationProposal.created_at.desc()).first()


def work(repo: Path, agents: Path, db: Session, *turns: dict, ask: str = ASK) -> Terminal:
    install_fake_agent(agents, "copilot", list(turns))
    term = Terminal(db, repo)
    term.type(ask)
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --scope src/")
    return term


# -- events --------------------------------------------------------------------------------------


def test_events_are_numbered_and_written_with_the_work(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    merged(work(repo, agents, production_db, EDIT), production_db)
    events = production_db.query(MemoryOutbox).order_by(MemoryOutbox.sequence).all()
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    states = [(event.event_type, (event.payload_json or {}).get("state")) for event in events]
    assert states[0][0] == "plan_made"
    assert ("change_changed", "MERGED") in states and ("task_changed", "COMPLETED") in states
    assert context_revision(production_db, project.id) == len(events)
    # An event that is rolled back with its work leaves no trace.
    task = production_db.query(Task).filter(Task.role_required != "objective").first()
    task.status, before = "FAILED", len(events)
    production_db.flush()
    production_db.rollback()
    assert production_db.query(MemoryOutbox).count() == before


def test_the_same_fact_cannot_be_written_twice(project: Project, production_db: Session) -> None:
    for _ in range(2):
        production_db.add(make_event(project.id, MEMORY_MERGED, "x", "1", "memory:1"))
    with pytest.raises(IntegrityError):
        production_db.commit()
    production_db.rollback()
    with pytest.raises(ValueError, match="Unknown memory event"):
        make_event(project.id, "surprise", "x", "1", "k")


def test_processing_again_or_after_a_crash_changes_nothing(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    merged(work(repo, agents, production_db, EDIT), production_db)
    update_memory(production_db, project)

    def facts() -> tuple[object, ...]:
        with open_graph(project) as graph:
            assert graph is not None
            nodes = graph._rows(
                "MATCH (n:Entity) RETURN n.id, n.name, n.metadata_json ORDER BY n.id"
            )
            edges = graph._rows(
                "MATCH (a:Entity)-[r:Relation]->(b:Entity) "
                "RETURN a.id, r.rel_type, b.id ORDER BY a.id, r.rel_type, b.id"
            )
        files = ContextFiles(production_db, project)
        return nodes, edges, {name: files.read(name) for name in FILES}

    first = facts()
    assert update_memory(production_db, project).processed == 0
    # As if the process had died before it could write down that it was done.
    for event in production_db.query(MemoryOutbox):
        event.projection_state = "pending"
    production_db.commit()
    again = update_memory(production_db, project)
    assert again.processed > 0 and again.failed == 0 and again.files_written == []
    assert facts() == first


def test_an_unknown_event_is_reported_and_never_lost(
    project: Project, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = make_event(project.id, MEMORY_MERGED, "x", "1", "k")
    event.event_type = "from_a_newer_version"
    production_db.add(event)
    production_db.commit()
    report = update_memory(production_db, project)
    production_db.refresh(event)
    assert report.failed == 1 and event.projection_state == "failed"
    assert "Unknown memory event" in event.last_error
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.chdir(project.root_path)
    assert "from_a_newer_version failed" in CliRunner().invoke(cli.app, ["memory", "status"]).output


# -- graph ---------------------------------------------------------------------------------------


def test_the_graph_knows_what_a_change_touched(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    proposal = merged(work(repo, agents, production_db, EDIT), production_db)
    update_memory(production_db, project)
    with open_graph(project) as graph:
        node = f"file:{project.id}:src/calc.py"
        near = graph.query_neighborhood(project.id, node, hops=1, rel_types=["AFFECTS"])
        assert [item["id"] for item in near] == [f"task:{proposal.task_id}"]
        task = graph.query_neighborhood(project.id, f"task:{proposal.task_id}", hops=1)
        kinds = {item["node_type"] for item in task}
        assert {"Requirement", "VerificationRun", "Commit", "File"} <= kinds
        # The index is up to date with the merged code.
        names = {item["name"] for item in graph.definitions(project.id, ["src/calc.py"])}
        assert names == {"add", "sub"}


def test_graph_queries_stay_in_the_project(project: Project, production_db: Session) -> None:
    from app.memory.indexer import ProjectIndexer

    with open_graph(project) as graph:
        ProjectIndexer(production_db, graph).index_project(project)
        # Rows of another project in the same file, which must never happen, stay invisible.
        for name in ("a", "b"):
            graph.upsert_node(
                node_id=f"foreign:{name}", project_id="other", node_type="File", name=name,
                path="src/calc.py" if name == "a" else "secret.py",
            )  # fmt: skip
        graph.upsert_edge(src_id="foreign:b", dst_id="foreign:a", rel_type="IMPORTS")
        graph.upsert_edge(
            src_id="foreign:b", dst_id=f"file:{project.id}:src/calc.py", rel_type="TESTS"
        )
        importers = {row["path"] for row in graph.query_importers(project.id, "src/calc.py")}
        tests = {row["path"] for row in graph.query_tests_for_module(project.id, "src/calc.py")}
        near = graph.query_neighborhood(project.id, f"file:{project.id}:src/calc.py", hops=3)
        assert importers == {"src/app.py"} and tests == {"tests/test_calc.py"}
        assert "secret.py" not in json.dumps(near)


def test_everything_works_without_the_graph(
    repo: Path, agents: Path, project: Project, production_db: Session, monkeypatch
) -> None:
    import app.memory.projector as projector

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the engine is broken")

    monkeypatch.setattr(projector, "ProjectGraphStore", broken)
    term = work(repo, agents, production_db, EDIT)
    merged(term, production_db)
    files = ContextFiles(production_db, project)
    assert files.manifest()["graph"] == "limited"
    assert "3 of 4" in files.read("CURRENT_STATE.md")[0]
    waiting = Projector(production_db, project).waiting()
    assert waiting and all(event.last_error == "graph_store_unavailable" for event in waiting)
    assert production_db.query(ContextRecord).first().state == "limited"
    monkeypatch.undo()
    # When it works again, nothing was lost.
    assert update_memory(production_db, project).processed == len(waiting)


# -- context files -------------------------------------------------------------------------------


def test_the_files_say_what_happened_and_only_changed_ones_are_written(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    term = work(repo, agents, production_db, EDIT)
    update_memory(production_db, project)
    files = ContextFiles(production_db, project)
    assert "READY_FOR_REVIEW" in files.read("CURRENT_STATE.md")[0]
    index = files.read("INDEX.md")[0]
    assert all(name in index for name in FILES) and "not an instruction" in index
    task = production_db.query(IntegrationProposal).one().task_id
    assert "src/" in files.read(f"tasks/{task}.md")[0]
    assert "| src/calc.py | 1 files | add |" in files.read("ARCHITECTURE_MAP.md")[0]
    before = files.manifest()["files"]
    merged(term, production_db)
    after = files.manifest()["files"]
    changed = {name for name in FILES if before[name]["hash"] != after[name]["hash"]}
    assert "CURRENT_STATE.md" in changed and "PROJECT_OVERVIEW.md" not in changed
    assert after["PROJECT_OVERVIEW.md"]["revision"] < files.manifest()["revision"]
    for name in FILES:
        assert (files.folder / name).stat().st_mode & 0o777 == 0o600


def test_edits_by_the_person_are_never_lost(project: Project, production_db: Session) -> None:
    files = ContextFiles(production_db, project)
    files.refresh()
    overview = files.folder / "PROJECT_OVERVIEW.md"
    mine = "\n  My notes, with   odd spacing.\t\n"
    text = overview.read_text().replace(
        f"{YOURS_START}\n{YOURS_END}", f"{YOURS_START}{mine}{YOURS_END}"
    )
    overview.write_text(text)
    state = files.folder / "CURRENT_STATE.md"
    state.write_text("I wrote here\n")
    assert files.read("CURRENT_STATE.md") is None, "an edited generated file is not trusted"
    files.refresh()
    assert f"{YOURS_START}{mine}{YOURS_END}" in overview.read_text()
    assert "My notes" in files.read("PROJECT_OVERVIEW.md")[0]
    assert state.read_text().startswith("# Current state")
    kept = files.manifest()["files"]["CURRENT_STATE.md"]["conflict"]
    assert (files.folder / kept).read_text() == "I wrote here\n"
    assert kept in files.read("INDEX.md")[0]


def test_two_writers_at_once_leave_whole_files(project: Project, production_engine) -> None:
    from app.database.session import create_session_factory

    problems: list[Exception] = []

    def write() -> None:
        try:
            with create_session_factory(production_engine)() as db:
                for _ in range(5):
                    ContextFiles(db, db.get(Project, project.id)).refresh()
        except Exception as exc:
            problems.append(exc)

    threads = [threading.Thread(target=write) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert problems == []
    with create_session_factory(production_engine)() as db:
        files = ContextFiles(db, db.get(Project, project.id))
        assert all(files.read(name) is not None for name in [*FILES, "INDEX.md"])


def test_sharing_is_off_until_asked_for_and_never_dirties_the_project(
    repo: Path, agents: Path, project: Project, production_db: Session, monkeypatch
) -> None:
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.chdir(repo)
    (repo / "AGENTS.md").write_text("mine\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "agents")
    update_memory(production_db, project)
    assert not (repo / ".agentos").exists()
    assert CliRunner().invoke(cli.app, ["memory", "share", "on"]).exit_code == 0
    copy = repo / ".agentos" / "context" / "INDEX.md"
    assert copy.is_file() and git(repo, "status", "--porcelain") == ""
    merged(work(repo, agents, production_db, EDIT), production_db)
    assert "3 of 4" in (copy.parent / "CURRENT_STATE.md").read_text()
    assert git(repo, "status", "--porcelain") == "" and (repo / "AGENTS.md").read_text() == "mine\n"
    CliRunner().invoke(cli.app, ["memory", "share", "off"])
    copy.write_text("old\n")
    update_memory(production_db, project)
    assert copy.read_text() == "old\n"


def test_no_secret_reaches_the_files_or_the_graph(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    key = "ghp_" + "1234567890abcdefghijklmnopqrstuvwxyz"
    term = work(repo, agents, production_db, EDIT)
    term.type(f"/deny {last_proposal(production_db)} the token {key} is wrong")
    update_memory(production_db, project)
    folder = ContextFiles(production_db, project).folder.parent
    for path in folder.rglob("*"):
        if path.is_file():
            assert key.encode() not in path.read_bytes(), path


# -- issues --------------------------------------------------------------------------------------


def test_a_finding_is_followed_until_its_fix_is_proven(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    better = {"write": {"src/calc.py": FIXED + "\n\n# negative numbers too\n"}}
    good = {"say": "Fine now.\nFINDING: none\nSECURITY: none"}
    turns = [{"say": "Plan."}, EDIT, {"say": f"One problem.\n{FINDING}"}, better, good]
    log = install_fake_agent(agents, "copilot", turns)
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function to calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    term.type("/run copilot")
    production_db.expire_all()
    issue = production_db.query(ProjectIssue).filter_by(source="code_reviewer").one()
    assert (issue.state, issue.severity, issue.files_json) == ("OPEN", "high", ["src/calc.py"])
    update_memory(production_db, project)
    files = ContextFiles(production_db, project)
    assert "sub ignores negative numbers" in files.read("FIXES_TO_PERFORM.md")[0]

    term.type(f"/deny {last_proposal(production_db)} see the review")
    task = term.task("impl")
    term.type(f"/resume {task.id[:8]}")
    production_db.expire_all()
    assert issue.state == "IN_PROGRESS"
    term.type(f"/run copilot {task.id[:8]}")
    prompt = read_log(log, "prompt")[-1]
    assert "Open issues" in prompt and "sub ignores negative numbers" in prompt
    production_db.expire_all()
    assert issue.state == "FIXED_PENDING_VERIFICATION", "nobody has looked at it yet"
    review = production_db.query(Task).filter_by(role_required="code_reviewer").first()
    term.type(f"/run --senior {review.id[:8]}")
    production_db.expire_all()
    assert issue.state == "VERIFIED" and "does not find it any more" in issue.evidence
    said = production_db.query(ProjectIssue).filter_by(source="person").one()
    assert said.state == "FIXED_PENDING_VERIFICATION"
    merged(term, production_db)
    production_db.expire_all()
    assert said.state == "VERIFIED"


def test_a_failing_check_is_an_issue_until_it_passes(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    from app.memory.issues import issues_from_checks

    work(repo, agents, production_db, EDIT)
    proposal = production_db.query(IntegrationProposal).one()
    for status, expected in (("FAILED", "OPEN"), ("PASSED", "VERIFIED"), ("FAILED", "REOPENED")):
        check = {"check_type": "test", "command": "pytest", "status": status}
        proposal.verification_json = {"checks": [check]}
        issues_from_checks(production_db, proposal)
        production_db.commit()
        assert production_db.query(ProjectIssue).one().state == expected


# -- packets -------------------------------------------------------------------------------------


def test_workers_share_a_revision_but_get_what_their_role_needs(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    merged(work(repo, agents, production_db, EDIT), production_db)
    decision = "Always keep calc.py free of dependencies."
    runner = CliRunner()
    from app.memory.coordinator import MemoryCoordinator, MemoryUpdateProposalInput
    from app.memory.markdown_store import MarkdownMemoryStore

    store = MarkdownMemoryStore(repo, project_id=project.id)
    store.initialize()
    target = ".agentos/memory/DECISIONS.md"
    row = MemoryCoordinator(production_db).submit_proposal(
        MemoryUpdateProposalInput(
            project_id=project.id, target_file=target, proposed_content=decision,
            expected_hash=store.read_with_hash(target)[1],
        )
    )  # fmt: skip
    MemoryCoordinator(production_db).merge_proposal(row.id)
    update_memory(production_db, project)
    tasks = {
        role: Task(project_id=project.id, name=role, description="calc.py", role_required=role)
        for role in ("senior_architect", "test_engineer", "code_analysis_worker")
    }
    production_db.add_all(tasks.values())
    production_db.commit()
    builder = PacketBuilder(production_db, project)
    packets = {
        role: builder.build(task, worker=role, relevant_files=["src/calc.py"])
        for role, task in tasks.items()
    }
    assert len({packet.revision for packet in packets.values()}) == 1
    names = {role: {str(s["name"]) for s in p.sources} for role, p in packets.items()}
    assert "ARCHITECTURE_MAP.md" in names["senior_architect"]
    assert "ARCHITECTURE_MAP.md" not in names["test_engineer"]
    assert "VERIFICATION_STATUS.md" in names["test_engineer"]
    assert "VERIFICATION_STATUS.md" not in names["code_analysis_worker"]
    for packet in packets.values():
        assert "is used by src/app.py" in packet.text and decision in packet.text
        assert "is tested by tests/test_calc.py" in packet.text
        assert "SESSION_HANDOFF" not in packet.text
    records = production_db.query(ContextRecord).order_by(ContextRecord.created_at.desc()).limit(3)
    for record in records:
        assert record.estimated_tokens < record.full_context_tokens and record.graph_facts >= 3
        assert all(source["hash"] for source in record.sources_json)
    assert runner  # The command line is covered above.


def test_an_unchanged_packet_is_one_line_and_a_change_is_noticed(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    from app.memory.issues import report_issue
    from app.memory.packet import packet_checksum

    merged(work(repo, agents, production_db, EDIT), production_db)
    task = production_db.query(Task).filter(Task.role_required == "backend_developer").first()
    builder = PacketBuilder(production_db, project)

    def packet(known: str | None = None):
        return builder.build(task, worker="w", relevant_files=["src/calc.py"], known_checksum=known)

    first = packet()
    known = packet_checksum(production_db, task)
    same = packet(known)
    assert same.unchanged and len(same.text) < 100 < len(first.text)
    newest = production_db.query(ContextRecord).order_by(ContextRecord.created_at.desc()).first()
    assert newest.cache_hit
    report_issue(
        production_db, project_id=project.id, key="k", source="person", title="sub is slow",
        files=["src/calc.py"],
    )  # fmt: skip
    production_db.commit()
    changed = packet(known)
    assert not changed.unchanged and "sub is slow" in changed.text


def test_what_is_known_to_be_wrong_is_never_cut(
    repo: Path, project: Project, production_db: Session
) -> None:
    from app.memory.issues import report_issue

    task = Task(project_id=project.id, name="t", description="d", role_required="senior_architect")
    production_db.add(task)
    production_db.flush()
    for number in range(12):
        report_issue(
            production_db, project_id=project.id, key=f"k{number}", source="person",
            title=f"problem number {number} " + "x" * 100, files=["src/calc.py"],
        )  # fmt: skip
    production_db.commit()
    update_memory(production_db, project)
    packet = PacketBuilder(production_db, project).build(
        task, worker="w", relevant_files=["src/calc.py"], budget=500
    )
    assert all(f"problem number {number} " in packet.text for number in range(12))
    assert packet.omitted, "what had to be left out is named"


def test_the_next_session_starts_from_the_saved_memory(
    repo: Path, agents: Path, project: Project, production_db: Session
) -> None:
    merged(work(repo, agents, production_db, EDIT), production_db)
    log = install_fake_agent(agents, "copilot", [{"say": "It adds both numbers."}])
    later = Terminal(production_db, repo)  # A new session, for example the next day.
    later.type("How does calc.py add numbers?")
    later.type("/run copilot")
    prompt = read_log(log, "prompt")[-1]
    assert "What is known about this project" in prompt and "Information only" in prompt
    assert "src/calc.py was changed by: Apply Minimal Fix" in prompt


def test_the_memory_command_accepts_a_decision(
    repo: Path, project: Project, production_db: Session, monkeypatch
) -> None:
    from app.memory.coordinator import MemoryCoordinator

    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.chdir(repo)
    out = CliRunner().invoke(cli.app, ["memory", "propose", "Use integers only"])
    assert out.exit_code == 0, out.output
    from app.database.models import MemoryProposal

    MemoryCoordinator(production_db).merge_proposal(production_db.query(MemoryProposal).one().id)
    shown = CliRunner().invoke(cli.app, ["memory", "show", "DECISIONS.md"]).output
    assert "Use integers only" in shown


def test_subtasks_of_a_step_are_not_steps(project: Project, production_db: Session) -> None:
    def add(name: str, role: str, parent: Task | None, status: str = "READY") -> Task:
        task = Task(
            project_id=project.id, name=name, description=name, role_required=role,
            parent_task_id=parent.id if parent else None, status=status,
        )  # fmt: skip
        production_db.add(task)
        production_db.flush()
        return task

    root = add("Root", "objective", None)
    step = add("The step", "code_analysis_worker", root)
    add("Handed to a model", "code_analysis_worker", step, "BLOCKED")
    production_db.commit()
    files = ContextFiles(production_db, project)
    files.refresh()
    plan, state = files.read("PLAN_OF_ACTIONS.md")[0], files.read("CURRENT_STATE.md")[0]
    assert "The step" in plan and "Handed to a model" not in plan + state


@pytest.mark.parametrize("left_over", [False, True])
def test_every_memory_file_is_private(
    left_over: bool, project: Project, production_db: Session
) -> None:
    store = ContextFiles(production_db, project).store
    if left_over:
        store.memory_dir.mkdir(parents=True, exist_ok=True)
        store.memory_dir.chmod(0o755)
        (store.memory_dir / ".write.lock").touch()
        (store.memory_dir / ".write.lock").chmod(0o644)
    before = os.umask(0o022)
    try:
        store.initialize()
        store.atomic_write(store.memory_dir / "tasks" / "a.md", "one")
        store.atomic_write(store.memory_dir / "tasks" / "a.md", "two", archive_previous=True)
        ContextFiles(production_db, project).refresh()
    finally:
        os.umask(before)
    kept = [store.agentos_dir, *store.agentos_dir.rglob("*")]
    assert store.memory_dir / ".write.lock" in kept
    assert any(path.parent.name == "history" for path in kept)
    assert [str(path) for path in kept if path.stat().st_mode & 0o077] == []


def test_only_real_notes_of_the_person_reach_a_worker(
    project: Project, production_db: Session
) -> None:
    task = Task(
        project_id=project.id, name="Explain", description="Explain calc", status="READY",
        role_required="code_analysis_worker",
    )  # fmt: skip
    production_db.add(task)
    production_db.commit()
    update_memory(production_db, project)
    builder = PacketBuilder(production_db, project)
    text = builder.build(task, worker="w", relevant_files=["src/calc.py"]).text
    assert "Notes of the person" not in text and "yours:" not in text, text
    overview = builder.files.folder / "PROJECT_OVERVIEW.md"
    written = overview.read_text().replace(YOURS_START, f"{YOURS_START}\nUse Decimal for money.")
    overview.write_text(written)
    text = builder.build(task, worker="w", relevant_files=["src/calc.py"]).text
    assert text.count("Use Decimal for money.") == 1 and "yours:" not in text

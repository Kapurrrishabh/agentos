"""Sub-Milestone 4C tests: 8 built-in workflows, custom approval save, and ChiefOrchestrator."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Task, TaskDependency
from app.workforce import (
    ChiefOrchestrator,
    PermissionMode,
    WorkflowEngine,
    WorkforceRole,
)


def _make_session(tmp_path: Path):
    eng = create_engine(f"sqlite:///{tmp_path / 'orch.db'}")
    Base.metadata.create_all(eng)
    return eng, sessionmaker(bind=eng)()


def test_builtin_workflows_custom_approval_save_and_reload(tmp_path: Path) -> None:
    eng, session = _make_session(tmp_path)
    engine = WorkflowEngine(session, project_root=tmp_path)
    builtins = engine.list_workflows()
    assert len(builtins) == 15  # Eleven for program code, four for anything else.
    ids = {w.id for w in builtins}
    assert {
        "feature_development",
        "bug_investigation_repair",
        "architecture_research_design",
        "large_refactoring",
        "test_generation_coverage",
        "security_review",
        "documentation_generation",
        "release_preparation",
    }.issubset(ids)

    proposal = engine.propose_custom_workflow("Audit API rate limits and add alerts")
    assert proposal.custom is True
    with pytest.raises(PermissionError):
        engine.save_custom_workflow(proposal, approved=False)

    saved = engine.save_custom_workflow(proposal, approved=True)
    assert saved is not None and saved.exists()

    # Reloaded engine discovers saved custom workflow.
    reloaded = WorkflowEngine(session, project_root=tmp_path)
    assert reloaded.get_workflow(proposal.id) is not None
    session.close()
    eng.dispose()


def test_chief_orchestrator_plan_dag_and_workflow_lifecycle(tmp_path: Path) -> None:
    eng, session = _make_session(tmp_path)
    orch = ChiefOrchestrator(
        session,
        project_root=tmp_path,
        permission_mode=PermissionMode.ASK,
    )
    summary = orch.plan_objective(
        "Build an authentication service with JWT, refresh-token rotation, tests and API docs."
    )
    # Building authentication is security work even though it is phrased as a feature.
    assert summary.workflow_id == "security_remediation"
    assert summary.requires_approval_before_apply is True
    assert summary.context_package.checksum
    assert len(summary.task_ids) == 4
    # Four steps under one objective task that is never executed itself.
    assert session.query(Task).count() == 5
    assert session.query(TaskDependency).count() == 3

    # Cancel workflow transitions pending tasks cleanly.
    cancelled = orch.workflows.cancel_workflow(summary.task_ids)
    assert cancelled == 4

    # Ensure summarize_workspace reflects real persisted counts.
    stats = orch.summarize_workspace(summary.project_id)
    assert stats["active_workers"] == 0
    assert stats["workflows_available"] == 15

    # Worker creation attaches real DB session and respects role tier.
    w = orch.workforce.create_worker(
        project_id=summary.project_id,
        role=WorkforceRole.RESEARCH_ANALYST,
        provider_type="ollama",
        model_id="gemma3:1b",
    )
    assert w.tier == "inference_worker"
    assert orch.summarize_workspace(summary.project_id)["total_workers"] == 1
    session.close()
    eng.dispose()


def test_select_workflow_id_routes_add_verb_to_feature_development() -> None:
    from app.workforce.orchestrator import _select_workflow_id

    obj = (
        "Add subtraction and division to the existing calculator. "
        "Include type-safe behaviour, tests for normal values, negative values "
        "and division by zero, and update the documentation."
    )
    assert _select_workflow_id(obj) == "feature_development"


def test_intent_routing_uses_word_boundaries_and_security_precedence() -> None:
    from app.workforce.orchestrator import _classify_objective, _select_workflow_id

    for objective in ("prefix the output", "author a module", "dockerize the app"):
        assert _select_workflow_id(objective) == "feature_development"
        assert _classify_objective(objective).task_type != "security_implementation"

    # Security work that changes code needs an implementation step; a review does not.
    assert _select_workflow_id("Security fix for the login flow") == "security_remediation"
    assert _select_workflow_id("Review the security of the login flow") == "security_review"
    assert _classify_objective("Security fix for the login flow").task_type == (
        "security_implementation"
    )


def test_git_remote_default_branch_is_detected_without_network(tmp_path: Path) -> None:
    import subprocess

    from app.services.project_service import detect_default_branch

    subprocess.run(["git", "init", "--quiet", "-b", "trunk", str(tmp_path)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "symbolic-ref",
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/release",
        ],
        check=True,
    )
    assert detect_default_branch(tmp_path) == "release"

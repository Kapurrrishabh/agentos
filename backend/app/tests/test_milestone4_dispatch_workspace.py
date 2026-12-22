import subprocess
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.provider_registry import db_get_or_create_provider
from app.database.models import (
    Agent,
    Approval,
    AuditLog,
    Base,
    Message,
    Project,
    ProviderEvent,
    ProviderTurn,
    Task,
    TaskDependency,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.models.provider import ProviderExecutionResult, ProviderSession
from app.providers.copilot.adapter import CopilotACPProvider
from app.services.task_dispatch_service import TaskDispatchService
from app.services.workspace_service import WorkspaceService


def make_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'milestone4.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


@pytest.mark.asyncio
async def test_dispatcher_honors_explicit_provider_allowlist(tmp_path):
    db = make_db(tmp_path)
    project = Project(name="Provider filter", root_path=str(tmp_path))
    db.add(project)
    db.commit()
    mock_a = db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock Provider A")
    mock_b = db_get_or_create_provider(db, provider_type="mock-b", display_name="Mock Provider B")
    task = Task(
        project_id=project.id,
        name="Filtered task",
        description="Only use the selected mock provider",
        role_required="implementer",
    )
    db.add(task)
    db.commit()

    selected = await TaskDispatchService(db, provider_types={mock_b.provider_type}).select_provider(
        task
    )

    assert selected.id == mock_b.id
    assert selected.id != mock_a.id


@pytest.mark.asyncio
async def test_acp_permission_requires_one_time_write_inside_worktree(tmp_path):
    db = make_db(tmp_path)
    project = Project(name="Approval scope", root_path=str(tmp_path))
    db.add(project)
    db.commit()
    provider = db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock Provider A")
    agent = Agent(logical_role="implementer", display_name="Implementer")
    db.add(agent)
    db.commit()
    task = Task(
        project_id=project.id,
        name="Scoped write",
        description="Write in the worktree",
        role_required="implementer",
    )
    db.add(task)
    db.commit()
    session = SessionRow(
        agent_id=agent.id,
        provider_id=provider.id,
        project_id=project.id,
        task_id=task.id,
        status="running",
    )
    db.add(session)
    db.commit()

    async def approve_once(_approval, _params):
        return True

    dispatcher = TaskDispatchService(db, permission_approver=approve_once)
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    allowed = await dispatcher._resolve_permission(
        task,
        str(worktree),
        session,
        {
            "toolCall": {
                "title": "write_file",
                "rawInput": {"path": "README.md"},
            },
            "options": [{"kind": "allow_once", "optionId": "allow-once"}],
        },
    )
    denied = await dispatcher._resolve_permission(
        task,
        str(worktree),
        session,
        {
            "toolCall": {
                "title": "write_file",
                "rawInput": {"path": str(tmp_path / "outside.txt")},
            },
            "options": [{"kind": "allow_once", "optionId": "allow-once"}],
        },
    )

    assert allowed == {"outcome": "selected", "optionId": "allow-once"}
    assert denied == {"outcome": "cancelled"}

    async def reject_once(_approval, _params):
        return False

    rejecting_dispatcher = TaskDispatchService(db, permission_approver=reject_once)
    rejected = await rejecting_dispatcher._resolve_permission(
        task,
        str(worktree),
        session,
        {
            "toolCall": {
                "title": "write_file",
                "rawInput": {"path": "rejected.py"},
            },
            "options": [{"kind": "allow_once", "optionId": "allow-once"}],
        },
    )

    assert rejected == {"outcome": "cancelled"}
    assert db.query(Approval).count() == 2
    assert {approval.approval_status for approval in db.query(Approval).all()} == {
        "approved",
        "rejected",
    }


@pytest.mark.asyncio
async def test_copilot_disposable_scope_approval_is_session_bound(tmp_path):
    db = make_db(tmp_path)
    repository = tmp_path / "repository"
    repository.mkdir()
    git(repository, "init")
    git(repository, "config", "user.email", "agentos@example.test")
    git(repository, "config", "user.name", "AgentOS")
    (repository / "README.md").write_text("initial\n")
    git(repository, "add", "README.md")
    git(repository, "commit", "-m", "initial")
    project = Project(name="Copilot scope", root_path=str(repository))
    db.add(project)
    db.commit()
    provider = db_get_or_create_provider(db, provider_type="copilot", display_name="Copilot")
    task = Task(
        project_id=project.id,
        name="Write a file",
        description="Create module.py",
        role_required="implementer",
        status="READY",
    )
    db.add(task)
    db.commit()

    class FakeCopilot:
        config: dict[str, object]

        async def create_session(self, config):
            self.config = config
            return ProviderSession(
                agentos_session_id=str(config["agentos_session_id"]),
                provider_session_id="copilot-test-session",
                status="created",
            )

        async def send_message(self, _session_id, _message):
            root = Path(self.config["allowed_write_root"])
            (root / "module.py").write_text("VALUE = 7\n")
            return ProviderExecutionResult(output="created module", provider_turn_id="turn-1")

        async def close_session(self, _session_id):
            return None

        async def cancel_session(self, _session_id):
            return None

    approvals = []

    async def approve_once(approval, _params):
        approvals.append(approval)
        return approval.action_type == "copilot_workspace_write_scope"

    from app.services.task_dispatch_service import TaskDispatchService

    dispatcher = TaskDispatchService(
        db,
        permission_approver=approve_once,
        allow_copilot_workspace_writes=True,
    )
    fake_adapter = FakeCopilot()
    dispatcher._adapters["copilot"] = fake_adapter
    await dispatcher.dispatch(task, provider)

    approval = approvals[0]
    session = db.query(SessionRow).filter(SessionRow.task_id == task.id).one()
    workspace = db.get(Workspace, task.workspace_id)
    assert approval.session_id == session.id
    assert approval.approval_status == "approved"
    assert workspace is not None
    assert fake_adapter.config["allowed_write_root"] == str(Path(workspace.worktree_path).resolve())
    assert (Path(workspace.worktree_path) / "module.py").is_file()


@pytest.mark.asyncio
async def test_copilot_adapter_limits_preapproved_tools_to_worktree(monkeypatch, tmp_path):
    captured: dict[str, object] = {}

    class FakeTransport:
        def __init__(self, _executable, args, **_kwargs):
            captured["args"] = args

        async def initialize(self):
            return {}

        async def new_session(self, cwd, _mcp=None):
            captured["cwd"] = cwd
            return {"sessionId": "copilot-session"}

    monkeypatch.setattr("app.providers.copilot.adapter.ACPTransport", FakeTransport)
    adapter = CopilotACPProvider(executable="copilot")
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    # Default ASK mode requires explicit owned_paths and must NOT pre-approve write tools.
    await adapter.create_session(
        {
            "agentos_session_id": "agentos-session-ask",
            "cwd": str(workspace_root),
            "allowed_write_root": str(workspace_root),
            "owned_paths": ["src/*.py"],
        }
    )
    ask_args = captured["args"]
    assert not any(str(a).startswith("--allow-tool=write(") for a in ask_args)
    assert "--deny-tool=shell" in ask_args
    assert "--disallow-temp-dir" in ask_args
    assert "--allow-all" not in ask_args

    # Explicit AUTO_EDIT mode scopes pre-approved write tool strictly to validated owned_paths.
    await adapter.create_session(
        {
            "agentos_session_id": "agentos-session",
            "cwd": str(workspace_root),
            "allowed_write_root": str(workspace_root),
            "owned_paths": ["src/*.py"],
            "permission_mode": "AUTO_EDIT",
        }
    )

    args = captured["args"]
    assert f"--allow-tool=write({workspace_root.resolve()}/src/*.py)" in args
    assert f"--allow-tool=write({workspace_root.resolve()}/**)" not in args
    assert "--deny-tool=shell" in args
    assert "--disallow-temp-dir" in args
    assert "--allow-all" not in args
    assert captured["cwd"] == str(workspace_root)


def git(cwd, *args):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.mark.asyncio
async def test_mock_dispatch_persists_session_turn_events_and_workspace(tmp_path):
    db = make_db(tmp_path)
    repository = tmp_path / "repository"
    repository.mkdir()
    git(repository, "init")
    git(repository, "config", "user.email", "agentos@example.test")
    git(repository, "config", "user.name", "AgentOS")
    (repository / "README.md").write_text("initial\n")
    git(repository, "add", "README.md")
    git(repository, "commit", "-m", "initial")

    project = Project(name="Test", root_path=str(repository))
    db.add(project)
    db.commit()

    provider = db_get_or_create_provider(
        db,
        provider_type="mock-a",
        display_name="Mock Provider A",
    )
    task = Task(
        project_id=project.id,
        name="Review feature",
        description="Review the mock feature",
        role_required="reviewer",
        acceptance_criteria=["Review findings are returned"],
        status="READY",
    )
    db.add(task)
    db.commit()

    result = await TaskDispatchService(db).dispatch(task, provider)

    assert "Mock response" in result
    assert task.assigned_provider_id == provider.id
    assert task.workspace_id is not None

    provider_session = db.query(SessionRow).filter(SessionRow.task_id == task.id).one()
    assert provider_session.provider_session_id.startswith("mock-session-")
    assert provider_session.workspace_id == task.workspace_id

    turn = db.query(ProviderTurn).filter(ProviderTurn.session_id == provider_session.id).one()
    assert turn.provider_turn_id.startswith("mock-turn-")
    assert turn.status == "completed"
    assert (
        db.query(ProviderEvent).filter(ProviderEvent.session_id == provider_session.id).count() >= 3
    )

    workspace = db.get(Workspace, task.workspace_id)
    assert workspace is not None
    assert workspace.branch_name.startswith("agentos/task-")
    assert workspace.worktree_path != str(repository)


@pytest.mark.asyncio
async def test_noop_implementer_fails_without_paid_retry(tmp_path):
    from app.core.dag_scheduler import DAGScheduler

    db = make_db(tmp_path)
    repository = tmp_path / "repository"
    repository.mkdir()
    git(repository, "init")
    git(repository, "config", "user.email", "agentos@example.test")
    git(repository, "config", "user.name", "AgentOS")
    (repository / "README.md").write_text("initial\n")
    git(repository, "add", "README.md")
    git(repository, "commit", "-m", "initial")

    project = Project(name="No-op", root_path=str(repository))
    db.add(project)
    db.commit()
    db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock Provider A")
    task = Task(
        project_id=project.id,
        name="Implement a change",
        description="Change README",
        role_required="implementer",
        acceptance_criteria=["README changes"],
        status="READY",
    )
    db.add(task)
    db.commit()

    await DAGScheduler(db, max_concurrency=1, provider_types={"mock-a"}).run(project.id)

    db.refresh(task)
    assert task.status == "FAILED"
    assert "made no changes" in task.error_message
    assert task.retry_count == 1
    assert db.query(SessionRow).filter(SessionRow.task_id == task.id).count() == 1


def test_workspace_reuse_and_failed_change_preservation(tmp_path):
    db = make_db(tmp_path)
    repository = tmp_path / "repository"
    repository.mkdir()
    git(repository, "init")
    git(repository, "config", "user.email", "agentos@example.test")
    git(repository, "config", "user.name", "AgentOS")
    (repository / "README.md").write_text("initial\n")
    git(repository, "add", "README.md")
    git(repository, "commit", "-m", "initial")

    project = Project(name="Test", root_path=str(repository))
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id,
        name="Change file",
        description="Change README",
        role_required="implementer",
    )
    db.add(task)
    db.commit()

    service = WorkspaceService(db)
    workspace = service.create_or_resume(project, task)
    from app.workspaces.ownership import FileOwnershipManager, OwnershipScope

    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(task_id=task.id, workspace_id=workspace.id, write_paths=["README.md"]),
    )
    with open(f"{workspace.worktree_path}/README.md", "a", encoding="utf-8") as file:
        file.write("failed attempt change\n")

    state = service.preserve_failed_changes(workspace)
    reused = service.create_or_resume(project, task)

    assert state["modified"] is True
    assert state["checkpointed"] is True
    assert reused.id == workspace.id
    assert (
        git(repository, "branch", "--show-current") == "master"
        or git(repository, "branch", "--show-current") == "main"
    )


def test_dependent_task_worktree_inherits_committed_parent_changes(tmp_path):
    db = make_db(tmp_path)
    repository = tmp_path / "repository"
    repository.mkdir()
    git(repository, "init")
    git(repository, "config", "user.email", "agentos@example.test")
    git(repository, "config", "user.name", "AgentOS")
    (repository / "README.md").write_text("initial\n")
    git(repository, "add", "README.md")
    git(repository, "commit", "-m", "initial")

    project = Project(name="DAG workspaces", root_path=str(repository))
    db.add(project)
    db.commit()
    parent = Task(
        project_id=project.id,
        name="Create module",
        description="Create module.py",
        role_required="implementer",
        status="COMPLETED",
    )
    child = Task(
        project_id=project.id,
        name="Test module",
        description="Create test_module.py",
        role_required="implementer",
        status="READY",
    )
    db.add_all([parent, child])
    db.commit()

    service = WorkspaceService(db)
    parent_workspace = service.create_or_resume(project, parent)
    from app.workspaces.ownership import FileOwnershipManager, OwnershipScope

    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=parent.id, workspace_id=parent_workspace.id, write_paths=["module.py"]
        ),
    )
    (Path(parent_workspace.worktree_path) / "module.py").write_text(
        "def answer():\n    return 42\n"
    )
    checkpoint = service.checkpoint_successful_changes(parent_workspace)
    parent.workspace_id = parent_workspace.id
    db.commit()
    db.add(TaskDependency(task_id=child.id, depends_on_task_id=parent.id))
    db.commit()

    child_workspace = service.create_or_resume(project, child)

    assert checkpoint["commit"]
    assert child_workspace.branch_name != parent_workspace.branch_name
    assert (Path(child_workspace.worktree_path) / "module.py").read_text().startswith("def answer")
    assert git(repository, "branch", "--show-current") in {"main", "master"}


def test_message_response_is_linked_and_acknowledged_by_recipient(tmp_path):
    db = make_db(tmp_path)
    project = Project(name="Message bus", root_path=str(tmp_path))
    db.add(project)
    db.commit()
    provider = db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock Provider A")
    sender_agent = Agent(logical_role="implementer", display_name="Sender")
    recipient_agent = Agent(logical_role="reviewer", display_name="Recipient")
    db.add_all([sender_agent, recipient_agent])
    db.commit()
    sender = SessionRow(
        agent_id=sender_agent.id,
        provider_id=provider.id,
        provider_session_id="provider-sender-session",
        project_id=project.id,
    )
    recipient = SessionRow(
        agent_id=recipient_agent.id,
        provider_id=provider.id,
        project_id=project.id,
    )
    db.add_all([sender, recipient])
    db.commit()

    from app.services.message_service import MessageService

    service = MessageService(db)
    request = service.send(
        project_id=project.id,
        task_id=None,
        from_session_id=sender.id,
        to_session_id=recipient.id,
        message_type="dependency_request",
        payload={"requirement": "Define the API contract"},
    )
    service.mark_delivered(request)
    response = service.acknowledge(
        request.id,
        from_session_id=recipient.id,
        payload={"response": "Use a JSON endpoint"},
    )

    db.refresh(request)
    assert request.delivery_status == "acknowledged"
    assert response.reply_to_message_id == request.id
    assert response.from_session_id == recipient.id
    assert response.to_session_id == sender.id
    assert response.payload_json == {"response": "Use a JSON endpoint"}


@pytest.mark.asyncio
async def test_message_delivery_retries_and_persists_provider_response(tmp_path):
    from app.models.provider import ProviderExecutionResult
    from app.services.message_service import MessageService

    db = make_db(tmp_path)
    project = Project(name="Message retry", root_path=str(tmp_path))
    db.add(project)
    db.commit()
    provider = db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock Provider A")
    sender_agent = Agent(logical_role="implementer", display_name="Sender")
    recipient_agent = Agent(logical_role="reviewer", display_name="Recipient")
    db.add_all([sender_agent, recipient_agent])
    db.commit()
    sender = SessionRow(
        agent_id=sender_agent.id,
        provider_id=provider.id,
        provider_session_id="provider-sender-session",
        project_id=project.id,
    )
    recipient = SessionRow(
        agent_id=recipient_agent.id,
        provider_id=provider.id,
        provider_session_id="provider-recipient-session",
        project_id=project.id,
    )
    db.add_all([sender, recipient])
    db.commit()
    message = MessageService(db).send(
        project_id=project.id,
        task_id=None,
        from_session_id=sender.id,
        to_session_id=recipient.id,
        message_type="dependency_request",
        payload={"requirement": "Define the API contract"},
    )

    class Adapter:
        attempts = 0

        async def resume_session(self, session_id):
            assert session_id in {
                sender.provider_session_id,
                recipient.provider_session_id,
            }

        async def send_message(self, session_id, packet):
            assert session_id in {
                sender.provider_session_id,
                recipient.provider_session_id,
            }
            if session_id == recipient.provider_session_id:
                assert '"requirement": "Define the API contract"' in packet
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("temporary provider failure")
            return ProviderExecutionResult(output="Use a JSON endpoint")

    class Manager:
        def __init__(self):
            self.adapter = Adapter()

        def get(self, provider_type):
            assert provider_type == provider.provider_type
            return self.adapter

    manager = Manager()
    service = MessageService(db)
    with pytest.raises(RuntimeError, match="temporary provider failure"):
        await service.deliver(message.id, provider_manager=manager)

    db.refresh(message)
    assert message.delivery_status == "pending"
    assert message.retry_count == 1
    assert message.last_delivery_error == "temporary provider failure"

    response = await service.deliver(message.id, provider_manager=manager)
    db.refresh(message)
    assert message.delivery_status == "acknowledged"
    assert response is not None
    assert response.reply_to_message_id == message.id
    assert response.payload_json == {"response": "Use a JSON endpoint"}

    response_queue = await service.deliver_pending(provider_manager=manager)
    db.refresh(response)
    assert response_queue == {"delivered": [response.id], "blocked": [], "failed": []}
    assert response.delivery_status == "delivered"
    assert db.query(Message).count() == 2


@pytest.mark.asyncio
async def test_pending_message_queue_survives_restart_and_reports_blocked_recipient(tmp_path):
    from app.services.message_service import MessageService

    db = make_db(tmp_path)
    project = Project(name="Blocked delivery", root_path=str(tmp_path))
    db.add(project)
    db.commit()
    provider = db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock Provider A")
    sender_agent = Agent(logical_role="implementer", display_name="Sender")
    recipient_agent = Agent(logical_role="reviewer", display_name="Recipient")
    db.add_all([sender_agent, recipient_agent])
    db.commit()
    sender = SessionRow(agent_id=sender_agent.id, provider_id=provider.id, project_id=project.id)
    recipient = SessionRow(
        agent_id=recipient_agent.id,
        provider_id=provider.id,
        project_id=project.id,
        status="blocked",
    )
    db.add_all([sender, recipient])
    db.commit()
    message = MessageService(db).send(
        project_id=project.id,
        task_id=None,
        from_session_id=sender.id,
        to_session_id=recipient.id,
        message_type="dependency_request",
        payload={"requirement": "Review the contract"},
    )

    db.close()
    db = make_db(tmp_path)
    service = MessageService(db)
    assert [queued.id for queued in service.pending()] == [message.id]

    summary = await service.deliver_pending()

    assert summary == {"delivered": [], "blocked": [message.id], "failed": []}
    assert (
        db.query(AuditLog)
        .filter(AuditLog.action == "message_delivery_blocked")
        .filter(AuditLog.resource_id == message.id)
        .count()
        == 1
    )

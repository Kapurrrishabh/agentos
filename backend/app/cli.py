import asyncio
import shutil
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from sqlalchemy.orm import Session

from app.core.dag_scheduler import DAGScheduler
from app.core.provider_registry import ProviderRegistry
from app.credentials import (
    CredentialManager,
    CredentialValidationError,
    ProviderCategory,
    ProviderConnectionRegistry,
    ProviderOnboardingService,
    ProviderStatusReport,
    SecureBackendError,
)
from app.database.models import (
    Agent,
    Approval,
    AuditLog,
    Base,
    GraphSyncState,
    MemoryOutbox,
    MemoryProposal,
    Project,
    Provider,
    ProviderEvent,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    WorkerRun,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.database.session import SessionLocal, engine
from app.inference.config import InferenceConfig, OllamaConfig
from app.inference.discovery import (
    build_default_inference_providers,
    discover_inference_ecosystem,
)
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import BudgetPolicy, PrivacyPolicy, RoutingMode
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement
from app.inference.usage_tracker import UsageTracker
from app.inference.worker_pool import InferenceWorkerPool
from app.mcp.provider_configs import generate_mcp_config
from app.mcp.server import AgentOSMCPServer
from app.memory.coordinator import MemoryCoordinator, MemoryUpdateProposalInput
from app.memory.graph_store import ProjectGraphStore
from app.memory.indexer import ProjectIndexer
from app.memory.markdown_store import MarkdownMemoryStore
from app.memory.session_bootstrap import SessionBootstrapEngine
from app.providers.discovery import discover_providers
from app.providers.manager import ProviderManager
from app.services.approval_service import ApprovalService
from app.services.message_service import MessageService
from app.services.planner_service import PlannerService
from app.tui.shell import AgentOSTerminal
from app.workspaces.integration import GitIntegrationError, MainBranchProtectionError
from app.workspaces.locks import WorkspaceLockManager
from app.workspaces.ownership import FileOwnershipManager
from app.workspaces.proposals import (
    IntegrationProposalService,
    InvalidProposalTransitionError,
    ProposalError,
    StaleProposalError,
)

app = typer.Typer(help="AgentOS CLI - local multi-provider engineering orchestrator")
providers_app = typer.Typer(help="Provider discovery and usage")
sessions_app = typer.Typer(help="Persistent provider sessions")
tasks_app = typer.Typer(help="Task graph and reassignment")
workspaces_app = typer.Typer(help="Task workspaces, locks, and file ownership")
integration_app = typer.Typer(help="Integration proposals, diffs, and merge approvals")
models_app = typer.Typer(help="Inference model registry and discovery")
inference_app = typer.Typer(help="Inference provider tests and bounded runs")
routing_app = typer.Typer(help="Intelligent model routing and explanations")
usage_app = typer.Typer(help="Truthful inference token and provider usage")
mcp_app = typer.Typer(help="Local AgentOS MCP server and provider config snippets")
graph_app = typer.Typer(help="Local LadybugDB project knowledge graph")
memory_app = typer.Typer(help="Persistent local Markdown memory and proposals")
context_app = typer.Typer(help="Token-bounded session bootstrap context inspection")
credentials_app = typer.Typer(help="Secure OS Keychain credential status (no secrets printed)")
app.add_typer(providers_app, name="providers")
app.add_typer(sessions_app, name="sessions")
app.add_typer(tasks_app, name="tasks")
app.add_typer(workspaces_app, name="workspaces")
app.add_typer(integration_app, name="integration")
app.add_typer(models_app, name="models")
app.add_typer(inference_app, name="inference")
app.add_typer(routing_app, name="routing")
app.add_typer(usage_app, name="usage")
app.add_typer(mcp_app, name="mcp")
app.add_typer(graph_app, name="graph")
app.add_typer(memory_app, name="memory")
app.add_typer(context_app, name="context")
app.add_typer(credentials_app, name="credentials")

console = Console()


def db() -> Session:
    Base.metadata.create_all(bind=engine)
    return SessionLocal()


def ensure_project(session: Session, objective: str) -> Project:
    project = session.query(Project).first()
    if project is None:
        project = Project(
            name="Local AgentOS Project",
            root_path=str(Path.cwd()),
            default_branch="main",
            project_summary=objective,
        )
        session.add(project)
        session.commit()
        session.refresh(project)
    return project


async def approve_workspace_write(approval: Approval, _params: dict[str, object]) -> bool:
    if not console.is_terminal:
        return False
    console.print(f"Provider requests one-time file access: {approval.action_description}")
    try:
        return typer.confirm(f"Approve {approval.id}?", default=False)
    except (EOFError, OSError):
        return False


@app.callback(invoke_without_command=True)
def root_callback(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        AgentOSTerminal(db(), console=console).run_loop()


@app.command()
def run(
    objective: str = typer.Argument(None, help="One-shot engineering objective"),
    interactive: bool = typer.Option(
        False, "--interactive", "-i", help="Start a persistent prompt"
    ),
) -> None:
    """Run an objective once, or enter the interactive terminal prompt."""
    if objective:
        _run_objective(objective)
        return
    if interactive:
        _interactive_prompt()
        return
    typer.echo('Usage: agentos run "<objective>"  OR  agentos run --interactive')


def _run_objective(objective: str) -> None:
    session = db()
    project = ensure_project(session, objective)
    ProviderRegistry(session).ensure_mock_providers()

    plan = PlannerService(session).create_plan(objective)
    tasks = PlannerService(session).persist(project, plan)

    console.print(f"[bold]Plan[/bold]: {len(tasks)} tasks")
    for planned in plan.tasks:
        dependencies = ", ".join(planned.dependencies) or "none"
        console.print(f"  {planned.id} {planned.name} (depends on: {dependencies})")

    results = asyncio.run(
        DAGScheduler(session, provider_types={"mock-a", "mock-b"}).run(project.id)
    )
    for result in results:
        if result:
            console.print(f"[green]●[/green] {result}")


def _interactive_prompt() -> None:
    console.print("AgentOS interactive mode. Type 'exit' to quit.")
    while True:
        try:
            objective = console.input("[bold cyan]agentos>[/bold cyan] ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if objective.lower() in {"exit", "quit"}:
            break
        if objective:
            _run_objective(objective)


@app.command()
def status() -> None:
    session = db()
    table = Table(title="AgentOS Status")
    table.add_column("Metric")
    table.add_column("Count")
    table.add_row("Projects", str(session.query(Project).count()))
    table.add_row("Tasks", str(session.query(Task).count()))
    table.add_row("Sessions", str(session.query(SessionRow).count()))
    table.add_row("Providers", str(session.query(Provider).count()))
    console.print(table)


@providers_app.command("status")
def providers_status() -> None:
    session = db()
    registry = ProviderRegistry(session)
    discoveries = asyncio.run(discover_providers())
    providers: list[Provider] = []
    for discovery in discoveries:
        provider = registry.upsert_discovered(discovery)
        providers.append(provider)
    session.commit()

    table = Table(title="Providers")
    table.add_column("Provider")
    table.add_column("Health")
    table.add_column("Authentication")
    table.add_column("Quota")
    for provider in providers:
        table.add_row(
            provider.display_name,
            provider.health_status,
            provider.authentication_status,
            "Quota information unavailable",
        )
    console.print(table)


@providers_app.callback(invoke_without_command=True)
def providers_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        providers_status()


@providers_app.command("discover")
def providers_discover() -> None:
    session = db()
    discoveries = asyncio.run(discover_providers())
    registry = ProviderRegistry(session)
    table = Table(title="Discovered Providers")
    table.add_column("Provider")
    table.add_column("Executable")
    table.add_column("Version")
    table.add_column("ACP")
    table.add_column("Usage")
    for discovery in discoveries:
        provider = registry.upsert_discovered(discovery)
        session.add(provider)
        table.add_row(
            discovery.display_name,
            discovery.executable_path or "missing",
            discovery.version or "unknown",
            "yes" if discovery.acp_supported or discovery.provider_type == "codex" else "no",
            "yes" if discovery.usage_supported else "no",
        )
    session.commit()
    console.print(table)


@providers_app.command("usage")
def providers_usage(provider: str | None = None) -> None:
    if provider:
        console.print(f"[yellow]{provider}: quota information unavailable[/yellow]")
        return
    console.print(
        "[yellow]Quota information unavailable[/yellow]: "
        "no verified remaining-subscription source is configured."
    )


@providers_app.command("doctor")
def providers_doctor() -> None:
    discoveries = asyncio.run(discover_providers())
    table = Table(title="Provider Doctor")
    table.add_column("Provider")
    table.add_column("Installed")
    table.add_column("Version")
    table.add_column("Authentication")
    table.add_column("ACP")
    table.add_column("Usage")
    for discovery in discoveries:
        table.add_row(
            discovery.display_name,
            "yes" if discovery.executable_path or discovery.provider_type == "codex" else "no",
            discovery.version or "unknown",
            discovery.authentication,
            "yes" if discovery.acp_supported or discovery.provider_type == "codex" else "no",
            "supported only when documented" if discovery.usage_supported else "unknown",
        )
    console.print(table)


@providers_app.command("test")
def providers_test(
    provider: str | None = typer.Argument(
        None, help="Optional provider ID to test (tests all if omitted)"
    ),
    real: bool = typer.Option(False, "--real", help="Opt in to a real provider smoke turn"),
    cwd: str = typer.Option(None, "--cwd", help="Disposable repository or worktree path"),
) -> None:
    if real:
        if not provider:
            console.print("[red]Pass a coding-agent provider ID with --real.[/red]")
            raise typer.Exit(code=2)
        from app.providers.antigravity.adapter import AntigravityACPProvider
        from app.providers.codex.adapter import CodexSDKProvider
        from app.providers.copilot.adapter import CopilotACPProvider

        adapter = {
            "antigravity": AntigravityACPProvider,
            "copilot": CopilotACPProvider,
            "codex": CodexSDKProvider,
        }.get(provider)
        if adapter is None:
            console.print(f"[red]Unknown coding-agent provider: {provider}[/red]")
            raise typer.Exit(code=2)

        provider_adapter = adapter()

        async def real_smoke() -> dict[str, str]:
            agentos_session_id = __import__("uuid").uuid4().hex
            session_result = await provider_adapter.create_session(
                {
                    "agentos_session_id": agentos_session_id,
                    "cwd": cwd or str(Path.cwd()),
                }
            )
            result = await provider_adapter.send_message(
                str(session_result.provider_session_id),
                "Do not modify files. Reply with exactly: AgentOS real smoke OK",
            )
            provider_session_id = session_result.provider_session_id or ""
            await provider_adapter.cancel_session(provider_session_id)
            await provider_adapter.close_session(provider_session_id)
            return {
                "agentos_session_id": agentos_session_id,
                "provider_session_id": provider_session_id,
                "output": result.output,
            }

        smoke_result = asyncio.run(real_smoke())
        console.print(f"AgentOS session: {smoke_result['agentos_session_id']}")
        console.print(f"Provider session: {smoke_result['provider_session_id']}")
        console.print(f"Output: {smoke_result['output']}")
        return

    session = db()
    service = _get_provider_onboarding(session)
    try:
        if provider:
            reports = [asyncio.run(service.test_provider(provider))]
        else:
            reports = asyncio.run(service.test_all())
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None
    console.print(_render_provider_group_table("Provider Tests", reports))


@app.command()
def agents() -> None:
    session = db()
    table = Table(title="Agents")
    table.add_column("ID")
    table.add_column("Role")
    table.add_column("Enabled")
    for agent in session.query(Agent).all():
        table.add_row(agent.id, agent.logical_role, str(agent.enabled))
    console.print(table)


@sessions_app.callback(invoke_without_command=True)
def sessions_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    session = db()
    table = Table(title="Sessions")
    table.add_column("AgentOS ID")
    table.add_column("Provider Session ID")
    table.add_column("Status")
    for provider_session in session.query(SessionRow).all():
        table.add_row(
            provider_session.id, provider_session.provider_session_id or "", provider_session.status
        )
    console.print(table)


@sessions_app.command("inspect")
def sessions_inspect(session_id: str) -> None:
    session = db()
    provider_session = session.get(SessionRow, session_id)
    if provider_session is None:
        raise typer.Exit(code=1)
    table = Table(title="Provider Session")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("AgentOS Session", provider_session.id)
    table.add_row("Provider Session", provider_session.provider_session_id or "")
    table.add_row("Provider", provider_session.provider_id)
    table.add_row("Task", provider_session.task_id or "")
    table.add_row("Workspace", provider_session.workspace_id or "")
    table.add_row("Status", provider_session.status)
    console.print(table)

    turns = (
        session.query(ProviderTurn)
        .filter(ProviderTurn.session_id == provider_session.id)
        .order_by(ProviderTurn.started_at.asc())
        .all()
    )
    for turn in turns:
        table = Table(title="Provider Turn")
        table.add_column("Field")
        table.add_column("Value")
        table.add_row("Turn", turn.provider_turn_id or "")
        table.add_row("Status", turn.status)
        table.add_row("Output", turn.final_output or "")
        console.print(table)


@sessions_app.command("attach")
def sessions_attach(session_id: str) -> None:
    console.print(f"[yellow]No live attachment available[/yellow] for {session_id}.")


@sessions_app.command("message")
def sessions_message(from_session_id: str, to_session_id: str, message: str) -> None:
    session = db()
    sender = session.get(SessionRow, from_session_id)
    recipient = session.get(SessionRow, to_session_id)
    if sender is None or recipient is None:
        raise typer.Exit(code=1)
    stored = MessageService(session).send(
        project_id=sender.project_id,
        task_id=sender.task_id,
        from_session_id=from_session_id,
        to_session_id=to_session_id,
        message_type="dependency_request",
        payload={"requirement": message},
    )
    try:
        response = asyncio.run(
            MessageService(session).deliver(stored.id, provider_manager=ProviderManager())
        )
    except Exception as exc:
        console.print(f"[red]Message delivery failed[/red]: {exc}")
        raise typer.Exit(code=1) from exc
    console.print(
        f"Delivered message {stored.id}; response {response.id if response else 'blocked'}"
    )


@sessions_app.command("deliver-pending")
def sessions_deliver_pending(limit: int = 100) -> None:
    session = db()
    summary = asyncio.run(
        MessageService(session).deliver_pending(
            provider_manager=ProviderManager(),
            limit=limit,
        )
    )
    console.print(
        "Message queue: "
        f"{len(summary['delivered'])} delivered, "
        f"{len(summary['blocked'])} blocked, "
        f"{len(summary['failed'])} failed"
    )
    if summary["failed"]:
        raise typer.Exit(code=1)


@tasks_app.callback(invoke_without_command=True)
def tasks_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    session = db()
    table = Table(title="Tasks")
    table.add_column("Task ID")
    table.add_column("Name")
    table.add_column("Status")
    for task in session.query(Task).all():
        table.add_row(task.id, task.name, task.status)
    console.print(table)


@tasks_app.command("plan")
def tasks_plan(objective: str) -> None:
    session = db()
    project = ensure_project(session, objective)
    ProviderRegistry(session).ensure_mock_providers()
    plan = PlannerService(session).create_plan(objective)
    tasks = PlannerService(session).persist(project, plan)

    table = Table(title="Engineering Plan")
    table.add_column("ID")
    table.add_column("Task")
    table.add_column("Role")
    table.add_column("Depends On")
    table.add_column("Priority")
    for planned, _task in zip(plan.tasks, tasks, strict=True):
        table.add_row(
            planned.id,
            planned.name,
            planned.role,
            ", ".join(planned.dependencies) or "none",
            str(planned.priority),
        )
    console.print(table)
    console.print(f"Persisted project {project.id} with {len(tasks)} tasks")


@tasks_app.command("execute")
def tasks_execute(
    task_id: str | None = None,
    real: bool = typer.Option(False, "--real", help="Use discovered real provider adapters"),
    provider: str | None = typer.Option(
        None, "--provider", help="Provider type, required with --real"
    ),
) -> None:
    session = db()
    project = session.query(Project).first()
    if project is None:
        console.print("[red]No project plan found[/red]")
        raise typer.Exit(code=1)

    if task_id:
        task = session.get(Task, task_id)
        if task is None:
            console.print("[red]Task not found[/red]")
            raise typer.Exit(code=1)
        project_id = task.project_id
    else:
        project_id = project.id

    if not real and provider:
        console.print("[red]--provider requires --real[/red]")
        raise typer.Exit(code=2)

    if not real:
        ProviderRegistry(session).ensure_mock_providers()
        provider_types = {"mock-a", "mock-b"}
    else:
        if not provider:
            console.print(
                "[red]Choose a provider explicitly with --provider when using --real[/red]"
            )
            raise typer.Exit(code=2)
        discoveries = asyncio.run(discover_providers())
        registry = ProviderRegistry(session)
        discovered_types: set[str] = set()
        for discovery in discoveries:
            registry.upsert_discovered(discovery)
            discovered_types.add(discovery.provider_type)
        session.commit()
        if provider not in discovered_types:
            console.print(f"[red]Provider not discovered: {provider}[/red]")
            raise typer.Exit(code=2)
        provider_types = {provider}
    results = asyncio.run(
        DAGScheduler(
            session,
            provider_types=provider_types,
            permission_approver=approve_workspace_write if real else None,
        ).run(project_id)
    )
    console.print(f"Executed {len(results)} task(s) in project {project_id}")


@tasks_app.command("inspect")
def tasks_inspect(task_id: str) -> None:
    session = db()
    task = session.get(Task, task_id)
    if task is None:
        console.print("[red]Task not found[/red]")
        raise typer.Exit(code=1)

    table = Table(title=f"Task {task.id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Name", task.name)
    table.add_row("Status", task.status)
    table.add_row("Role", task.role_required)
    table.add_row("Priority", str(task.priority))
    table.add_row("Retries", str(task.retry_count))
    table.add_row("Error", task.error_message or "")
    table.add_row("Provider", task.assigned_provider_id or "")
    table.add_row("Workspace", task.workspace_id or "")
    table.add_row("Completed", task.completed_at.isoformat() if task.completed_at else "")
    console.print(table)

    checkpoints = (
        session.query(TaskCheckpoint)
        .filter(TaskCheckpoint.task_id == task.id)
        .order_by(TaskCheckpoint.created_at.asc())
        .all()
    )
    checkpoint_table = Table(title="Checkpoints")
    checkpoint_table.add_column("Time")
    checkpoint_table.add_column("Type")
    checkpoint_table.add_column("Payload")
    for checkpoint in checkpoints:
        checkpoint_table.add_row(
            checkpoint.created_at.isoformat(),
            checkpoint.checkpoint_type,
            str(checkpoint.payload_json),
        )
    console.print(checkpoint_table)


@tasks_app.command("graph")
def tasks_graph(mermaid: bool = typer.Option(False, "--mermaid")) -> None:
    session = db()
    project = session.query(Project).first()
    if project is None:
        console.print("[yellow]No task graph[/yellow]")
        return

    scheduler = DAGScheduler(session)
    scheduler.validate_project_graph(project.id)
    rows = scheduler.graph_rows(project.id)

    table = Table(title="Task Dependency Graph")
    table.add_column("Task")
    table.add_column("Name")
    table.add_column("Status")
    table.add_column("Depends On")
    for row in rows:
        task = row["task"]
        dependencies = row["depends_on"]
        table.add_row(
            task.id,
            task.name,
            task.status,
            ", ".join(dependencies) or "none",
        )
    console.print(table)

    if mermaid:
        console.print("```mermaid")
        console.print("graph TD")
        for row in rows:
            task = row["task"]
            console.print(f'  {task.id}["{task.name}"]')
            for dependency_id in row["depends_on"]:
                console.print(f"  {dependency_id} --> {task.id}")
        console.print("```")


@tasks_app.command("pause")
def tasks_pause(task_id: str) -> None:
    try:
        task = DAGScheduler(db()).pause(task_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Task {task.id}: {task.status}")


@tasks_app.command("resume")
def tasks_resume(task_id: str) -> None:
    try:
        task = DAGScheduler(db()).resume(task_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Task {task.id}: {task.status}")


@tasks_app.command("cancel")
def tasks_cancel(task_id: str) -> None:
    try:
        task = DAGScheduler(db()).cancel(task_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Task {task.id}: {task.status}")


@tasks_app.command("retry")
def tasks_retry(task_id: str) -> None:
    try:
        task = DAGScheduler(db()).retry(task_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Task {task.id}: {task.status}")


@tasks_app.command("reassign")
def tasks_reassign(task_id: str, provider_id: str) -> None:
    session = db()
    task = session.get(Task, task_id)
    provider = session.get(Provider, provider_id)
    if task is None or provider is None:
        console.print("[red]Task or provider not found[/red]")
        raise typer.Exit(code=1)
    task.assigned_provider_id = provider.id
    session.add(task)
    session.commit()
    console.print(f"Task {task.id} reassigned to {provider.display_name}")


@tasks_app.command("ownership")
def tasks_ownership(
    task_id: str,
    include_inactive: bool = typer.Option(False, "--all", help="Include released/expired records"),
) -> None:
    session = db()
    try:
        records = FileOwnershipManager(session).inspect_task(
            task_id, include_inactive=include_inactive
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    table = Table(title=f"File Ownership for Task {task_id}")
    table.add_column("ID")
    table.add_column("Workspace")
    table.add_column("Mode")
    table.add_column("Kind")
    table.add_column("Path")
    table.add_column("Status")
    table.add_column("Expires")
    for row in records:
        table.add_row(
            row.id,
            row.workspace_id,
            row.access_mode,
            row.entry_kind,
            row.normalized_path or "./",
            row.status,
            row.expires_at.isoformat() if row.expires_at else "",
        )
    console.print(table)


@workspaces_app.callback(invoke_without_command=True)
def workspaces_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    session = db()
    table = Table(title="Workspaces")
    table.add_column("Workspace ID")
    table.add_column("Project")
    table.add_column("Task")
    table.add_column("Branch")
    table.add_column("Status")
    for ws in session.query(Workspace).order_by(Workspace.created_at.desc()).all():
        table.add_row(ws.id, ws.project_id, ws.task_id or "", ws.branch_name, ws.status)
    console.print(table)


@workspaces_app.command("inspect")
def workspaces_inspect(workspace_id: str) -> None:
    session = db()
    ws = session.get(Workspace, workspace_id)
    if ws is None:
        console.print("[red]Workspace not found[/red]")
        raise typer.Exit(code=1)

    table = Table(title=f"Workspace {ws.id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Project", ws.project_id)
    table.add_row("Task", ws.task_id or "")
    table.add_row("Branch", ws.branch_name)
    table.add_row("Worktree", ws.worktree_path)
    table.add_row("Status", ws.status)
    table.add_row("Ownership Summary", str(ws.file_ownership_json or {}))
    table.add_row("Created", ws.created_at.isoformat())
    console.print(table)

    locks = WorkspaceLockManager(session).inspect_locks(workspace_id=ws.id)
    lock_table = Table(title="Active Locks")
    lock_table.add_column("Lock ID")
    lock_table.add_column("Type")
    lock_table.add_column("Resource")
    lock_table.add_column("Expires")
    for lock in locks:
        lock_table.add_row(
            lock.id,
            lock.lock_type,
            lock.resource_path or "./",
            lock.expires_at.isoformat(),
        )
    console.print(lock_table)


@workspaces_app.command("locks")
def workspaces_locks(
    project_id: str | None = typer.Option(None, "--project", help="Filter by project ID"),
    include_inactive: bool = typer.Option(False, "--all", help="Include released/reclaimed locks"),
) -> None:
    session = db()
    locks = WorkspaceLockManager(session).inspect_locks(
        project_id=project_id, include_inactive=include_inactive
    )
    table = Table(title="Workspace Locks")
    table.add_column("Lock ID")
    table.add_column("Workspace")
    table.add_column("Task")
    table.add_column("Type")
    table.add_column("Resource")
    table.add_column("State")
    table.add_column("PID")
    table.add_column("Expires")
    for lock in locks:
        table.add_row(
            lock.id,
            lock.workspace_id,
            lock.task_id,
            lock.lock_type,
            lock.resource_path or "./",
            lock.lock_state,
            str(lock.pid or ""),
            lock.expires_at.isoformat(),
        )
    console.print(table)


@workspaces_app.command("ownership")
def workspaces_ownership(
    workspace_id: str,
    include_inactive: bool = typer.Option(False, "--all", help="Include released/expired records"),
) -> None:
    session = db()
    try:
        records = FileOwnershipManager(session).inspect_workspace(
            workspace_id, include_inactive=include_inactive
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    table = Table(title=f"File Ownership for Workspace {workspace_id}")
    table.add_column("ID")
    table.add_column("Task")
    table.add_column("Mode")
    table.add_column("Kind")
    table.add_column("Path")
    table.add_column("Status")
    table.add_column("Expires")
    for row in records:
        table.add_row(
            row.id,
            row.task_id,
            row.access_mode,
            row.entry_kind,
            row.normalized_path or "./",
            row.status,
            row.expires_at.isoformat() if row.expires_at else "",
        )
    console.print(table)


def _status_badge(status_value: str) -> str:
    colors = {
        "READY_FOR_REVIEW": "yellow",
        "APPROVED": "green",
        "MERGED": "bold green",
        "CHECKS_FAILED": "red",
        "REJECTED": "red",
        "MERGE_FAILED": "bold red",
        "CANCELLED": "dim",
    }
    color = colors.get(status_value, "cyan")
    return f"[{color}]{status_value}[/{color}]"


@integration_app.command("proposals")
def integration_proposals(
    project_id: str | None = typer.Option(None, "--project", help="Filter by project ID"),
    status: str | None = typer.Option(None, "--status", help="Filter by proposal status"),
) -> None:
    session = db()
    proposals = IntegrationProposalService(session).list_proposals(
        project_id=project_id, status=status
    )
    table = Table(title="Integration Proposals")
    table.add_column("Proposal ID")
    table.add_column("Task")
    table.add_column("Source Branch")
    table.add_column("Target Branch")
    table.add_column("Version")
    table.add_column("Diff Hash")
    table.add_column("Status")
    for proposal in proposals:
        table.add_row(
            proposal.id,
            proposal.task_id,
            proposal.source_branch,
            proposal.target_branch,
            f"v{proposal.version}",
            proposal.diff_hash[:12],
            _status_badge(proposal.status),
        )
    console.print(table)


@integration_app.command("inspect")
def integration_inspect(proposal_id: str) -> None:
    session = db()
    service = IntegrationProposalService(session)
    try:
        summary = service.get_summary(proposal_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    verification = summary["verification"]
    conflicts = summary["conflicts"]
    table = Table(title=f"Integration Proposal {proposal_id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Status", _status_badge(str(summary["status"])))
    table.add_row("Task", f"{summary['task_id']} ({summary['task_name']})")
    table.add_row("Requesting Agent", str(summary["requesting_agent_id"] or ""))
    table.add_row("Source Branch", str(summary["source_branch"]))
    table.add_row(
        "Target Branch",
        f"{summary['target_branch']} ({'protected' if summary['target_protected'] else 'normal'})",
    )
    table.add_row("Base Commit", str(summary["base_commit"]))
    table.add_row("Head Commit", str(summary["head_commit"]))
    table.add_row("Version", f"v{summary['version']}")
    table.add_row("Diff Hash", str(summary["diff_hash"]))
    table.add_row("Approved Diff Hash", str(summary["approved_diff_hash"] or ""))
    table.add_row("Changed Files", ", ".join(summary["changed_files"]) or "none")
    if isinstance(verification, dict):
        table.add_row(
            "Verification",
            f"lint={verification.get('lint', 'not_run')} "
            f"typecheck={verification.get('typecheck', 'not_run')} "
            f"tests={verification.get('tests', 'not_run')} "
            f"security={verification.get('security', 'not_run')}",
        )
        failed = verification.get("failed_checks", [])
        table.add_row("Failed Checks", ", ".join(failed) if failed else "none")
    if isinstance(conflicts, dict):
        merge_c = conflicts.get("merge_conflicts", {})
        table.add_row("Conflicts", str(merge_c))
    table.add_row("Error", str(summary["error_message"] or ""))
    table.add_row("Approved By", str(summary["approved_by"] or ""))
    table.add_row("Merge Commit", str(summary["merge_commit"] or ""))
    console.print(table)


@integration_app.command("diff")
def integration_diff(proposal_id: str) -> None:
    session = db()
    try:
        proposal = IntegrationProposalService(session).get_proposal(proposal_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"[bold]Proposal {proposal.id}[/bold] (diff hash: {proposal.diff_hash})")
    console.print(proposal.diff_text or "[dim]No diff content[/dim]")


@integration_app.command("approve")
def integration_approve(
    proposal_id: str,
    actor: str = typer.Option("cli", "--actor", help="Approver identity"),
    note: str = typer.Option("", "--note", help="Optional approval note"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Approve without interactive prompt"),
) -> None:
    session = db()
    service = IntegrationProposalService(session)
    try:
        summary = service.get_summary(proposal_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    if not yes and console.is_terminal:
        console.print(
            f"Approve {proposal_id}: {summary['source_branch']} -> {summary['target_branch']} "
            f"(v{summary['version']}, diff={str(summary['diff_hash'])[:12]})"
        )
        if not typer.confirm("Confirm approval?", default=False):
            console.print("[yellow]Approval aborted[/yellow]")
            raise typer.Exit(code=1)

    try:
        proposal = service.approve(proposal_id, actor=actor, note=note or None)
    except (ValueError, StaleProposalError, InvalidProposalTransitionError, ProposalError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(
        f"Proposal {proposal.id}: {_status_badge(proposal.status)} "
        f"(bound diff={proposal.approved_diff_hash[:12] if proposal.approved_diff_hash else ''})"
    )


@integration_app.command("reject")
def integration_reject(
    proposal_id: str,
    reason: str = typer.Option("Rejected by reviewer", "--reason", help="Rejection reason"),
    actor: str = typer.Option("cli", "--actor", help="Reviewer identity"),
) -> None:
    session = db()
    try:
        proposal = IntegrationProposalService(session).reject(
            proposal_id, actor=actor, reason=reason
        )
    except (ValueError, InvalidProposalTransitionError, ProposalError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Proposal {proposal.id}: {_status_badge(proposal.status)} ({reason})")


@integration_app.command("apply")
def integration_apply(
    proposal_id: str,
    actor: str = typer.Option("cli", "--actor", help="Operator identity"),
    allow_protected: bool = typer.Option(
        False, "--allow-protected", help="Explicitly permit merging into a protected branch"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Apply without interactive prompt"),
) -> None:
    session = db()
    service = IntegrationProposalService(session)
    try:
        summary = service.get_summary(proposal_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    if not yes and console.is_terminal:
        console.print(
            f"Apply {proposal_id}: merge {summary['source_branch']} -> {summary['target_branch']}"
        )
        if not typer.confirm("Proceed with merge (no remote push)?", default=False):
            console.print("[yellow]Apply aborted[/yellow]")
            raise typer.Exit(code=1)

    try:
        proposal = service.apply(proposal_id, actor=actor, allow_protected=allow_protected)
    except (
        ValueError,
        StaleProposalError,
        InvalidProposalTransitionError,
        MainBranchProtectionError,
        GitIntegrationError,
        ProposalError,
    ) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(
        f"Proposal {proposal.id}: {_status_badge(proposal.status)} "
        f"(merge_commit={proposal.merge_commit})"
    )


def _get_persisted_routing_mode(session: Session) -> RoutingMode:
    latest = (
        session.query(AuditLog)
        .filter(AuditLog.action == "routing_mode_changed")
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    if latest and isinstance(latest.metadata_json, dict):
        raw = latest.metadata_json.get("mode")
        if isinstance(raw, str):
            try:
                return RoutingMode(raw)
            except ValueError:
                pass
    return InferenceConfig().default_mode


@providers_app.command("configure")
def providers_configure(provider: str) -> None:
    """Guide secure local configuration without printing or accepting secrets in chat."""
    key = provider.lower()
    if key == "groq":
        console.print("[bold]Configure Groq Inference Provider[/bold]")
        console.print("1. Install SDK: [cyan]pip install -e '.[inference]'[/cyan]")
        console.print("2. Export API key in your local shell (do NOT paste keys into chat):")
        console.print("   [cyan]export GROQ_API_KEY='your-key'[/cyan]")
        console.print("3. Verify: [cyan]python -m app inference test groq[/cyan]")
    elif key == "gemini":
        console.print("[bold]Configure Gemini API Inference Provider[/bold]")
        console.print("1. Install SDK: [cyan]pip install -e '.[inference]'[/cyan]")
        console.print("2. Export API key in your local shell (do NOT paste keys into chat):")
        console.print("   [cyan]export GEMINI_API_KEY='your-key'[/cyan]")
        console.print(
            "[yellow]Note:[/yellow] Gemini API billing is separate from consumer Gemini "
            "subscriptions; paid API usage remains disabled by default."
        )
        console.print("3. Verify: [cyan]python -m app inference test gemini[/cyan]")
    elif key == "ollama":
        console.print("[bold]Configure Ollama Local Inference Provider[/bold]")
        console.print("1. Install/start Ollama locally (default: http://127.0.0.1:11434).")
        console.print(
            "2. Optional override: [cyan]export OLLAMA_HOST='http://127.0.0.1:11434'[/cyan]"
        )
        console.print("3. Discover existing models: [cyan]python -m app models discover[/cyan]")
        console.print("[dim]AgentOS will never automatically download local models.[/dim]")
    elif key == "sambanova":
        console.print("[bold]Configure SambaNova Cloud Inference Provider[/bold]")
        console.print("1. Export key locally (never paste in chat):")
        console.print("   [cyan]export SAMBANOVA_API_KEY='your-key'[/cyan]")
        console.print("2. Verify: [cyan]python -m app inference test sambanova[/cyan]")
    elif key == "openrouter":
        console.print("[bold]Configure OpenRouter Inference Provider[/bold]")
        console.print("1. Export key locally (never paste in chat):")
        console.print("   [cyan]export OPENROUTER_API_KEY='your-key'[/cyan]")
        console.print("2. Verify: [cyan]python -m app inference test openrouter[/cyan]")
        console.print("[dim]FREE_ONLY mode blocks paid endpoints and unverified $0 tiers.[/dim]")
    elif key == "cloudflare":
        console.print("[bold]Configure Cloudflare Workers AI Inference Provider[/bold]")
        console.print("1. Export credentials locally (never paste in chat):")
        console.print("   [cyan]export CLOUDFLARE_API_TOKEN='your-token'[/cyan]")
        console.print("   [cyan]export CLOUDFLARE_ACCOUNT_ID='your-account-id'[/cyan]")
        console.print("2. Verify: [cyan]python -m app inference test cloudflare[/cyan]")
    elif key in {"nvidia_nim", "nvidia"}:
        console.print("[bold]Configure NVIDIA NIM Inference Provider[/bold]")
        console.print("1. Export key locally (never paste in chat):")
        console.print("   [cyan]export NVIDIA_API_KEY='your-key'[/cyan]")
        console.print("2. Verify: [cyan]python -m app inference test nvidia_nim[/cyan]")
    else:
        console.print(f"[red]Unknown inference provider: {provider}[/red]")
        raise typer.Exit(code=2)


@models_app.callback(invoke_without_command=True)
def models_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    session = db()
    models = InferenceModelRegistry(session).list_models(enabled_only=False)
    table = Table(title="Registered Inference Models")
    table.add_column("Provider")
    table.add_column("Model ID")
    table.add_column("Location")
    table.add_column("Context")
    table.add_column("Tools")
    table.add_column("Cost Class")
    for model in models:
        tools_text = (
            "yes"
            if model.capabilities.tool_calling is True
            else ("no" if model.capabilities.tool_calling is False else "unknown")
        )
        table.add_row(
            model.provider_type,
            model.model_id,
            model.execution_location,
            str(model.context_limit or "unknown"),
            tools_text,
            model.cost_classification.value,
        )
    console.print(table)


@models_app.command("discover")
def models_discover() -> None:
    session = db()
    registry = InferenceModelRegistry(session)
    result = asyncio.run(
        discover_inference_ecosystem(
            registry=registry,
            credential_manager=CredentialManager(session),
        )
    )

    health_table = Table(title="Inference Provider Health")
    health_table.add_column("Provider")
    health_table.add_column("Status")
    health_table.add_column("SDK")
    health_table.add_column("Detail")
    for h in result["health"]:
        health_table.add_row(
            h.provider_type,
            h.status,
            "yes" if h.sdk_installed else "missing",
            h.message or "",
        )
    console.print(health_table)

    models_table = Table(title="Discovered Models")
    models_table.add_column("Provider")
    models_table.add_column("Model ID")
    models_table.add_column("Params")
    models_table.add_column("Context")
    models_table.add_column("Tools")
    models_table.add_column("Cost")
    for m in result["models"]:
        tools_text = (
            "yes"
            if m.capabilities.tool_calling is True
            else ("no" if m.capabilities.tool_calling is False else "unknown")
        )
        models_table.add_row(
            m.provider_type,
            m.model_id,
            m.parameter_size or "unknown",
            str(m.context_limit or "unknown"),
            tools_text,
            m.cost_classification.value,
        )
    console.print(models_table)


@models_app.command("status")
def models_status() -> None:
    session = db()
    models = InferenceModelRegistry(session).list_models(enabled_only=True)
    console.print(f"Enabled inference models: {len(models)}")
    for model in models:
        console.print(
            f"  {model.provider_type}:{model.model_id} "
            f"({model.execution_location}, cost={model.cost_classification.value})"
        )


@models_app.command("inspect")
def models_inspect(model: str) -> None:
    session = db()
    info = InferenceModelRegistry(session).get_model(model)
    if info is None:
        console.print(f"[red]Model not found in registry: {model}[/red]")
        raise typer.Exit(code=1)
    table = Table(title=f"Model {info.provider_type}:{info.model_id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Provider", info.provider_type)
    table.add_row("Display Name", info.display_name)
    table.add_row("Location", info.execution_location)
    table.add_row("Privacy Tier", info.privacy_tier)
    table.add_row("Cost Class", info.cost_classification.value)
    table.add_row("Parameter Size", info.parameter_size or "unknown")
    table.add_row("Size Bytes", str(info.size_bytes) if info.size_bytes is not None else "unknown")
    table.add_row("Context Limit", str(info.context_limit or "unknown"))
    table.add_row("Max Output", str(info.max_output or "unknown"))
    table.add_row("Tool Calling", str(info.capabilities.tool_calling))
    table.add_row("Structured Output", str(info.capabilities.structured_output))
    table.add_row("Streaming", str(info.capabilities.streaming))
    table.add_row("Raw Capabilities", ", ".join(info.capabilities.raw_capabilities) or "none")
    table.add_row(
        "Billing Verified",
        f"api={info.billing.api_access_configured} "
        f"paid_auth={info.billing.paid_usage_authorized} "
        f"quota_known={info.billing.remaining_quota_known}",
    )
    console.print(table)


@inference_app.command("test")
def inference_test(provider: str) -> None:
    adapters = build_default_inference_providers()
    adapter = adapters.get(provider.lower())
    if adapter is None:
        console.print(f"[red]Unknown inference provider: {provider}[/red]")
        raise typer.Exit(code=2)

    async def _check():
        try:
            health = await adapter.health_check()
            return health
        finally:
            await adapter.close()

    health = asyncio.run(_check())
    console.print(f"Provider: {health.provider_type}")
    console.print(f"Status: {health.status}")
    console.print(f"SDK Installed: {'yes' if health.sdk_installed else 'no'}")
    console.print(f"Authenticated: {'yes' if health.authenticated else 'no'}")
    if health.message:
        console.print(f"Detail: {health.message}")
    if health.status != "HEALTHY":
        raise typer.Exit(code=1)


@inference_app.command("run")
def inference_run(
    model: str,
    prompt: str,
    provider: str = typer.Option("ollama", "--provider", help="Inference provider type"),
    max_tokens: int = typer.Option(128, "--max-tokens", help="Maximum output tokens"),
    keep_alive: str | None = typer.Option(None, "--keep-alive", help="Ollama keep_alive (e.g. 0)"),
) -> None:
    session = db()
    adapters = build_default_inference_providers()
    adapter = adapters.get(provider.lower())
    if adapter is None:
        console.print(f"[red]Unknown inference provider: {provider}[/red]")
        raise typer.Exit(code=2)
    tracker = UsageTracker(session)
    req = InferenceRequest(
        model_id=model,
        messages=[ChatMessage(role="user", content=prompt)],
        max_output_tokens=max_tokens,
        keep_alive=0 if keep_alive == "0" else keep_alive,
    )

    async def _run():
        run = tracker.start_run(
            request_id=req.request_id,
            provider_type=provider.lower(),
            model_id=model,
            routing_mode="manual",
        )
        try:
            resp = await adapter.generate(req)
            tracker.complete_run(run, resp)
            return resp
        except Exception as exc:
            tracker.fail_run(run, str(exc))
            raise
        finally:
            await adapter.close()

    try:
        resp = asyncio.run(_run())
    except Exception as exc:
        console.print(f"[red]Inference failed[/red]: {exc}")
        raise typer.Exit(code=1) from None
    console.print(resp.content)
    console.print(
        f"[dim]tokens={resp.usage.total_tokens} "
        f"duration={resp.duration_seconds}s confidence={resp.usage.confidence.value}[/dim]"
    )


@routing_app.command("status")
def routing_status() -> None:
    session = db()
    mode = _get_persisted_routing_mode(session)
    cfg = InferenceConfig(default_mode=mode)
    table = Table(title="Inference Routing Status")
    table.add_column("Setting")
    table.add_column("Value")
    table.add_row("Active Mode", cfg.default_mode.value)
    table.add_row("Max Total Workers", str(cfg.max_total_workers))
    table.add_row("Ollama Max Loaded Models", str(cfg.ollama.max_loaded_models))
    table.add_row("Ollama Max Concurrency", str(cfg.ollama.max_concurrency))
    table.add_row("Groq Max Concurrency", str(cfg.groq.max_concurrency))
    table.add_row("Gemini Max Concurrency", str(cfg.gemini.max_concurrency))
    table.add_row("Paid API Usage Enabled", str(cfg.paid_api_usage.enabled))
    table.add_row("Max Model Bytes (local)", str(cfg.ollama.max_model_bytes))
    console.print(table)


@routing_app.command("mode")
def routing_mode(mode: str) -> None:
    normalized = mode.lower().replace("-", "_")
    try:
        selected = RoutingMode(normalized)
    except ValueError:
        valid = ", ".join(m.value for m in RoutingMode)
        console.print(f"[red]Invalid routing mode '{mode}'. Choose one of: {valid}[/red]")
        raise typer.Exit(code=2) from None
    session = db()
    session.add(
        AuditLog(
            actor_type="user",
            actor_id="cli",
            action="routing_mode_changed",
            resource_type="inference_config",
            resource_id="default",
            result=selected.value,
            metadata_json={"mode": selected.value},
        )
    )
    session.commit()
    console.print(f"Routing mode set to [bold]{selected.value}[/bold]")


@routing_app.command("simulate")
def routing_simulate(
    task_type: str = typer.Option("test_generation", "--task-type"),
    complexity: str = typer.Option("low", "--complexity"),
    capability: Annotated[list[str] | None, typer.Option("--capability")] = None,
    privacy: str = typer.Option("local_preferred", "--privacy"),
    budget: str = typer.Option("free_first", "--budget"),
) -> None:
    session = db()
    mode = _get_persisted_routing_mode(session)
    router = InferenceRouter(session, config=InferenceConfig(default_mode=mode))
    plan = router.route(
        RoutingRequirement(
            task_type=task_type,
            complexity=complexity,  # type: ignore[arg-type]
            required_capabilities=list(capability or []),
            privacy=PrivacyPolicy(privacy),
            budget_policy=BudgetPolicy(budget),
        ),
        persist=False,
    )
    console.print(f"[bold]{plan.reason}[/bold]")
    table = Table(title="Candidate Ranking")
    table.add_column("Provider")
    table.add_column("Model")
    table.add_column("Score")
    table.add_column("Cost")
    for cand in plan.ranked_candidates:
        table.add_row(cand.provider_type, cand.model_id, str(cand.score), cand.cost_classification)
    console.print(table)
    if plan.excluded:
        excl = Table(title="Excluded Models")
        excl.add_column("Provider")
        excl.add_column("Model")
        excl.add_column("Reason")
        for item in plan.excluded:
            excl.add_row(item["provider"], item["model"], item["reason"])
        console.print(excl)


@routing_app.command("explain")
def routing_explain(task_id: str) -> None:
    session = db()
    decisions = InferenceRouter(session).explain_task(task_id)
    if not decisions:
        console.print(f"[yellow]No routing decisions recorded for task {task_id}[/yellow]")
        return
    table = Table(title=f"Routing Decisions for Task {task_id}")
    table.add_column("Time")
    table.add_column("Mode")
    table.add_column("Selected")
    table.add_column("Reason")
    for d in decisions:
        selected = f"{d.selected_provider}:{d.selected_model}" if d.selected_model else "none"
        table.add_row(d.created_at.isoformat(), d.routing_mode, selected, d.selection_reason)
    console.print(table)


@app.command("queue")
def queue_status() -> None:
    session = db()
    runs = (
        session.query(WorkerRun)
        .filter(WorkerRun.execution_status.in_(("queued", "running")))
        .order_by(WorkerRun.created_at.asc())
        .all()
    )
    table = Table(title="Inference Worker Queue")
    table.add_column("Request ID")
    table.add_column("Provider")
    table.add_column("Model")
    table.add_column("Status")
    table.add_column("Retries")
    for r in runs:
        table.add_row(
            r.request_id, r.provider_type, r.model_id, r.execution_status, str(r.retry_count)
        )
    console.print(table)


@usage_app.callback(invoke_without_command=True)
def usage_summary(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    session = db()
    data = UsageTracker(session).summary()
    table = Table(title="Inference Usage Summary")
    table.add_column("Metric")
    table.add_column("Value")
    table.add_row("Total Requests", str(data["total_requests"]))
    table.add_row("Prompt Tokens", str(data["prompt_tokens"]))
    table.add_row("Completion Tokens", str(data["completion_tokens"]))
    table.add_row("Total Tokens", str(data["total_tokens"]))
    table.add_row("Remaining Hosted Quota", "UNKNOWN (not fabricated)")
    console.print(table)


@usage_app.command("providers")
def usage_providers() -> None:
    session = db()
    data = UsageTracker(session).summary()
    table = Table(title="Usage by Inference Provider")
    table.add_column("Provider")
    table.add_column("Requests")
    table.add_column("Total Tokens")
    table.add_column("Avg Duration (s)")
    table.add_column("Remaining Quota")
    for p in data["providers"]:
        table.add_row(
            str(p["provider_type"]),
            str(p["requests"]),
            str(p["total_tokens"]),
            str(p["avg_duration_seconds"] if p["avg_duration_seconds"] is not None else "n/a"),
            "UNKNOWN",
        )
    console.print(table)


@mcp_app.command("serve")
def mcp_serve() -> None:
    """Start the local AgentOS MCP JSON-RPC 2.0 server over stdio."""
    session = db()
    mode = _get_persisted_routing_mode(session)
    cfg = InferenceConfig(default_mode=mode, ollama=OllamaConfig(keep_alive=0))
    adapters = build_default_inference_providers(cfg)
    pool = InferenceWorkerPool(session, adapters, config=cfg)

    async def _run() -> None:
        try:
            await AgentOSMCPServer(session, worker_pool=pool).serve_stdio_async()
        finally:
            for adapter in adapters.values():
                await adapter.close()
            session.close()

    asyncio.run(_run())


@mcp_app.command("config")
def mcp_config(provider: str) -> None:
    """Print stdio MCP client configuration for antigravity, codex, or copilot."""
    import json

    try:
        snippet = generate_mcp_config(provider, backend_cwd=str(Path.cwd()))
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None
    console.print(json.dumps(snippet, indent=2))


def _resolve_active_project(session: Session) -> Project:
    project = session.query(Project).first()
    if project is None:
        project = Project(
            name=Path.cwd().name or "Local AgentOS Project",
            root_path=str(Path.cwd()),
            default_branch="main",
            project_summary="Auto-registered local project",
        )
        session.add(project)
        session.commit()
        session.refresh(project)
    return project


@graph_app.command("status")
def graph_status() -> None:
    session = db()
    project = _resolve_active_project(session)
    sync = (
        session.query(GraphSyncState).filter(GraphSyncState.project_id == project.id).one_or_none()
    )
    table = Table(title=f"Project Graph Status ({project.name})")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Engine", "LadybugDB 0.23.1")
    table.add_row("Revision", str(sync.indexed_revision if sync else 0))
    table.add_row("Nodes", str(sync.node_count if sync else 0))
    table.add_row("Edges", str(sync.edge_count if sync else 0))
    table.add_row("Sync State", sync.pending_sync_state if sync else "not_indexed")
    table.add_row(
        "Last Indexed",
        sync.last_successful_index.isoformat() if sync and sync.last_successful_index else "never",
    )
    console.print(table)


@graph_app.command("index")
def graph_index() -> None:
    session = db()
    project = _resolve_active_project(session)
    store = ProjectGraphStore(project.root_path)
    try:
        result = ProjectIndexer(session, store).index_project(project)
    finally:
        store.close()
    console.print(
        f"Indexed {result['indexed_files']} file(s) "
        f"(skipped {result['skipped_unchanged']} unchanged); "
        f"nodes={result['nodes']} edges={result['edges']} rev={result['revision']}"
    )


@graph_app.command("query")
def graph_query(query: str) -> None:
    session = db()
    project = _resolve_active_project(session)
    store = ProjectGraphStore(project.root_path)
    try:
        rows = store.query_by_text(project.id, query)
    finally:
        store.close()
    table = Table(title=f"Graph Query: {query}")
    table.add_column("Type")
    table.add_column("Name")
    table.add_column("Path")
    for r in rows:
        table.add_row(r["node_type"], r["name"], r["path"])
    console.print(table)


@graph_app.command("rebuild")
def graph_rebuild() -> None:
    session = db()
    project = _resolve_active_project(session)
    store = ProjectGraphStore(project.root_path)
    try:
        result = ProjectIndexer(session, store).index_project(project, full_rebuild=True)
    finally:
        store.close()
    console.print(
        f"Rebuilt graph: nodes={result['nodes']} edges={result['edges']} rev={result['revision']}"
    )


@memory_app.command("status")
def memory_status() -> None:
    session = db()
    project = _resolve_active_project(session)
    pending_props = (
        session.query(MemoryProposal)
        .filter(MemoryProposal.project_id == project.id, MemoryProposal.status == "pending")
        .count()
    )
    pending_outbox = (
        session.query(MemoryOutbox)
        .filter(MemoryOutbox.project_id == project.id, MemoryOutbox.projection_state == "pending")
        .count()
    )
    console.print(
        f"Project: {project.name} | Pending Proposals: {pending_props} | "
        f"Pending Outbox: {pending_outbox}"
    )


@memory_app.command("inspect")
def memory_inspect(target: str = typer.Option(".agentos/memory/PROJECT.md", "--file")) -> None:
    session = db()
    project = _resolve_active_project(session)
    store = MarkdownMemoryStore(project.root_path)
    store.initialize()
    content, digest = store.read_with_hash(target)
    console.print(f"[bold]{target}[/bold] (sha256={digest[:12] if digest else 'missing'})")
    console.print(content or "[dim]Empty[/dim]")


@memory_app.command("task")
def memory_task(task_id: str) -> None:
    session = db()
    project = _resolve_active_project(session)
    store = MarkdownMemoryStore(project.root_path)
    content = store.read_task_memory(task_id)
    if not content:
        console.print(f"[yellow]No task memory recorded for {task_id}[/yellow]")
        return
    console.print(content)


@memory_app.command("propose")
def memory_propose(
    target_file: str = typer.Option(".agentos/memory/DECISIONS.md", "--file"),
    content: str = typer.Argument(..., help="Proposed Markdown content"),
    evidence: str = typer.Option("cli", "--evidence"),
) -> None:
    session = db()
    project = _resolve_active_project(session)
    row = MemoryCoordinator(session).submit_proposal(
        MemoryUpdateProposalInput(
            project_id=project.id,
            target_file=target_file,
            proposed_content=content,
            evidence=evidence,
        )
    )
    console.print(f"Memory proposal {row.id}: {row.status} ({row.proposal_file})")


@memory_app.command("sync")
def memory_sync() -> None:
    session = db()
    project = _resolve_active_project(session)
    store = ProjectGraphStore(project.root_path)
    try:
        res = MemoryCoordinator(session).process_outbox(project.id, graph_store=store)
    finally:
        store.close()
    console.print(f"Outbox synced: processed={res['processed']} failed={res['failed']}")


@memory_app.command("history")
def memory_history() -> None:
    session = db()
    project = _resolve_active_project(session)
    items = MarkdownMemoryStore(project.root_path).list_history()
    if not items:
        console.print("[dim]No archived memory revisions yet.[/dim]")
        return
    for name in items:
        console.print(name)


@context_app.command("inspect")
def context_inspect(task_id: str) -> None:
    session = db()
    task = session.get(Task, task_id)
    if task is None:
        console.print("[red]Task not found[/red]")
        raise typer.Exit(code=1)
    bundle = SessionBootstrapEngine(session).build_bundle(
        project_id=task.project_id,
        task_id=task.id,
    )
    console.print(
        f"ContextBundle checksum={bundle.bundle_checksum[:12]} "
        f"estimated_tokens={bundle.estimated_tokens} "
        f"graph_nodes={len(bundle.graph_context)}"
    )


@app.command("logs")
def logs(
    follow: bool = typer.Option(False, "--follow", help="Follow persisted provider events"),
) -> None:
    session = db()
    events = session.query(ProviderEvent).order_by(ProviderEvent.received_at.desc()).all()
    for event in reversed(events):
        console.print(f"{event.received_at.isoformat()} {event.event_type} {event.payload_json}")
    if follow:
        console.print("[yellow]Follow mode is ready; polling is bounded by this process.[/yellow]")


@app.command("approve")
def approve(
    approval_id: str | None = typer.Argument(None, help="Approval request ID"),
    reject: bool = typer.Option(False, "--reject"),
    list_pending: bool = typer.Option(False, "--list"),
) -> None:
    session = db()
    service = ApprovalService(session)
    expired = service.expire_pending()

    if list_pending:
        if expired:
            console.print(f"Expired {expired} timed-out approval(s)")
        table = Table(title="Pending Approvals")
        table.add_column("ID")
        table.add_column("Session")
        table.add_column("Action")
        table.add_column("Risk")
        table.add_column("Expires")
        for approval in session.query(Approval).filter(Approval.approval_status == "pending").all():
            table.add_row(
                approval.id,
                approval.session_id or "",
                approval.action_description,
                approval.risk_classification,
                approval.expires_at.isoformat() if approval.expires_at else "",
            )
        console.print(table)
        return

    if approval_id is None:
        console.print("Pass an approval ID or use --list")
        raise typer.Exit(code=2)

    approval = service.resolve(approval_id, approved=not reject)
    if approval is None:
        console.print("[red]Approval not found[/red]")
        raise typer.Exit(code=1)
    console.print(f"Approval {approval.id}: {approval.approval_status}")


def _render_provider_group_table(title: str, reports: list[ProviderStatusReport]) -> Table:
    table = Table(title=title)
    table.add_column("Provider")
    table.add_column("ID")
    table.add_column("State")
    table.add_column("Auth Source")
    table.add_column("Eligibility")
    table.add_column("Billing Bucket")
    table.add_column("Detail")
    for report in reports:
        states = [report.connection_state.value]
        for extra in report.additional_states:
            if extra.value not in states:
                states.append(extra.value)
        table.add_row(
            report.display_name,
            report.provider_type,
            ", ".join(states[:3]),
            report.auth_source,
            report.eligibility_status.value,
            report.billing_bucket,
            report.detail,
        )
    return table


def _get_provider_onboarding(session: Session) -> ProviderOnboardingService:
    return ProviderOnboardingService(session)


@providers_app.command("list")
def providers_list_cmd() -> None:
    """List all known coding-agent, inference, and research providers grouped by category."""
    session = db()
    report = asyncio.run(_get_provider_onboarding(session).discover_all())
    console.print(_render_provider_group_table("Senior Coding Agents", report.coding_agents))
    console.print(_render_provider_group_table("Inference Providers", report.inference_providers))
    console.print(
        _render_provider_group_table(
            "Research & Search Providers (Credential Onboarding Only — Execution Phase 3)",
            report.research_providers,
        )
    )
    if report.suggestions:
        console.print("\n[bold]Suggestions[/bold]")
        for suggestion in report.suggestions:
            console.print(f"  - {suggestion}")


@providers_app.command("inspect")
def providers_inspect(provider: str) -> None:
    """Inspect health, capabilities, non-secret credentials metadata, and models."""
    session = db()
    service = _get_provider_onboarding(session)
    try:
        data = asyncio.run(service.inspect_provider(provider))
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None

    desc = data["descriptor"]
    status_info = data["status"]
    assert isinstance(desc, dict) and isinstance(status_info, dict)
    table = Table(title=f"Provider Inspect: {desc['display_name']} ({desc['provider_type']})")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Category", str(desc["category"]))
    table.add_row("Connection State", str(status_info["connection_state"]))
    table.add_row("Authenticated", "yes" if status_info["authenticated"] else "no")
    table.add_row("Healthy", "yes" if status_info["healthy"] else "no")
    table.add_row("Session Ready", "yes" if status_info["session_ready"] else "no")
    table.add_row("Eligibility", str(status_info["eligibility_status"]))
    table.add_row("Billing Bucket", str(status_info["billing_bucket"]))
    table.add_row("Quota", str(status_info["quota_summary"]))
    table.add_row("Auth Source", str(status_info["auth_source"]))
    table.add_row(
        "Execution Implemented",
        "yes" if status_info["execution_implemented"] else "no (deferred Phase 3)",
    )
    table.add_row("Capabilities", str(status_info.get("capabilities_summary", {})))
    table.add_row("Detail", str(status_info.get("detail", "")))
    if desc.get("notes"):
        table.add_row("Notes", str(desc["notes"]))
    console.print(table)

    creds = data["credentials"]
    if isinstance(creds, list) and creds:
        ctable = Table(title="Credential Metadata (Secrets Never Displayed)")
        ctable.add_column("Name")
        ctable.add_column("Ref")
        ctable.add_column("Auth Method")
        ctable.add_column("Status")
        ctable.add_column("Rotations")
        ctable.add_column("In Keychain")
        for c in creds:
            ctable.add_row(
                str(c["credential_name"]),
                str(c["credential_ref"]),
                str(c["auth_method"]),
                str(c["connection_status"]),
                str(c["rotation_count"]),
                "yes" if c["has_secret_in_store"] else "no",
            )
        console.print(ctable)

    models = data["models"]
    if isinstance(models, list) and models:
        mtable = Table(title="Discovered Models")
        mtable.add_column("Model ID")
        mtable.add_column("Context")
        mtable.add_column("Tools")
        mtable.add_column("Structured")
        mtable.add_column("Cost Class")
        for m in models:
            mtable.add_row(
                str(m["model_id"]),
                str(m["context_limit"] or "unknown"),
                str(m["tool_calling"]),
                str(m["structured_output"]),
                str(m["cost_classification"]),
            )
        console.print(mtable)


@credentials_app.command("status")
def credentials_status() -> None:
    """Display OS Keychain verification status and non-secret credential metadata."""
    session = db()
    manager = CredentialManager(session)
    registry = ProviderConnectionRegistry()
    backend = manager.check_backend()

    btable = Table(title="Secure Credential Backend")
    btable.add_column("Field")
    btable.add_column("Value")
    btable.add_row("Platform", backend.platform)
    btable.add_row("Backend", f"{backend.backend_module}.{backend.backend_name}")
    btable.add_row("Secure", "[green]yes[/green]" if backend.is_secure else "[red]no[/red]")
    btable.add_row("Available", "yes" if backend.available else "no")
    btable.add_row("Detail", backend.reason)
    console.print(btable)

    rows = manager.get_status(env_var_map=registry.env_var_map())
    table = Table(title="Stored Credential Metadata (No Secrets Stored in SQLite)")
    table.add_column("Provider")
    table.add_column("Category")
    table.add_column("Field")
    table.add_column("Method")
    table.add_column("Status")
    table.add_column("In Keychain")
    table.add_column("Env Set")
    table.add_column("Rotations")
    for row in rows:
        table.add_row(
            row.provider_type,
            row.category,
            row.credential_name,
            row.auth_method,
            row.connection_status,
            "yes" if row.has_secret_in_store else "no",
            "yes" if row.has_env_fallback else "no",
            str(row.rotation_count),
        )
    console.print(table)


@app.command("connect")
def connect_provider(
    provider: str = typer.Argument(..., help="Provider ID (e.g. groq, gemini, tavily, codex)"),
) -> None:
    """Interactively connect a provider using hidden input stored in macOS Keychain."""
    session = db()
    registry = ProviderConnectionRegistry()
    service = _get_provider_onboarding(session)
    try:
        desc = registry.require(provider)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None

    console.print(f"[bold]Connecting {desc.display_name}.[/bold]")
    if desc.category == ProviderCategory.CODING_AGENT:
        console.print(
            f"{desc.display_name} uses native CLI authentication (tokens are never copied)."
        )
        if desc.native_login_command:
            console.print(f"Native login command: [cyan]{desc.native_login_command}[/cyan]")
        report = asyncio.run(service.connect_provider(desc.provider_type))
        console.print(_render_provider_group_table("Connection Status", [report]))
        return

    if desc.provider_type == "ollama":
        report = asyncio.run(service.connect_provider("ollama"))
        console.print(_render_provider_group_table("Connection Status", [report]))
        return

    backend = service.credentials.check_backend()
    if not backend.is_secure or not backend.available:
        console.print(f"[red]Cannot store credentials: {backend.reason}[/red]")
        raise typer.Exit(code=1)

    secrets: dict[str, str] = {}
    for spec in desc.credential_fields:
        if spec.is_secret:
            console.print(
                f"Enter your {spec.prompt_label}. Input is hidden and will be stored in "
                "macOS Keychain."
            )
            value = typer.prompt(spec.prompt_label, hide_input=True)
        else:
            value = typer.prompt(spec.prompt_label, hide_input=False)
        secrets[spec.credential_name] = value

    try:
        report = asyncio.run(service.connect_provider(desc.provider_type, secrets=secrets))
    except (CredentialValidationError, SecureBackendError, ValueError) as exc:
        console.print(f"[red]{service.credentials.redactor.redact(str(exc))}[/red]")
        raise typer.Exit(code=1) from None
    console.print(_render_provider_group_table("Connection Status", [report]))


@app.command("disconnect")
def disconnect_provider_cmd(
    provider: str = typer.Argument(..., help="Provider ID to disconnect and revoke credentials"),
) -> None:
    """Revoke stored OS Keychain credentials for a provider."""
    session = db()
    service = _get_provider_onboarding(session)
    try:
        report = service.disconnect_provider(provider)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None
    console.print(_render_provider_group_table("Disconnected", [report]))


@app.command("setup")
def setup_cmd(
    non_interactive: bool = typer.Option(
        False,
        "--non-interactive",
        help="Run full discovery and report without interactive prompts",
    ),
) -> None:
    """First-run discovery and optional secure provider onboarding wizard."""
    session = db()
    service = _get_provider_onboarding(session)
    report = asyncio.run(service.discover_all())

    summary = Table(title="AgentOS Setup Environment")
    summary.add_column("Check")
    summary.add_column("Status")
    summary.add_column("Detail")
    summary.add_row("Platform", "ok", report.platform)
    summary.add_row(
        "Secure Keychain",
        "[green]verified[/green]" if report.keychain_status.is_secure else "[red]unavailable[/red]",
        f"{report.keychain_status.backend_module}.{report.keychain_status.backend_name}",
    )
    summary.add_row(
        "Routing Policy",
        report.routing_mode.value,
        f"FREE_ONLY={'enforced' if report.free_only_enforced else 'off'}, "
        f"paid_api={'enabled' if report.paid_api_enabled else 'disabled'}",
    )
    summary.add_row(
        "Ollama Models",
        str(len(report.ollama_models)),
        ", ".join(report.ollama_models) if report.ollama_models else "none discovered",
    )
    console.print(summary)

    console.print(_render_provider_group_table("Senior Coding Agents", report.coding_agents))
    console.print(_render_provider_group_table("Inference Providers", report.inference_providers))
    console.print(
        _render_provider_group_table(
            "Research & Search Providers (Credential Onboarding Only — Execution Phase 3)",
            report.research_providers,
        )
    )

    if report.suggestions:
        console.print("\n[bold]Optional Connection Suggestions[/bold]")
        for suggestion in report.suggestions:
            console.print(f"  - {suggestion}")

    if not non_interactive and console.is_terminal:
        console.print("\n[dim]All providers are optional; AgentOS works with Ollama alone.[/dim]")
        if typer.confirm("Connect a provider now?", default=False):
            choice = typer.prompt("Provider ID to connect (or 'skip')", default="skip").strip()
            if choice and choice.lower() != "skip":
                connect_provider(choice)


@app.command()
def doctor() -> None:
    session = db()
    manager = CredentialManager(session)
    backend = manager.check_backend()
    cfg = InferenceConfig()
    mode = _get_persisted_routing_mode(session)
    service = _get_provider_onboarding(session)
    report = asyncio.run(service.discover_all())

    table = Table(title="AgentOS Doctor")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Evidence")
    table.add_row("Python", "ok", __import__("sys").version.split()[0])
    table.add_row("SQLite", "ok", str(engine.url))
    table.add_row(
        "Secure Keychain",
        "ok" if backend.is_secure else "unavailable",
        f"{backend.backend_module}.{backend.backend_name}",
    )
    table.add_row(
        "FREE_ONLY Policy",
        "enforced" if mode == RoutingMode.FREE_ONLY else mode.value,
        f"paid_api_usage.enabled={cfg.paid_api_usage.enabled}",
    )
    table.add_row(
        "Git", "available" if shutil.which("git") else "missing", shutil.which("git") or ""
    )
    for item in report.coding_agents:
        table.add_row(
            f"Coding: {item.display_name}",
            item.connection_state.value,
            item.detail,
        )
    for item in report.inference_providers:
        table.add_row(
            f"Inference: {item.display_name}",
            item.connection_state.value,
            f"auth={item.auth_source}, eligibility={item.eligibility_status.value}",
        )
    for item in report.research_providers:
        table.add_row(
            f"Research: {item.display_name}",
            item.connection_state.value,
            "deferred_phase_3",
        )
    console.print(table)


def main() -> None:
    app()

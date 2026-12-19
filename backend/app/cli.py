import asyncio
import shutil
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table
from sqlalchemy.orm import Session

from app.core.dag_scheduler import DAGScheduler
from app.core.provider_registry import ProviderRegistry
from app.database.models import (
    Agent,
    Approval,
    Base,
    Project,
    Provider,
    ProviderEvent,
    ProviderTurn,
    Task,
    TaskCheckpoint,
)
from app.database.models import Session as SessionRow
from app.database.session import SessionLocal, engine
from app.providers.discovery import discover_providers
from app.providers.manager import ProviderManager
from app.services.approval_service import ApprovalService
from app.services.message_service import MessageService
from app.services.planner_service import PlannerService

app = typer.Typer(help="AgentOS CLI - local multi-provider engineering orchestrator")
providers_app = typer.Typer(help="Provider discovery and usage")
sessions_app = typer.Typer(help="Persistent provider sessions")
tasks_app = typer.Typer(help="Task graph and reassignment")
app.add_typer(providers_app, name="providers")
app.add_typer(sessions_app, name="sessions")
app.add_typer(tasks_app, name="tasks")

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
    provider: str,
    real: bool = typer.Option(False, "--real", help="Opt in to a real provider smoke turn"),
    cwd: str = typer.Option(None, "--cwd", help="Disposable repository or worktree path"),
) -> None:
    from app.providers.antigravity.adapter import AntigravityACPProvider
    from app.providers.codex.adapter import CodexSDKProvider
    from app.providers.copilot.adapter import CopilotACPProvider

    adapter = {
        "antigravity": AntigravityACPProvider,
        "copilot": CopilotACPProvider,
        "codex": CodexSDKProvider,
    }.get(provider)
    if adapter is None:
        console.print(f"[red]Unknown provider: {provider}[/red]")
        raise typer.Exit(code=2)

    provider_adapter = adapter()

    if real:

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

    async def smoke() -> tuple[str, bool]:
        health = await provider_adapter.health_check()
        authenticated = await provider_adapter.authenticate_status()
        return health.status, authenticated

    health, authenticated = asyncio.run(smoke())
    console.print(f"Health: {health}")
    console.print(f"Authentication: {'yes' if authenticated else 'unknown/no'}")
    if health == "OFFLINE" or not authenticated:
        raise typer.Exit(code=1)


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


@app.command()
def doctor() -> None:
    table = Table(title="AgentOS Doctor")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Evidence")
    table.add_row("Python", "ok", __import__("sys").version.split()[0])
    table.add_row("SQLite", "ok", str(engine.url))
    table.add_row(
        "Git", "available" if shutil.which("git") else "missing", shutil.which("git") or ""
    )
    table.add_row(
        "Codex CLI",
        "missing" if not shutil.which("codex") else "detected",
        shutil.which("codex") or "",
    )
    table.add_row(
        "Copilot CLI",
        "missing" if not shutil.which("copilot") else "detected",
        shutil.which("copilot") or "",
    )
    table.add_row(
        "Antigravity CLI",
        "missing" if not shutil.which("agy") else "detected",
        shutil.which("agy") or "",
    )
    table.add_row("Codex SDK", "not checked", "No real provider smoke test executed")
    console.print(table)


def main() -> None:
    app()

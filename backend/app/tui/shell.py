"""Interactive terminal shell for AgentOS reusing existing services (no web dashboard)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from sqlalchemy.orm import Session

from app.core.dag_scheduler import DAGScheduler
from app.core.provider_registry import ProviderRegistry
from app.database.models import (
    Agent,
    Approval,
    AuditLog,
    IntegrationProposal,
    Project,
    Provider,
    Task,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.inference.config import InferenceConfig
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import RoutingMode
from app.inference.usage_tracker import UsageTracker
from app.services.approval_service import ApprovalService
from app.services.planner_service import PlannerService
from app.workspaces.proposals import IntegrationProposalService

SLASH_COMMANDS: tuple[str, ...] = (
    "/help",
    "/status",
    "/providers",
    "/models",
    "/agents",
    "/sessions",
    "/tasks",
    "/queue",
    "/usage",
    "/cost",
    "/routing",
    "/mode",
    "/plan",
    "/run",
    "/pause",
    "/resume",
    "/approve",
    "/deny",
    "/diff",
    "/verify",
    "/graph",
    "/memory",
    "/compact",
    "/clear",
    "/exit",
)


def _current_git_branch(root: Path) -> str:
    if not shutil.which("git") or not (root / ".git").exists():
        return "no-git"
    proc = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip() or "detached"


def _memory_summary() -> str:
    try:
        proc = subprocess.run(
            ["vm_stat"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
        if proc.returncode == 0:
            free = None
            for line in proc.stdout.splitlines():
                if line.startswith("Pages free:"):
                    digits = "".join(ch for ch in line if ch.isdigit())
                    if digits:
                        free = int(digits) * 16384 / (1024 * 1024)
            if free is not None:
                return f"{free:.0f} MB free (8 GB class)"
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


class AgentOSTerminal:
    """Original interactive coding terminal backed by AgentOS SQLite & orchestration services."""

    def __init__(
        self,
        db: Session,
        *,
        console: Console | None = None,
        project_root: Path | None = None,
    ) -> None:
        self.db = db
        self.console = console or Console()
        self.project_root = (project_root or Path.cwd()).resolve()
        self.history: list[dict[str, str]] = []
        self.compacted_summary: str = ""
        self.active_mode: RoutingMode = self._load_routing_mode()

    def _load_routing_mode(self) -> RoutingMode:
        latest = (
            self.db.query(AuditLog)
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

    def _ensure_project(self, summary: str = "Interactive AgentOS session") -> Project:
        project = self.db.query(Project).first()
        if project is None:
            project = Project(
                name=self.project_root.name or "AgentOS Project",
                root_path=str(self.project_root),
                default_branch=_current_git_branch(self.project_root) or "main",
                project_summary=summary,
            )
            self.db.add(project)
            self.db.commit()
            self.db.refresh(project)
        return project

    def render_banner(self) -> None:
        project = self.db.query(Project).first()
        proj_name = project.name if project else self.project_root.name
        branch = _current_git_branch(Path(project.root_path) if project else self.project_root)
        active_sessions = (
            self.db.query(SessionRow)
            .filter(SessionRow.status.in_(("created", "running", "blocked")))
            .count()
        )
        queued_runs = (
            self.db.query(WorkerRun)
            .filter(WorkerRun.execution_status.in_(("queued", "running")))
            .count()
        )
        coding_providers = [
            p.provider_type
            for p in self.db.query(Provider).all()
            if (p.capabilities_json or {}).get("category") != "inference"
        ]
        inference_providers = [
            p.provider_type
            for p in self.db.query(Provider).all()
            if (p.capabilities_json or {}).get("category") == "inference"
        ]
        current_task = (
            self.db.query(Task)
            .filter(Task.status.in_(("RUNNING", "READY", "QUEUED")))
            .order_by(Task.created_at.desc())
            .first()
        )
        cfg = InferenceConfig(default_mode=self.active_mode)
        budget = "paid=DISABLED (free-first)" if not cfg.paid_api_usage.enabled else "paid=ENABLED"
        body = (
            f"[bold cyan]Project:[/bold cyan] {proj_name}   "
            f"[bold cyan]Branch:[/bold cyan] {branch}\n"
            f"[bold cyan]Coding Agents:[/bold cyan] "
            f"{', '.join(coding_providers) or 'none registered'}\n"
            f"[bold cyan]Inference Workers:[/bold cyan] "
            f"{', '.join(inference_providers) or 'ollama/groq/gemini (run /models)'}\n"
            f"[bold cyan]Active Sessions:[/bold cyan] {active_sessions}   "
            f"[bold cyan]Worker Queue:[/bold cyan] {queued_runs}\n"
            f"[bold cyan]Routing Mode:[/bold cyan] {self.active_mode.value}   "
            f"[bold cyan]API Budget:[/bold cyan] {budget}\n"
            f"[bold cyan]Memory:[/bold cyan] {_memory_summary()}\n"
            f"[bold cyan]Current Task:[/bold cyan] "
            f"{current_task.name if current_task else 'idle'}"
        )
        self.console.print(
            Panel(body, title="AgentOS Interactive Engineering Terminal", border_style="cyan")
        )
        self.console.print("[dim]Type an objective, or /help for commands, /exit to quit.[/dim]")

    def handle_line(self, line: str) -> bool:
        """Process one input line or slash command. Returns False when exiting."""
        stripped = line.strip()
        if not stripped:
            return True
        if stripped.startswith("/"):
            return self._handle_slash(stripped)

        self.history.append({"role": "user", "content": stripped})
        self._plan_and_report(stripped)
        return True

    def _plan_and_report(self, objective: str) -> None:
        project = self._ensure_project(objective)
        plan = PlannerService(self.db).create_plan(objective)
        tasks = PlannerService(self.db).persist(project, plan)
        table = Table(title=f"Planned DAG ({len(tasks)} tasks)")
        table.add_column("ID")
        table.add_column("Task")
        table.add_column("Role")
        table.add_column("Depends On")
        for planned in plan.tasks:
            table.add_row(
                planned.id,
                planned.name,
                planned.role,
                ", ".join(planned.dependencies) or "none",
            )
        self.console.print(table)
        self.history.append(
            {"role": "assistant", "content": f"Planned {len(tasks)} tasks for: {objective}"}
        )

    def _handle_slash(self, command: str) -> bool:
        parts = command.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/exit":
            self.console.print("[dim]Session state persisted in SQLite. Goodbye.[/dim]")
            return False

        if cmd == "/help":
            self.console.print("[bold]Available commands:[/bold] " + "  ".join(SLASH_COMMANDS))
            return True

        if cmd == "/clear":
            self.console.clear()
            self.render_banner()
            return True

        if cmd == "/compact":
            if self.history:
                self.compacted_summary = (
                    f"{len(self.history)} turns compacted; last={self.history[-1]['content'][:120]}"
                )
                self.history = self.history[-2:]
                self.console.print(f"[green]Context compacted:[/green] {self.compacted_summary}")
            else:
                self.console.print("[dim]Nothing to compact.[/dim]")
            return True

        if cmd == "/status":
            self.render_banner()
            return True

        if cmd == "/providers":
            table = Table(title="Providers (Coding & Inference)")
            table.add_column("Type")
            table.add_column("Category")
            table.add_column("Health")
            table.add_column("Auth")
            for p in self.db.query(Provider).order_by(Provider.provider_type.asc()).all():
                cat = (
                    "inference"
                    if (p.capabilities_json or {}).get("category") == "inference"
                    else "coding"
                )
                table.add_row(p.provider_type, cat, p.health_status, p.authentication_status)
            self.console.print(table)
            return True

        if cmd == "/models":
            models = InferenceModelRegistry(self.db).list_models(enabled_only=False)
            table = Table(title="Inference Models")
            table.add_column("Provider")
            table.add_column("Model")
            table.add_column("Location")
            table.add_column("Cost")
            for m in models:
                table.add_row(
                    m.provider_type, m.model_id, m.execution_location, m.cost_classification.value
                )
            self.console.print(table)
            return True

        if cmd == "/agents":
            table = Table(title="Agent Hierarchy Activity")
            table.add_column("Layer")
            table.add_column("Agent/Provider")
            table.add_column("Status")
            table.add_row("L0", "chief_orchestrator", "active")
            for p_name in ("codex", "antigravity", "copilot"):
                row = self.db.query(Provider).filter(Provider.provider_type == p_name).one_or_none()
                table.add_row("L1", p_name, row.health_status if row else "UNREGISTERED")
            for p_name in ("ollama", "groq", "gemini"):
                row = self.db.query(Provider).filter(Provider.provider_type == p_name).one_or_none()
                table.add_row("L2", p_name, row.health_status if row else "UNCONFIGURED")
            for a in self.db.query(Agent).all():
                table.add_row("role", a.logical_role, "enabled" if a.enabled else "disabled")
            self.console.print(table)
            return True

        if cmd == "/sessions":
            table = Table(title="Sessions")
            table.add_column("ID")
            table.add_column("Status")
            table.add_column("Task")
            for s in self.db.query(SessionRow).order_by(SessionRow.created_at.desc()).all():
                table.add_row(s.id, s.status, s.task_id or "")
            self.console.print(table)
            return True

        if cmd == "/tasks":
            table = Table(title="Tasks")
            table.add_column("ID")
            table.add_column("Name")
            table.add_column("Status")
            table.add_column("Parent")
            for t in self.db.query(Task).order_by(Task.created_at.desc()).all():
                table.add_row(t.id, t.name, t.status, t.parent_task_id or "")
            self.console.print(table)
            return True

        if cmd == "/queue":
            runs = (
                self.db.query(WorkerRun)
                .filter(WorkerRun.execution_status.in_(("queued", "running")))
                .all()
            )
            self.console.print(f"Queued/active worker runs: {len(runs)}")
            for r in runs:
                self.console.print(
                    f"  {r.request_id} {r.provider_type}:{r.model_id} [{r.execution_status}]"
                )
            return True

        if cmd in {"/usage", "/cost"}:
            data = UsageTracker(self.db).summary()
            self.console.print(
                f"Requests={data['total_requests']} TotalTokens={data['total_tokens']} "
                "PaidAPI=DISABLED RemainingHostedQuota=UNKNOWN"
            )
            return True

        if cmd == "/routing":
            self.console.print(f"Active routing mode: [bold]{self.active_mode.value}[/bold]")
            if arg:
                decisions = InferenceRouter(self.db).explain_task(arg)
                for d in decisions:
                    self.console.print(f"  {d.selection_reason}")
            return True

        if cmd == "/mode":
            if not arg:
                self.console.print(f"Current mode: {self.active_mode.value}")
                return True
            try:
                selected = RoutingMode(arg.lower())
            except ValueError:
                valid = ", ".join(m.value for m in RoutingMode)
                self.console.print(f"[red]Invalid mode '{arg}'. Valid: {valid}[/red]")
                return True
            self.active_mode = selected
            self.db.add(
                AuditLog(
                    actor_type="user",
                    actor_id="tui",
                    action="routing_mode_changed",
                    resource_type="inference_config",
                    resource_id="default",
                    result=selected.value,
                    metadata_json={"mode": selected.value},
                )
            )
            self.db.commit()
            self.console.print(f"Routing mode updated to [bold]{selected.value}[/bold]")
            return True

        if cmd == "/plan":
            if not arg:
                self.console.print("Usage: /plan <objective>")
                return True
            self._plan_and_report(arg)
            return True

        if cmd == "/run":
            project = self.db.query(Project).first()
            if project is None:
                self.console.print("[yellow]No project found. Run /plan first.[/yellow]")
                return True
            ProviderRegistry(self.db).ensure_mock_providers()
            results = asyncio.run(
                DAGScheduler(self.db, provider_types={"mock-a", "mock-b"}).run(project.id)
            )
            self.console.print(f"Executed {len(results)} task(s) (mock default).")
            return True

        if cmd == "/pause" and arg:
            try:
                t = DAGScheduler(self.db).pause(arg)
                self.console.print(f"Task {t.id}: {t.status}")
            except ValueError as exc:
                self.console.print(f"[red]{exc}[/red]")
            return True

        if cmd == "/resume" and arg:
            try:
                t = DAGScheduler(self.db).resume(arg)
                self.console.print(f"Task {t.id}: {t.status}")
            except ValueError as exc:
                self.console.print(f"[red]{exc}[/red]")
            return True

        if cmd == "/approve" and arg:
            approval = ApprovalService(self.db).resolve(arg, approved=True, resolved_by="tui")
            if approval is not None:
                self.console.print(f"Approval {approval.id}: {approval.approval_status}")
            else:
                try:
                    prop = IntegrationProposalService(self.db).approve(arg, actor="tui")
                    self.console.print(f"Proposal {prop.id}: {prop.status}")
                except Exception as exc:
                    self.console.print(f"[red]{exc}[/red]")
            return True

        if cmd == "/deny" and arg:
            approval = ApprovalService(self.db).resolve(arg, approved=False, resolved_by="tui")
            if approval is not None:
                self.console.print(f"Approval {approval.id}: {approval.approval_status}")
            else:
                try:
                    prop = IntegrationProposalService(self.db).reject(arg, actor="tui")
                    self.console.print(f"Proposal {prop.id}: {prop.status}")
                except Exception as exc:
                    self.console.print(f"[red]{exc}[/red]")
            return True

        if cmd == "/diff":
            if arg:
                proposal = self.db.get(IntegrationProposal, arg)
                if proposal is None:
                    self.console.print("[red]Proposal not found[/red]")
                else:
                    self.console.print(proposal.diff_text or "[dim]No diff[/dim]")
            else:
                proposals = IntegrationProposalService(self.db).list_proposals()
                self.console.print(f"Integration proposals: {len(proposals)}")
                for p in proposals[:5]:
                    self.console.print(
                        f"  {p.id} {p.source_branch}->{p.target_branch} [{p.status}]"
                    )
            return True

        if cmd == "/verify":
            pending = self.db.query(Approval).filter(Approval.approval_status == "pending").count()
            proposals = IntegrationProposalService(self.db).list_proposals()
            self.console.print(
                f"Verification summary: {len(proposals)} proposals, {pending} pending approvals"
            )
            return True

        if cmd == "/graph":
            from app.database.models import GraphSyncState

            sync = self.db.query(GraphSyncState).first()
            if sync is None:
                self.console.print(
                    "[dim]Graph not indexed yet. Run `python -m app graph index`.[/dim]"
                )
            else:
                self.console.print(
                    f"Graph: nodes={sync.node_count} edges={sync.edge_count} "
                    f"rev={sync.indexed_revision} state={sync.pending_sync_state}"
                )
            return True

        if cmd == "/memory":
            from app.database.models import MemoryOutbox, MemoryProposal

            props = self.db.query(MemoryProposal).filter(MemoryProposal.status == "pending").count()
            outbox = (
                self.db.query(MemoryOutbox)
                .filter(MemoryOutbox.projection_state == "pending")
                .count()
            )
            self.console.print(f"Memory: pending_proposals={props} pending_outbox={outbox}")
            return True

        self.console.print(f"[yellow]Unknown command: {cmd}. Type /help.[/yellow]")
        return True

    def run_loop(self, input_fn: Callable[[str], str] | None = None) -> None:
        self.render_banner()
        reader = input_fn or input
        while True:
            try:
                raw = reader("agentos> ")
                if raw.strip() == '"""':
                    lines: list[str] = []
                    while True:
                        nxt = reader("... ")
                        if nxt.strip() == '"""':
                            break
                        lines.append(nxt)
                    raw = "\n".join(lines)
            except KeyboardInterrupt:
                self.console.print("\n[dim]Interrupted. Type /exit to quit.[/dim]")
                continue
            except EOFError:
                break
            if not self.handle_line(raw):
                break

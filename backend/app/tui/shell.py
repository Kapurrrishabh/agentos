"""The interactive AgentOS terminal. It calls the AgentOS services directly."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import traceback
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.dag_scheduler import OBJECTIVE_ROLE, DAGScheduler
from app.core.resources import AdaptiveResourceManager, default_free_memory_mb
from app.core.roles import REVIEWER_ROLES
from app.core.task_state import transition_task
from app.credentials.registry import ProviderConnectionRegistry
from app.database.models import (
    Agent,
    Approval,
    AuditLog,
    GraphSyncState,
    IntegrationProposal,
    MemoryProposal,
    Project,
    Provider,
    Task,
    TaskCheckpoint,
    TaskStatus,
    WorkerRun,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.database.session import create_session_factory
from app.inference.config import InferenceConfig
from app.inference.free_models import is_api_senior, senior_names
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter, could_be_used, explained
from app.inference.schemas.capability import RoutingMode
from app.memory.context_files import FILES, ContextFiles
from app.memory.projector import Projector, update_memory
from app.observability.logger import log_event
from app.observability.performance import SENIOR_ONLY, is_senior_only, measure
from app.orchestration.contract import contract_of
from app.orchestration.intent import is_small_talk
from app.orchestration.parts import with_readable_parts
from app.orchestration.reasoning import ReasoningProfile, resolve_reasoning_profile
from app.orchestration.tree import readable_plan, tree_of
from app.paths import resolve_app_paths
from app.routing.coding_agent_router import (
    CodingAgentRoutePlan,
)
from app.routing.senior_pool import CONNECTION_WAIT, SeniorPool
from app.security.file_policy import steers
from app.security.git import run_git
from app.security.policy_config import PolicyConfig, PolicyConfigError, is_authority_widening
from app.security.redaction import SecretRedactor
from app.services.approval_service import ApprovalService
from app.services.coding_run_service import (
    CODING_AGENTS,
    CodingRunError,
    CodingRunResult,
    CodingRunService,
    can_change_files,
    is_read_only_task,
    plain_step_name,
)
from app.services.companion_steps import companion_steps, may_be_named, suggested_scope
from app.services.correction import (
    failed_check_output,
    has_conflicts,
    reopen_for_correction,
)
from app.services.delegated_step_service import (
    FREE_COSTS,
    DelegatedStepResult,
    DelegatedStepService,
    ask_again,
    fold_into_next_steps,
    is_draft_step,
    suits_free_layer,
)
from app.services.id_lookup import IdLookupError, resolve_record, short_id
from app.services.message_service import MessageService
from app.services.mock_run import rehearse
from app.services.outcomes import about_result
from app.services.project_service import repository_problem
from app.services.review_state import (
    latest_proposal,
    proposal_under_review,
    review_notice,
)
from app.services.security_flag import flagged, without_all_clear
from app.tui.commands import (
    COMMANDS,
    COMMANDS_BY_NAME,
    GROUPS,
    SLASH_COMMANDS,
    UsageError,
    parse_arguments,
)
from app.tui.guided import WAITING, GuidedWork
from app.tui.progress import RunProgress
from app.tui.prompt import PromptResult, TerminalPromptDriver
from app.tui.render import PlainTable, make_console, print_answer, print_diff, visible
from app.tui.stopping import is_stopping, now_blocking, run_to_the_end, while_blocking
from app.workforce.manager import WorkerRecord
from app.workforce.orchestrator import ChiefOrchestrator
from app.workforce.parallel import ParallelWorkforceRunner
from app.workforce.permissions import PermissionMode
from app.workforce.workflows import WorkflowTemplate
from app.workspaces.integration import GitIntegrationError, MainBranchProtectionError
from app.workspaces.proposals import (
    IntegrationProposalService,
    InvalidProposalTransitionError,
    ProposalError,
    UnverifiedProposalError,
    checks_wait_for_person,
    missing_programs,
)

__all__ = ["SLASH_COMMANDS", "AgentOSTerminal"]

ACTIVE_WORKER_STATES = frozenset({"assigned", "running", "active"})
FINISHED_TASK_STATES = frozenset({TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value})
_NOT_AN_OBJECTIVE = frozenset(
    "y n yes no ok okay q quit exit help continue next go run stop cancel thanks".split()
)
# From here on it is worth asking whether an agent can work earlier than it said.
LONG_WAIT = timedelta(hours=2)
# With less than this share of its quota an agent would stop in the middle of a step.
ENOUGH_QUOTA = 0.02
SMALL_TALK = (
    "Hello! I work on whatever is in this folder: texts, data, videos or programs. Tell me what "
    "you want done, for example: Write a post about ... Type / to see all commands."
)
FREE_ANSWER_WARNING = (
    "A free model wrote this and it can be wrong. AgentOS only checked that the files and names "
    "in it exist."
)
GENERAL_ANSWER_WARNING = "A free model wrote this and it can be wrong. Nobody has checked it."
NO_CHECKS = (
    "No checks are set up. To have AgentOS run your tests, add them to .agentos.json in the "
    'project: {"verification": {"tests": "python3 -m unittest discover -s tests"}}'
)
_SHELL_COMMANDS = {
    "/run": "agentos tasks execute",
    "/resume": "agentos tasks execute",
    "/dag": "agentos tasks graph",
    "/diff": "agentos integration diff",
    "/verify": "agentos integration verify",
    "/approve": "agentos integration approve",
    "/apply": "agentos integration apply",
    "/deny": "agentos integration reject",
    "/connect": "agentos connect",
    "/allow": "agentos models allow",
}
_STOPPED = frozenset(
    {
        TaskStatus.FAILED.value,
        TaskStatus.INTERRUPTED.value,
        TaskStatus.PAUSED.value,
        TaskStatus.BLOCKED.value,
    }
)
PROPOSAL_ERRORS = (
    ProposalError,
    InvalidProposalTransitionError,
    GitIntegrationError,
    MainBranchProtectionError,
    ValueError,
)


def _confirm_tui_ask_action(prompt_text: str) -> bool:
    """Ask the person at the terminal. No terminal, no answer or an unclear answer means no."""
    try:
        driver = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout)
    except (OSError, ValueError):
        return False
    return driver.confirm_ask(prompt_text)


def _current_git_branch(root: Path) -> str:
    if not (root / ".git").exists():
        return "no-git"
    return run_git(root, "branch", "--show-current", check=False).stdout.strip() or "detached"


def _memory_summary() -> str:
    available = default_free_memory_mb()
    return "unknown" if available is None else f"{available:.0f} MB available"


_ANOTHER_AGENT_CAN_HELP = frozenset(
    {"AGENT_UNAVAILABLE", "AGENT_ERROR", "WEAK_ANSWER", "NO_OUTPUT"}
)


_STAYS_ON_THIS_MAC = frozenset({RoutingMode.LOCAL, RoutingMode.LOCAL_ONLY})


class AgentOSTerminal(GuidedWork):
    """Interactive coding terminal backed by the AgentOS database and services."""

    def __init__(
        self,
        db: Session,
        *,
        console: Console | None = None,
        project_root: Path | None = None,
        policy_service: object | None = None,
    ) -> None:
        from app.security.policy_service import PolicyService

        self.db = db
        self.console = console or make_console()
        self.history: list[dict[str, str]] = []
        self.compacted_summary: str = ""
        svc = policy_service if policy_service is not None else PolicyService()
        self.policy_service: Any = svc
        self.policy, self.policy_warning = self.policy_service.load_with_status()
        self._has_persisted_policy = bool(
            self.policy_service.policy_path.exists() and self.policy_warning is None
        )
        if self.policy_warning is not None:
            self.console.print(
                f"[yellow]Policy warning ({self.policy_warning}): "
                "using fail-closed secure defaults (FREE_ONLY, ASK).[/yellow]"
            )
        self.active_mode: RoutingMode = self._load_routing_mode()
        self.orchestrator = ChiefOrchestrator(
            db,
            project_root=project_root or Path.cwd(),
            permission_mode=PermissionMode(self.policy.permission_mode),
            reasoning_profile=ReasoningProfile.BALANCED,
        )
        self.project_root = self.orchestrator.project_root
        # Claim the single-binding mode authority strictly for this TUI control plane;
        # never expose self._mode_authority to orchestrator, workers, providers, or MCP.
        self._mode_authority = self.orchestrator.permission_guard.claim_control_plane_authority(
            origin="tui_control_plane"
        )
        self._draft_workflow: WorkflowTemplate | None = None
        # One for everything this terminal runs, so that limits hold across steps and planes.
        self.resources = AdaptiveResourceManager()
        self._from_shell = False  # True for `agentos run` and `agentos tasks execute`.
        self._failed_to_start = False  # The last run of an agent could not begin.
        self._local_models_checked = False
        self._quota_seen: set[str] = set()
        self._objective_id: str | None = None
        self._free_answer_id: str | None = None
        # Agents that reported a used-up quota or a missing sign-in in this session.
        self._recover()

    # -- startup ---------------------------------------------------------------------------

    def _load_routing_mode(self) -> RoutingMode:
        # PolicyConfig is the only source of policy. Audit rows are history and change nothing.
        if self.policy_warning is not None:
            return RoutingMode.FREE_ONLY
        try:
            return RoutingMode(self.policy.routing_mode.lower())
        except ValueError:
            return InferenceConfig().default_mode

    @property
    def project(self) -> Project | None:
        """The project for this folder. Never another project that happens to exist."""
        # The root was resolved at the start; asking Git again for every use is slow.
        root = str(self.project_root)
        return self.db.query(Project).filter(Project.root_path == root).one_or_none()

    def _recover(self) -> None:
        """Bring back workers and settle work that a crash or closed window left behind."""
        project = self.project
        if project is None:
            return
        interrupted = self.orchestrator.workforce.recover_orphaned_running_tasks(project.id)
        self.orchestrator.workforce.rehydrate_from_db(project.id)
        MessageService(self.db).recover_interrupted()
        self._settle_proposals(project)
        if Projector(self.db, project).waiting():
            self._update_memory(project)
        for task in interrupted:
            log_event("task_interrupted", component="terminal", fields={"task_id": task.id})
            self._say(
                f"Task {short_id(task.id)} was interrupted. Continue it with "
                f"/resume {short_id(task.id)}.",
                style="yellow",
            )

    def _settle_proposals(self, project: Project) -> None:
        try:
            settled = IntegrationProposalService(self.db).settle_interrupted(project.id)
        except PROPOSAL_ERRORS:
            return  # Another window is at work on it.
        for row in IntegrationProposalService(self.db).note_undone_merges(project):
            said = row.error_message or "is in the project again"
            self._say(f"Proposal {short_id(row.id)}: {said}.", style="yellow")
        for row in settled:
            identifier = short_id(row.id)
            if row.status == "MERGED":
                task = self.db.get(Task, row.task_id)
                if task is not None:
                    self.orchestrator.workflows.sync_objective(task)
                self._say(f"Proposal {identifier} had been merged before AgentOS stopped.")
            elif "still open" in (row.error_message or ""):
                self._say(f"Proposal {identifier}: {row.error_message}.", style="yellow")
            elif row.status == "CHECKS_FAILED":
                self._hint(f"The checks of proposal {identifier} were interrupted. Run them again: "
                           f"/verify {identifier}", style="yellow")
            else:
                self._hint(f"The merge of proposal {identifier} was interrupted, and nothing was "
                           f"merged. Approve it again: /approve {identifier}", style="yellow")

    def _update_memory(self, project: Project) -> None:
        """Bring the shared project memory up to date, also after a crash or a locked graph."""
        report = update_memory(self.db, project)
        if report.failed:
            self._say(
                f"{report.failed} update(s) of the project memory failed. "
                "See `agentos memory status`.",
                style="yellow",
            )

    def _say(self, message: str, *, style: str = "", copyable: bool = False) -> None:
        """Print text literally. Names, paths and errors may contain [brackets].

        ``copyable`` text is never broken into lines, so a command in it can be copied whole.
        """
        self.console.print(Text(visible(message), style=style), soft_wrap=copyable)

    def _hint(self, message: str, *, style: str = "") -> None:
        """Tell the user what to type next, in the words of the program they are using."""
        self._say(self._commands_for_shell(message), style=style, copyable=True)

    def _commands_for_shell(self, message: str) -> str:
        if not self._from_shell:
            return message
        for typed, command in _SHELL_COMMANDS.items():
            message = re.sub(rf"(?<![\w/]){typed}\b", command, message)
        return message

    def _error(self, message: object) -> None:
        self._say(SecretRedactor().redact_text(str(message)), style="red", copyable=True)

    def _table(self, title: str, *columns: str) -> PlainTable:
        table = PlainTable(title=title, title_justify="left")
        for index, column in enumerate(columns):
            # The first column is an ID. Cutting an ID in half makes it useless.
            table.add_column(column, no_wrap=index == 0 or column == "Task", overflow="fold")
        return table

    def render_banner(self) -> None:
        project = self.project
        open_sessions = queued = 0
        current = None
        if project is not None:
            open_sessions = (
                self.db.query(SessionRow)
                .filter(
                    SessionRow.project_id == project.id,
                    SessionRow.status.in_(("created", "running", "blocked")),
                )
                .count()
            )
            queued = (
                self.db.query(WorkerRun)
                .join(Task, WorkerRun.task_id == Task.id)
                .filter(
                    Task.project_id == project.id,
                    WorkerRun.execution_status.in_(("queued", "running")),
                )
                .count()
            )
            current = (
                self.db.query(Task)
                .filter(
                    Task.project_id == project.id,
                    Task.status == "RUNNING",
                    Task.role_required != OBJECTIVE_ROLE,
                )
                .order_by(Task.created_at.asc())
                .first()
            ) or self._next_task(project, None)
        pool = SeniorPool(self.db)
        coding = [
            name + (f" (again {until.astimezone():%d %b %H:%M})" if until else "")
            for name in self._agents()
            if self._installed(name)
            for until in (pool.unavailable_until(name),)
        ]
        models = InferenceModelRegistry(self.db).list_models()
        usable = {m.provider_type for m in models if m.cost_classification in FREE_COSTS}
        inference = sorted(usable) + [
            f"{name} (no model allowed yet)"
            for name in sorted({m.provider_type for m in models} - usable)
        ]
        workers = self.orchestrator.workforce.list_workers()
        active = sum(worker.status in ACTIVE_WORKER_STATES for worker in workers)
        policy_note = f" ({self.policy_warning})" if self.policy_warning else ""
        next_task = f"{short_id(current.id)} {plain_step_name(current)}" if current else "none"
        rows = (
            ("Project", project.name if project else f"{self.project_root.name} (new)"),
            ("Branch", _current_git_branch(self.project_root)),
            ("Permission", f"{self.orchestrator.permission_guard.mode.value}{policy_note}"),
            ("Routing", f"{self.active_mode.value}, paid APIs off"),
            ("Reasoning", self.orchestrator.reasoning_profile.value),
            ("Coding agents", ", ".join(coding) or "none installed (see `agentos doctor`)"),
            ("Free models", ", ".join(inference) or "none found (optional)"),
            ("Workforce", f"{active} active, {len(workers) - active} earlier, {queued} queued"),
            ("Open sessions", str(open_sessions)),
            ("Memory", _memory_summary()),
            ("Next task", next_task),
        )
        body = Text()
        for index, (label, value) in enumerate(rows):
            body.append(f"{label}: ", style="bold cyan")
            body.append(value + ("\n" if index < len(rows) - 1 else ""))
        self.console.print(
            Panel(body, title="AgentOS Interactive Engineering Terminal", border_style="cyan")
        )
        self._say("Type an objective, /help for commands, or /exit to quit.", style="dim")

    # -- input -----------------------------------------------------------------------------

    def handle_line(self, line: str) -> bool:
        """Process one input line or slash command. Returns False when exiting."""
        stripped = line.strip()
        if not stripped:
            return True
        self._seen_change = ("", False)  # Whatever is decided from here on is shown again first.
        if stripped.startswith("/"):
            return self._handle_slash(stripped)
        if stripped.lower().rstrip(".!?") in _NOT_AN_OBJECTIVE:
            # A late answer to a question must not plan, and later pay for, a whole feature.
            self._say("Nothing is waiting for an answer. Type what you want done, or /help.")
            return True
        if is_small_talk(stripped):
            self._say(SMALL_TALK)
            return True
        if self.guided:
            if stripped == "?":
                self._shortcuts()
                return True
            stripped = self._without_marks(stripped)
            if not self._really_meant(stripped) or not self._waiting_changes_first():
                return True
            if not self._has_history():
                return True
            stripped, way = self._about_the_last(stripped)
        else:
            way = None
        self.history.append({"role": "user", "content": stripped})
        planned = self._plan_and_report(stripped, workflow_id=way)
        if self.guided and repository_problem(self.project_root) is None:
            self._work_through(set(planned))
        return True

    def _handle_slash(self, command: str) -> bool:
        name, _, argument = command.partition(" ")
        name = name.lower()
        if name == "/exit":
            self._say(
                "Tasks, sessions and proposals are saved. Input history from this window and the "
                "reasoning profile are not kept."
            )
            return False
        if name not in COMMANDS_BY_NAME and self.guided and len(name) > 2:
            meant = [known for known in SLASH_COMMANDS if known.startswith(name)]
            if len(meant) == 1:
                return self._handle_slash(f"{meant[0]} {argument}".rstrip())
            if meant:
                self._say(f"Did you mean {' or '.join(meant)}?", style="yellow")
                return True
        handler: Callable[[str], None] | None = getattr(self, f"_cmd_{name[1:]}", None)
        if handler is None or name not in COMMANDS_BY_NAME:
            self._say(f"Unknown command: {name}. Type /help.", style="yellow")
            return True
        before = {row.id for row in self._open_changes()} if self.guided else set()
        try:
            handler(argument.strip())
            if self.guided:
                self._after_command(name, argument, before)
        except UsageError as exc:
            spec = COMMANDS_BY_NAME[name]
            detail = f"{exc} " if str(exc) else ""
            self._say(f"{detail}Usage: {spec.name} {spec.usage}".rstrip(), style="yellow")
        except (IdLookupError, CodingRunError) as exc:
            code = getattr(exc, "code", None)
            self._error(f"{code}: {exc}" if code else exc)
        return True

    def _completion_values(self, command: str) -> Iterable[str]:
        """Suggest values for a command's argument."""
        project = self.project
        if command == "/help":
            return [name.removeprefix("/") for name in SLASH_COMMANDS]
        if command == "/permission":
            return [mode.value for mode in PermissionMode]
        if command == "/mode":
            return [mode.value for mode in RoutingMode]
        if command == "/reasoning":
            return [profile.value for profile in ReasoningProfile]
        if command in {"/connect", "/allow"}:
            return [item.provider_type for item in ProviderConnectionRegistry().list_all()]
        if command == "/workflow":
            saved = self.orchestrator.workflows.list_workflows()
            return ["save", "discard", *(item.id for item in saved)]
        if project is None:
            return []
        if command in {"/diff", "/verify", "/approve", "/deny", "/apply"}:
            rows = IntegrationProposalService(self.db).list_proposals(project_id=project.id)
            return [short_id(row.id) for row in rows]
        if command in {"/resume", "/pause", "/cancel", "/scope", "/run", "/routing"}:
            tasks = self.db.query(Task).filter(Task.project_id == project.id).all()
            ids = [short_id(t.id) for t in tasks if t.role_required != OBJECTIVE_ROLE]
            if command == "/run":
                return [*self._agents(), "--scope", "--senior", "--mock", *ids]
            return ids
        if command in {"/worker", "/logs"}:
            return [w.worker_id for w in self.orchestrator.workforce.list_workers()]
        return []

    def run_loop(self, input_fn: Callable[[str], str] | None = None) -> None:
        driver = TerminalPromptDriver(
            slash_commands=SLASH_COMMANDS,
            complete_values=self._completion_values,
            history_path=resolve_app_paths().root_dir / "terminal_history",
            input_fn=input_fn,
            summaries={command.name: command.summary for command in COMMANDS},
            files=self._project_files,
            status=self._status_parts,
            on_mode_key=self._next_mode,
        )
        self.guided = driver.backend_name == "prompt_toolkit"
        if self.guided:
            self._welcome()
        else:
            self.render_banner()
        cancelled = False
        while True:
            try:
                if self.guided:
                    self._look_around()
                result = driver.read_turn("> " if self.guided else "agentos> ")
            except KeyboardInterrupt:  # Pressed between two inputs.
                result = PromptResult(cancelled=True)
            if result.cancelled:
                if cancelled:
                    break
                cancelled = True
                again = "Ctrl+C again or /exit leaves." if self.guided else "Type /exit to quit."
                self._say(f"Input discarded. {again}", style="dim")
                continue
            cancelled = False
            if result.eof:
                break
            try:
                if not self.handle_line(result.text):
                    break
            except KeyboardInterrupt:
                self.db.rollback()
                self._say("Stopped.", style="yellow")
            except Exception as exc:
                # One failing command must not close the terminal or show a raw traceback.
                self.db.rollback()
                log_event(
                    "terminal_command_failed",
                    level="ERROR",
                    component="terminal",
                    fields={"error": str(exc), "traceback": traceback.format_exc()[-4000:]},
                )
                self._error(f"That did not work: {type(exc).__name__}: {exc}")
                self._say("Details are in `agentos logs`.", style="dim")

    # -- lookups ---------------------------------------------------------------------------

    def _require_project(self) -> Project:
        project = self.project
        if project is None:
            raise IdLookupError("No plan exists for this folder yet. Start with /plan <objective>.")
        return project

    def _in_project(self, row: Any, label: str) -> Any:
        """Refuse a record of another project, even if its ID was typed correctly."""
        if row.project_id != self._require_project().id:
            raise IdLookupError(f"That {label} belongs to another project.")
        return row

    def _task(self, text: str) -> Task:
        return self._in_project(resolve_record(self.db, Task, text, label="task"), "task")

    def _proposal(self, text: str) -> IntegrationProposal:
        row = resolve_record(self.db, IntegrationProposal, text, label="proposal")
        return self._in_project(row, "proposal")

    def _worker(self, text: str) -> WorkerRecord:
        matches = [
            worker
            for worker in self.orchestrator.workforce.list_workers()
            if worker.worker_id.lower().startswith(text.lower())
        ]
        exact = [worker for worker in matches if worker.worker_id == text]
        if len(exact or matches) != 1:
            found = "Several workers match" if matches else "No worker matches"
            raise IdLookupError(f"{found} '{text}'. See /workers.")
        return (exact or matches)[0]

    @staticmethod
    def _one(argument: str, *, flags: tuple[str, ...] = ()) -> tuple[str, set[str]]:
        positions, seen, _ = parse_arguments(argument, flags=flags)
        if len(positions) != 1:
            raise UsageError()
        return positions[0], seen

    # -- work ------------------------------------------------------------------------------

    def _plan_and_report(
        self, objective: str, *, force_new: bool = False, workflow_id: str | None = None
    ) -> list[str]:
        maximum = self.orchestrator.reasoning_profile is ReasoningProfile.MAXIMUM
        summary = self.orchestrator.plan_objective(
            objective,
            # MAXIMUM can only be active here after /reasoning MAXIMUM --confirm.
            explicit_maximum_opt_in=maximum,
            force_new=force_new,
            workflow_id=workflow_id,
        )
        first = self.db.get(Task, summary.task_ids[0])
        self._objective_id = first.parent_task_id if first is not None else None
        log_event(
            "objective_planned",
            component="terminal",
            fields={"workflow": summary.workflow_id, "tasks": len(summary.task_ids)},
        )
        if self.orchestrator.workflows.reused_existing:
            self._say(
                "This objective is already in progress. Use /plan --new to start it again.",
                style="yellow",
            )
        template = self.orchestrator.workflows.get_workflow(summary.workflow_id)
        name = template.name if template is not None else summary.workflow_id
        if self.guided:
            steps = [self.db.get(Task, key) for key in summary.task_ids]
            shown = " → ".join(plain_step_name(step) for step in steps if step is not None)
            self._say(f"{name}: {shown}", style="dim")
            return list(summary.task_ids)
        self._say(f"Workflow: {name}")
        self._print_dag(
            f"Plan ({len(summary.task_ids)} step{'s' if len(summary.task_ids) > 1 else ''})",
            set(summary.task_ids),
        )
        if workflow_id is None:
            if self._from_shell:
                other = "agentos run --workflow <id>. AgentOS lists them if the ID is wrong."
            else:
                other = "/plan --workflow <id> <objective>. /workflow lists them."
            self._say(f"Not the right kind of work? Choose another: {other}", style="dim")
        self.history.append(
            {
                "role": "assistant",
                "content": f"Planned {len(summary.task_ids)} tasks for: {objective}",
            }
        )
        problem = repository_problem(self.project_root)
        if problem is not None:
            self._say(f"Before running this: {problem}", style="yellow", copyable=True)
        elif not self._from_shell:
            self._say_next()
        return list(summary.task_ids)

    def _say_next(self) -> None:
        """Name the next command, with a scope if the next step changes files."""
        if self.guided:
            return  # It goes on by itself, or has asked already.
        project = self.project
        task = self._next_task(project, None) if project is not None else None
        if task is None:
            return
        if is_read_only_task(task):
            self._hint(f"Next: /run  ({plain_step_name(task)}, reads only)")
            return
        self._hint(
            f"Next: /run --scope {suggested_scope(self.db, task, self.project_root)}  "
            f"({plain_step_name(task)}; name the files or folders it may change)"
        )

    def _print_dag(self, title: str, only: set[str] | None = None) -> None:
        rows = DAGScheduler(self.db).graph_rows(self._require_project().id)
        table = self._table(title, "Task", "Name", "Status", "Waits for")
        for row in rows:
            task: Any = row["task"]
            if task.role_required == OBJECTIVE_ROLE or (only is not None and task.id not in only):
                continue
            waits: Any = row["depends_on"]
            table.add_row(
                short_id(task.id),
                Text(plain_step_name(task)),
                task.status,
                ", ".join(short_id(item) for item in waits) or "nothing",
            )
        self.console.print(table)

    def run_objective(
        self,
        objective: str,
        *,
        agent: str | None = None,
        scope: str | None = None,
        workflow_id: str | None = None,
        senior_only: bool = False,
    ) -> int:
        """Plan ``objective`` and work until a person has to decide. Returns an exit code."""
        if is_small_talk(objective):
            self._say(SMALL_TALK)
            return 0
        try:
            # Without a named agent each step gets the one that suits it best at that time.
            chosen = agent.lower() if agent else None
            if chosen is None:
                self._require_agent(read_only=False)
            elif chosen not in self._agents():
                raise self._unknown_agent(chosen)
            if workflow_id is not None:
                self._workflow_id(workflow_id)
        except CodingRunError as exc:
            self._error(f"{exc.code}: {exc}")
            self._say('To only see the steps: agentos run "<objective>" --mock')
            return 2
        self._from_shell = True
        problem = repository_problem(self.project_root)
        if problem is not None:
            self._error(f"REPOSITORY_NOT_READY: {problem}")
            return 2
        # A baseline is a run of its own, even if the same objective is open already.
        planned = set(
            self._plan_and_report(objective, workflow_id=workflow_id, force_new=senior_only)
        )
        root = self.db.get(Task, self._objective_id) if self._objective_id else None
        if senior_only and root is not None:
            self.db.add(TaskCheckpoint(task_id=root.id, checkpoint_type=SENIOR_ONLY))
            self.db.commit()
        before = self._changes_that_wait(planned)
        while True:
            project = self._require_project()
            runnable = DAGScheduler(self.db).get_ready_tasks(project.id)
            ready = [task for task in runnable if task.id in planned]
            if not ready:
                if self._changes_that_wait(planned) - before:
                    return 0  # This run made it, as part of a step that was to read only.
                return self._explain_waiting(planned)
            task = ready[0]
            # An agent that is left out for now is not asked again for the next step.
            left_out = chosen and SeniorPool(self.db).unavailable_until(chosen) is not None
            agent = None if left_out else chosen
            code = self.run_next(agent=agent, task_text=task.id, scope=scope)
            if code or not is_read_only_task(task):
                # A change is waiting for review, or something needs attention.
                return code

    def _changes_that_wait(self, planned: set[str]) -> set[str]:
        self.db.expire_all()
        rows = self.db.query(IntegrationProposal.id).filter(
            IntegrationProposal.task_id.in_(planned),
            IntegrationProposal.status == "READY_FOR_REVIEW",
        )
        return {key for (key,) in rows}

    def _explain_waiting(self, planned: set[str]) -> int:
        """Say why nothing can run now. Only finished work is a success."""
        self.db.expire_all()
        tasks = [task for task in map(lambda key: self.db.get(Task, key), planned) if task]
        stopped = {
            TaskStatus.FAILED.value,
            TaskStatus.INTERRUPTED.value,
            TaskStatus.PAUSED.value,
            TaskStatus.BLOCKED.value,
        }
        for task in tasks:
            if task.status in stopped:
                reason = f": {task.error_message}" if task.error_message else ""
                self._error(f"{plain_step_name(task)} is {task.status}{reason}")
                self._hint(f"Try it again with /resume {short_id(task.id)}")
                return 1
        if any(task.status == TaskStatus.VERIFYING.value for task in tasks):
            self._hint("A change is waiting for your review. See /diff")
            return 1
        self._say("Everything planned for this objective is done.", style="green")
        return 0

    def run_next(
        self,
        *,
        agent: str | None = None,
        task_text: str | None = None,
        scope: str | None = None,
        senior: bool = False,
    ) -> int:
        """Run one task from the command line. Returns an exit code."""
        self._from_shell = True
        words = [agent or "", f"--scope={scope}" if scope else "", "--senior" if senior else ""]
        try:
            if task_text is not None:
                known = self._task(task_text)
                if known.status in _STOPPED:
                    self._reopen(known)
                elif reason := self._send_back(known):
                    self._say(f"Correcting the earlier change: {reason}")
                elif known.status == TaskStatus.VERIFYING.value:
                    self._refuse_waiting(known)
                if senior:
                    task_text = self._reopen_free_answer(known.id) or known.id
            before = self._next_task(self._require_project(), task_text)
            if before is None:
                self._say("No task is ready. See `agentos tasks graph`.", style="yellow")
                return 1
            self._failed_to_start = False
            self._cmd_run(" ".join(word for word in [*words, before.id] if word))
            if self._failed_to_start:
                return 2
        except (UsageError, IdLookupError, CodingRunError) as exc:
            message = f"{getattr(exc, 'code', 'ERROR')}: {exc}"
            self._error(self._commands_for_shell(message))
            return 2
        self.db.refresh(before)
        if before.status == TaskStatus.COMPLETED.value:
            return 0
        proposal = latest_proposal(self.db, before)
        waits = before.status == TaskStatus.VERIFYING.value and proposal is not None
        # Checks that nobody has allowed yet are not passed, and a script has to notice that.
        return 0 if waits and proposal.status == "READY_FOR_REVIEW" else 1

    def _cmd_plan(self, argument: str) -> None:
        # Only words before the objective are options, so an objective may contain "--new".
        words = argument.split()
        force_new, workflow_id = False, None
        while words and words[0].startswith("--"):
            word = words.pop(0)
            name, _, value = word.partition("=")
            if word == "--new":
                force_new = True
            elif name == "--workflow":
                workflow_id = self._workflow_id(value or (words.pop(0) if words else ""))
            else:
                raise UsageError(f"Unknown option {word}.")
        if words and words[-1] == "--new":
            words.pop()
            force_new = True
        if not words:
            raise UsageError()
        self._plan_and_report(" ".join(words), force_new=force_new, workflow_id=workflow_id)
        if self.guided:
            self._say("Only planned. /run begins with the first step.")

    def _workflow_id(self, text: str) -> str:
        known = [item.id for item in self.orchestrator.workflows.list_workflows()]
        if text not in known:
            raise CodingRunError(
                "UNKNOWN_WORKFLOW", f"Unknown workflow '{text}'. Choose: {', '.join(known)}."
            )
        return text

    def _cmd_run(self, argument: str) -> None:
        positions, flags, options = parse_arguments(
            argument, flags=("--mock", "--senior"), options=("--scope",)
        )
        if "--mock" in flags:
            self._run_mock()
            return
        if positions and positions[0].lower() == "real":
            positions = positions[1:]
        provider = None
        if positions and positions[0].lower() in self._agents():
            provider = positions.pop(0).lower()
        if len(positions) > 1:
            raise UsageError()
        if positions and re.fullmatch(r"[a-z]+|[a-z_]+:.+", positions[0]):
            raise self._unknown_agent(positions[0])
        task_text = positions[0] if positions else None
        scope = [options["--scope"]] if "--scope" in options else None
        senior_only = "--senior" in flags
        if task_text is not None:
            # Naming a task of an older objective makes that objective the current one.
            named = self._task(task_text)
            root = self.db.get(Task, named.parent_task_id) if named.parent_task_id else None
            if root is not None and root.role_required == OBJECTIVE_ROLE:
                self._objective_id = root.id
        asked_again = None
        if senior_only and (task_text is not None or scope is None):
            # With a scope the person means the next change, not the last answer again.
            asked_again = self._reopen_free_answer(task_text)
        if asked_again is not None or (senior_only and task_text is not None):
            task_text = asked_again or task_text
        else:
            # Steps for inference workers come first, all that are ready side by side.
            while (task := self._next_task(self._require_project(), task_text)) is not None:
                if not suits_free_layer(task) or is_draft_step(task):
                    break
                steps = [task] if task_text is not None else self.orchestrator.steps_beside(task)
                # Without other workers, a senior reads as part of the step that needs it.
                done = set() if senior_only else self._run_on_free_layer(steps)
                left = [step for step in steps if step.id not in done]
                folded = [step for step in left if self._fold(step)]
                if done:
                    if not self._from_shell:
                        self._say_next()
                    return
                if len(folded) < len(left):
                    # A senior has to do this one itself, because nothing follows that could.
                    task_text = next(step.id for step in left if step not in folded)
                    break
                # No turn was used, so go on with the step that does the reading now.
                task_text = None
                following = self._next_task(self._require_project(), None)
                if following is None or not self._can_go_on(following, scope):
                    if not self._from_shell:
                        self._say_next()
                    return
        self._run_real_coding_turn(
            provider, task_text=task_text, scope=scope, draft=not senior_only
        )

    def _can_go_on(self, task: Task, scope: list[str] | None) -> bool:
        """Whether the next step can start without another command from the person."""
        if is_read_only_task(task) or scope is not None or self._files_are_named(task):
            return True
        return TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout).is_interactive()

    def _files_are_named(self, task: Task) -> bool:
        """Whether nobody has to be asked: the tree names each file, and edits are allowed."""
        mode = self.orchestrator.permission_guard.mode
        if mode is not PermissionMode.AUTO_EDIT or task.role_required != "maker":
            return False
        tree = tree_of(self.db, task)
        files = [name for part in tree.parts for name in part.files] if tree is not None else []
        return bool(files) and all(may_be_named(name) and not steers(name) for name in files)

    def _fold(self, task: Task) -> bool:
        """Without a free model, let the next step read the code itself: one turn, not two."""
        steps = fold_into_next_steps(self.db, task)
        if steps:
            names = ", ".join(plain_step_name(step) for step in steps)
            if self.guided:
                self._say(f"↳ {plain_step_name(task)}: done by the senior in {names}", style="dim")
                return True
            self._say(
                f"The senior agent does '{plain_step_name(task)}' as part of: {names}. "
                "That saves a turn."
            )
        elif self._capable_agents(read_only=True):
            self._say("A senior coding agent does it instead.", style="dim")
        return bool(steps)

    def _reopen_free_answer(self, task_text: str | None) -> str | None:
        """Ask a senior agent for a step that a free model already answered."""
        if task_text is None:
            if self._free_answer_id is None:
                return None
            task_text = self._free_answer_id
        task = self._task(task_text)
        if task.status != TaskStatus.COMPLETED.value or not is_read_only_task(task):
            return None
        copy = ask_again(self.db, task)
        root = self.db.get(Task, copy.parent_task_id) if copy.parent_task_id else None
        self._objective_id = root.id if root is not None else None
        self._free_answer_id = None
        return copy.id

    def _run_on_free_layer(self, tasks: list[Task]) -> set[str]:
        """Run steps on inference workers, side by side. Returns the ones that are finished."""
        from app.credentials.manager import CredentialManager
        from app.inference.discovery import (
            build_default_inference_providers,
            discover_inference_ecosystem,
        )
        from app.inference.worker_pool import InferenceWorkerPool

        project = self._require_project()
        root = self.db.get(Task, tasks[0].parent_task_id) if tasks[0].parent_task_id else None
        if root is not None and is_senior_only(self.db, root):
            return set()  # A baseline for comparing: the seniors do everything themselves.
        config = InferenceConfig(default_mode=self.active_mode)
        adapters = build_default_inference_providers(
            config, credential_manager=CredentialManager(self.db)
        )
        names = ", ".join(plain_step_name(task) for task in tasks)
        progress = RunProgress(self.console, f"free model · {names}", board=self._new_board())
        sessions = create_session_factory(self.db.get_bind())  # type: ignore[arg-type]

        async def work(session: Session, task: Task) -> DelegatedStepResult:
            pool = InferenceWorkerPool(
                session, adapters, config=config, resources=self.resources, project_id=project.id
            )
            service = DelegatedStepService(session, pool, routing_mode=self.active_mode)
            if is_draft_step(task) and service.has_draft(task):
                return DelegatedStepResult(status="drafted")
            own_project = session.get(Project, project.id)
            assert own_project is not None
            return await service.run(own_project, task)

        async def all_steps() -> dict[str, DelegatedStepResult | Exception]:
            try:
                if not self._local_models_checked:
                    # See which local models are installed now. Nothing is downloaded.
                    self._local_models_checked = True
                    try:
                        await discover_inference_ecosystem(
                            registry=InferenceModelRegistry(self.db),
                            providers={"ollama": adapters["ollama"]},
                            close_after=False,
                        )
                    except Exception as exc:  # The models that are known already can still work.
                        self.db.rollback()
                        log_event(
                            "local_models_not_checked",
                            level="ERROR",
                            component="inference",
                            fields={
                                "error": str(exc),
                                "traceback": traceback.format_exc()[-4000:],
                            },
                        )
                runner = ParallelWorkforceRunner(
                    self.db, self.resources, session_provider=sessions
                )
                with progress:
                    results, _report = await runner.run_beside([task.id for task in tasks], work)
                return results
            finally:
                for adapter in adapters.values():
                    await adapter.close()

        self.db.commit()  # The steps have sessions of their own and see only what is saved.
        results = run_to_the_end(all_steps())
        self.db.expire_all()
        done = set()
        for task in tasks:
            result = results[task.id]
            if isinstance(result, Exception):
                result = DelegatedStepResult(status="escalated", reason=str(result))
            if self._report_free_step(task, result, many=len(tasks) > 1):
                done.add(task.id)
        return done

    def _report_free_step(self, task: Task, result: DelegatedStepResult, *, many: bool) -> bool:
        """Show the result of a step on an inference worker. True if the step is finished."""
        if result.status == "escalated":
            if is_draft_step(task):
                # The senior starts without one, which costs more. The person should know why.
                if result.reason:
                    self._say(f"No change by a free model: {result.reason}", style="dim")
                return False
            if not self.guided:
                step = f"'{plain_step_name(task)}'" if many else "this step"
                self._say(f"No free model did {step}: {result.reason}", style="dim")
            elif result.unexpected or "matches the task" not in result.reason:
                self._say(f"{plain_step_name(task)}: {result.reason}", style="dim")
            if task.status == TaskStatus.BLOCKED.value:
                self._reopen(task)
            return False
        if result.status == "drafted":
            if result.model_id:
                self._say(f"{result.model_id} proposed the change. A senior agent reviews it.")
            for problem in result.problems:
                self._say(problem, style="dim")
            return False
        tokens = f"{result.total_tokens:,}" if result.total_tokens is not None else "unreported"
        about = f"{plain_step_name(task)}: done" if many else "Done"
        self._say(
            f"{about} by {result.model_id} ({result.provider_type}), {tokens} tokens. "
            "No senior credit used.",
            style="green",
        )
        if self.guided and task.name.startswith(("[general_task:look]", "[small_task:look]")):
            return True  # What it found is for the lead. The person asked for something else.
        print_answer(self.console, result.output[:4000])
        if result.sources:
            self._say(f"Based on: {', '.join(result.sources)}", style="dim", copyable=True)
        for problem in result.problems:
            self._say(problem, style="dim")
        # After several answers at once, `--senior` alone could mean any of them.
        self._free_answer_id = None if many else task.id
        code = contract_of(task).about_code
        self._say(FREE_ANSWER_WARNING if code else GENERAL_ANSWER_WARNING, style="yellow")
        if self.guided:
            again = f"/run --senior {short_id(task.id)}"
        elif self._from_shell:
            again = f"agentos tasks execute {short_id(task.id)} --senior"
        else:
            again = f"/run --senior {short_id(task.id)}"
        self._say(f"To ask a senior agent instead: {again}", style="dim", copyable=True)
        self.orchestrator.workflows.sync_objective(task)
        return True

    def _run_mock(self) -> None:
        """Rehearse the newest objective. Nothing real is started or changed."""
        project = self._require_project()
        root = (
            self.db.query(Task)
            .filter(Task.project_id == project.id, Task.role_required == OBJECTIVE_ROLE)
            .order_by(Task.created_at.desc())
            .first()
        )
        if root is None:
            raise IdLookupError("Plan an objective first: /plan <objective>")
        for line in rehearse(root.description):
            self._say(f"[MOCK] {line}")

    def _say_later(self, task: Task | None) -> None:
        """A large task comes in stages. The next one is one line away."""
        tree = tree_of(self.db, task) if task is not None else None
        if tree is None or not tree.later:
            return
        self._say("This was the first stage. The plan goes on with:", style="bold")
        for stage in tree.later:
            self._say(f"  {stage}", copyable=True)

    def _next_task(self, project: Project, task_text: str | None) -> Task | None:
        ready = DAGScheduler(self.db).get_ready_tasks(project.id)
        if task_text is None:
            current = self._current_objective(project)
            mine = [task for task in ready if task.parent_task_id == current]
            return mine[0] if mine else None
        task = self._task(task_text)
        if task.id in {item.id for item in ready}:
            return task
        if task.status in {TaskStatus.PLANNED.value, TaskStatus.CREATED.value}:
            raise CodingRunError(
                "TASK_NOT_READY", "This task waits for others to finish first. See /dag."
            )
        if task.status == TaskStatus.VERIFYING.value:
            proposal = latest_proposal(self.db, task)
            if proposal is None or proposal.status not in {"REJECTED", "CHECKS_FAILED"}:
                self._refuse_waiting(task)
        if task.status == TaskStatus.COMPLETED.value and is_read_only_task(task):
            raise CodingRunError(
                "TASK_NOT_READY",
                f"This step is done. For a new answer: /run --senior {short_id(task.id)}",
            )
        raise CodingRunError(
            "TASK_NOT_READY",
            f"This task is {task.status}. To run it again: /resume {short_id(task.id)}",
        )

    def _current_objective(self, project: Project) -> str | None:
        """The objective asked for last, even if it is done. Older ones run only when named."""
        if self._objective_id is None:
            newest = (
                self.db.query(Task)
                .filter(Task.project_id == project.id, Task.role_required == OBJECTIVE_ROLE)
                .order_by(Task.created_at.desc())
                .first()
            )
            self._objective_id = newest.id if newest is not None else None
        return self._objective_id

    def _say_nothing_ready(self, project: Project) -> None:
        if self.guided and (change := self._change_of(self._current_objective(project))):
            self._decide_and_go_on(change)
            return
        self._say("No task is ready. See /dag for what is blocked or finished.", style="yellow")
        current = self._current_objective(project)
        for task in self.db.query(Task).filter(Task.parent_task_id == current):
            name, identifier = plain_step_name(task), short_id(task.id)
            if task.status in _STOPPED:
                self._hint(f"{name} is {task.status}. Continue it with /resume {identifier}")
                break
            proposal = latest_proposal(self.db, task)
            if task.status == TaskStatus.VERIFYING.value and proposal is not None:
                if proposal.status in {"REJECTED", "CHECKS_FAILED"}:
                    self._hint(
                        f"{name} was not accepted. To have it corrected: /resume {identifier}"
                    )
                else:
                    self._hint(f"{name} waits for your decision: /diff {short_id(proposal.id)}")
                break
        for task in DAGScheduler(self.db).get_ready_tasks(project.id):
            if task.parent_task_id == current:
                continue
            root = self.db.get(Task, task.parent_task_id) if task.parent_task_id else None
            about = f" of '{root.description[:60]}'" if root is not None else ""
            self._hint(f"Ready{about}: /run {short_id(task.id)}  ({plain_step_name(task)})")
            return

    def _agents(self) -> list[str]:
        """The coding agents, and the API models that the person marked as senior level."""
        if self.active_mode in _STAYS_ON_THIS_MAC:
            return list(CODING_AGENTS)
        return [*CODING_AGENTS, *senior_names(self.db)]

    def _unknown_agent(self, name: str) -> CodingRunError:
        if name.lower() in senior_names(self.db):
            return CodingRunError(
                "NOT_IN_THIS_MODE",
                f"{name} is an API model, and the routing mode {self.active_mode.value} uses none.",
            )
        choices = ", ".join(self._agents())
        return CodingRunError(
            "UNKNOWN_PROVIDER", f"Unknown coding agent '{name}'. Choose: {choices}."
        )

    @staticmethod
    def _installed(agent: str) -> bool:
        from app.providers.executable import find_provider_executable

        if is_api_senior(agent):
            return True
        if agent == "codex" and find_spec("openai_codex") is None:
            return False  # AgentOS talks to Codex through this optional package.
        program = {"antigravity": "agy"}.get(agent, agent)
        return find_provider_executable(program) is not None

    def _capable_agents(self, read_only: bool, task: Task | None = None) -> list[str]:
        root = self.db.get(Task, task.parent_task_id) if task and task.parent_task_id else None
        # A baseline measures the coding agents alone.
        alone = root is not None and is_senior_only(self.db, root)
        return [
            agent
            for agent in (CODING_AGENTS if alone else self._agents())
            if (read_only or can_change_files(agent)) and self._installed(agent)
        ]

    def _require_agent(self, read_only: bool) -> list[str]:
        capable = self._capable_agents(read_only)
        if not capable:
            raise CodingRunError(
                "NO_CODING_AGENT",
                "No coding agent that can do this is installed. Install GitHub Copilot CLI "
                "(npm install -g @github/copilot, then `copilot login`) or Google Antigravity "
                "(then `agy login`). Or let a free API model do it: "
                + self._commands_for_shell(
                    "/connect gemini, then /allow gemini gemini-3.8-flash --senior"
                ),
            )
        return capable

    def _choose_agent(self, task: Task, named: str | None) -> tuple[str, str | None]:
        if named is None:
            self._require_agent(is_read_only_task(task))
            self._look_at_quota()
        capable = self._capable_agents(is_read_only_task(task), task)
        plan = self.orchestrator.choose_senior(task, capable, named=named)
        if named is not None:
            return named, plan.decision_id
        if plan.selected is None:
            capable = self._capable_agents(is_read_only_task(task), task)
            raise CodingRunError("ALL_AGENTS_UNAVAILABLE", self._when_available(capable, plan))
        return plan.selected.provider_type, plan.decision_id

    def _look_at_quota(self) -> None:
        """Use an agent again as soon as it has quota, for example with another account.

        Antigravity and Codex tell what is left without a turn. They are asked once per session.
        Who has little left goes last; who was left out for long is used again.
        """
        from app.providers.antigravity.adapter import AntigravityACPProvider
        from app.providers.codex.adapter import CodexSDKProvider

        pool, now = SeniorPool(self.db), datetime.now(UTC)
        for agent, program in (
            ("antigravity", AntigravityACPProvider),
            ("codex", CodexSDKProvider),
        ):
            until = pool.unavailable_until(agent)
            if agent in self._quota_seen or (until is not None and until - now < LONG_WAIT):
                continue
            self._quota_seen.add(agent)
            left = asyncio.run(program().quota_left()) if self._installed(agent) else None
            if left is None:
                continue
            share, renewed = left
            pool.note_share(agent, share)
            if share >= ENOUGH_QUOTA:
                if until is not None:
                    pool.mark_working(agent)
                    self._say(f"{agent} has {share:.0%} of its quota left, so it is used again.")
            elif renewed is not None and renewed > now:
                pool.mark_unavailable(agent, "quota used up", wait=renewed - now)

    def _when_available(self, agents: list[str], plan: CodingAgentRoutePlan) -> str:
        pool = SeniorPool(self.db)
        times = [
            f"{agent} (again {until.astimezone():%d %b %H:%M})"
            for agent in agents
            if (until := pool.unavailable_until(agent)) is not None
        ] or [f"{item['provider']} ({item['reason']})" for item in plan.excluded]
        return (
            f"No senior agent can do this now: {', '.join(times)}. The step waits, nothing is "
            "lost: type /run later. To try one anyway, name it: /run <agent>"
        )

    def _hand_over(
        self, task: Task, agent: str, result: CodingRunResult, tried: list[str]
    ) -> tuple[str, str | None] | None:
        """Pass the task on after ``agent`` could not work. ``None`` if nobody is left."""
        pool = SeniorPool(self.db)
        message = result.message or "it cannot work now"
        if result.reason_code in {"WEAK_ANSWER", "NO_OUTPUT"}:
            until = None  # Nothing is wrong with the agent. Another one may do better.
        elif result.reason_code == "AGENT_ERROR":
            # It crashed or did not answer. That may pass, so it is only skipped for a moment.
            until = pool.mark_unavailable(agent, message, wait=CONNECTION_WAIT)
        else:
            until = pool.mark_unavailable(agent, message)
        # Each agent gets one turn, however short the wait was that it named.
        capable = self._capable_agents(is_read_only_task(task), task)
        plan = self.orchestrator.choose_senior(task, capable, tried=tried)
        alone = plan.selected is None and result.reason_code != "AGENT_UNAVAILABLE"
        if not alone:
            self._say(message, style="yellow")
        if until is not None:
            self._say(f"{agent} is left out until {until.astimezone():%d %b %H:%M}.", style="dim")
            if agent in CODING_AGENTS and until - datetime.now(UTC) > LONG_WAIT:
                sooner = "agentos tasks execute --provider" if self._from_shell else "/run"
                self._say(
                    f"If you signed in with another account: {sooner} {agent} asks it again.",
                    style="dim",
                )
        if alone:
            return None  # Nobody can make up for it, so it is reported as a failure.
        # Nothing is wrong with the step itself, so it stays ready whatever comes next.
        self._reopen(task)
        if plan.selected is None:
            capable = self._capable_agents(is_read_only_task(task), task)
            self._error(self._commands_for_shell(self._when_available(capable, plan)))
            return None
        self._say(f"{plan.selected.provider_type} takes over.")
        return plan.selected.provider_type, plan.decision_id

    def _already_there(self, task: Task) -> list[str]:
        """Files of the person that the plan of a general task writes."""
        tree = tree_of(self.db, task) if task.role_required == "maker" else None
        names = [name for part in tree.parts for name in part.files] if tree is not None else []
        return [name for name in dict.fromkeys(names) if (self.project_root / name).exists()][:8]

    def _ask_scope(self, task: Task) -> list[str] | None:
        """Ask which files the task may change. Without a terminal nobody can answer."""
        tracked = run_git(self.project_root, "ls-files", "-z", check=False).stdout.split("\0")
        top = sorted({p.split("/", 1)[0] + ("/" if "/" in p else "") for p in tracked if p})
        driver = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout)
        if self._files_are_named(task) and not driver.is_interactive():
            return [suggested_scope(self.db, task, self.project_root)]
        if not driver.is_interactive():
            return None
        if self.guided:
            self._say(
                f"Which files may '{plain_step_name(task)}' change? Edit the list, or press Enter.",
                style="bold",
            )
            if known := self._already_there(task):
                self._say(f"Already there, and changed by this: {', '.join(known)}", style="yellow")
            answer = driver.ask_line(
                "Files: ", suggestion=suggested_scope(self.db, task, self.project_root)
            )
            return [answer] if answer else None
        self._say(f"Which files may '{plain_step_name(task)}' change? Nothing else can be saved.")
        extra = [plain_step_name(step) for step in companion_steps(self.db, task)]
        if extra:
            self._say(f"Name test and docs folders too, and it also does: {', '.join(extra)}.")
        if top:
            self._say(f"In this project: {'  '.join(top[:20])}", style="dim")
        answer = driver.ask_line("Paths, separated by commas (empty to cancel): ")
        return [answer] if answer else None

    def _run_real_coding_turn(
        self,
        provider_name: str | None,
        *,
        task_text: str | None = None,
        scope: list[str] | None = None,
        resume_session_id: str | None = None,
        draft: bool = False,
    ) -> None:
        project = self.orchestrator.ensure_project()
        task = self._next_task(project, task_text)
        if task is None:
            self._say_nothing_ready(project)
            return
        read_only = is_read_only_task(task)
        provider, decision = self._choose_agent(task, provider_name)
        from app.memory.markdown_store import MarkdownMemoryStore

        MarkdownMemoryStore(self.project_root, project_id=project.id).initialize()
        human = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout).is_interactive()
        progress, service = self._agent_run(provider, task, human)
        try:
            if not read_only:
                if scope is None and not service.declared_scope(task):
                    scope = self._ask_scope(task)
                if scope is not None:
                    service.declare_scope(project, task, scope)
                mode = self.orchestrator.permission_guard.mode
                can_run = mode is PermissionMode.AUTO_EDIT or (mode is PermissionMode.ASK and human)
                if draft and can_run and service.declared_scope(task) and suits_free_layer(task):
                    self._run_on_free_layer([task])
            how = "read-only" if read_only else self.orchestrator.permission_guard.mode.value
            tried: list[str] = []
            while True:
                if self.guided:
                    line = Text("● ", style="cyan")
                    line.append(plain_step_name(task), style="bold")
                    line.append(f"  {provider}, {how}", style="dim")
                    self.console.print(line)
                else:
                    self._say(
                        f"Running {provider} on {short_id(task.id)} {plain_step_name(task)} ({how})"
                    )

                async def turn(
                    progress: RunProgress = progress,
                    service: CodingRunService = service,
                    agent: str = provider,
                    session: str | None = resume_session_id,
                ) -> CodingRunResult:
                    with progress:
                        return await service.run(project, task, agent, resume_session_id=session)

                result = run_to_the_end(turn())
                failed = result.status == "failed"
                self.orchestrator.note_senior_turn(
                    decision,
                    status="failed" if failed else "answered",
                    error=result.reason_code if failed else None,
                    tokens=(result.usage.get("tokens") or {}).get("total_tokens"),
                    seconds=round(result.elapsed_seconds, 1),
                    proposal_id=result.proposal_id,
                )
                if result.reason_code not in _ANOTHER_AGENT_CAN_HELP:
                    if result.status != "failed":
                        SeniorPool(self.db).mark_working(provider)
                    break
                tried.append(provider)
                following = self._hand_over(task, provider, result, tried)
                if following is None and result.reason_code != "AGENT_UNAVAILABLE":
                    break
                if following is None:
                    return
                # A session belongs to one agent, so the next one starts its own.
                (provider, decision), resume_session_id = following, None
                progress, service = self._agent_run(provider, task, human, takes_over=True)
        except CodingRunError as exc:
            if self.guided and exc.code == "CONFIRMATION_DENIED":
                self._say("Not started, and nothing was changed. /run asks again.")
            elif self.guided and exc.code == "SCOPE_IN_USE":
                self._say_files_wait()
            else:
                self._error(self._commands_for_shell(f"{exc.code}: {exc}"))
            self._failed_to_start = True
            return
        except KeyboardInterrupt:
            self._failed_to_start = True
            self.db.rollback()
            self.db.refresh(task)
            proposal = latest_proposal(self.db, task)
            if task.status == TaskStatus.VERIFYING.value and proposal is not None and self.guided:
                self._settle_proposals(project)
                self._say(
                    "Stopped during the checks. The change itself is saved: "
                    f"/diff {short_id(proposal.id)}",
                    style="yellow",
                )
                return
            if task.status == TaskStatus.VERIFYING.value and proposal is not None:
                self._hint(
                    "Stopped during the checks. The change itself is saved. Run the checks again: "
                    f"/verify {short_id(proposal.id)}",
                    style="yellow",
                )
                return
            self._hint(
                f"Stopped. The task is interrupted; continue it with /resume {short_id(task.id)}.",
                style="yellow",
            )
            return
        self._free_answer_id = None
        self._report_run(task, result)

    def _agent_run(
        self, provider: str, task: Task, human: bool, *, takes_over: bool = False
    ) -> tuple[RunProgress, CodingRunService]:
        board = self._new_board()
        if board is not None:
            board.senior(task.id, provider)
        progress = RunProgress(
            self.console, f"{provider} · {plain_step_name(task)}", board=board
        )
        service = CodingRunService(
            self.db,
            workforce=self.orchestrator.workforce,
            guard=self.orchestrator.permission_guard,
            confirm=lambda question: not is_stopping()
            and progress.ask(self._in_short(question), _confirm_tui_ask_action),
            human_actor="tui" if human else None,
            on_event=progress.on_event,
            before_checks=lambda: self._before_checks(progress),
            on_notice=lambda text: self._notice(progress, text),
            takes_over=takes_over,
            resources=self.resources,
            mend=self._mend,
            in_terminal=lambda work: progress.paused(lambda: while_blocking(work)),
        )
        return progress, service

    def _notice(self, progress: RunProgress, text: str) -> None:
        progress.forget()  # What the agent said before belongs to the part that is over.
        self._say(text, style="yellow")

    async def _mend(
        self, task: Task, name: str, text: str, points: list[str]
    ) -> str | None:
        """Send one file of a step back down to a free model, while the step goes on."""
        from app.credentials.manager import CredentialManager
        from app.inference.discovery import build_default_inference_providers
        from app.inference.worker_pool import InferenceWorkerPool

        sessions = create_session_factory(self.db.get_bind())  # type: ignore[arg-type]
        config = InferenceConfig(default_mode=self.active_mode)
        with sessions() as db:
            adapters = build_default_inference_providers(
                config, credential_manager=CredentialManager(db)
            )
            try:
                own, project = db.get(Task, task.id), db.get(Project, task.project_id)
                if own is None or project is None:
                    return None
                pool = InferenceWorkerPool(
                    db, adapters, config=config, resources=self.resources, project_id=project.id
                )
                step = DelegatedStepService(db, pool, routing_mode=self.active_mode)
                return await step.mend(project, own, name, text, points)
            finally:
                for adapter in adapters.values():
                    await adapter.close()

    def _before_checks(self, progress: RunProgress) -> None:
        progress.stop()
        if (self.project_root / ".agentos.json").is_file():
            self._say("Running the project's checks. Ctrl+C stops them.", style="dim")
        now_blocking()

    def _offer_senior_review(self) -> None:
        project = self.project
        task = self._next_task(project, None) if project is not None else None
        if task is not None and task.role_required in REVIEWER_ROLES:
            self._hint(
                f"Or have a senior agent review it first: /run {short_id(task.id)}  "
                f"({plain_step_name(task)})"
            )

    def _report_run(self, task: Task, result: CodingRunResult) -> None:
        if result.status == "failed":
            self._error(result.message or "The run failed.")
            if result.reason_code == "NO_CHANGES" and result.output:
                self._say(f"It answered: {result.output[:2000]}")
            if result.reason_code == "STOPPED":
                return
            self._hint(f"Try again with /resume {short_id(task.id)}", style="dim")
            return
        self.orchestrator.workflows.sync_objective(task)
        tokens = (result.usage.get("tokens") or {}).get("total_tokens")
        used = f"{tokens:,} tokens" if isinstance(tokens, int) else "token use not reported"
        self._say(f"Done in {result.elapsed_seconds:.0f}s, {used}.", style="green")
        if result.output:
            answer = readable_plan(with_readable_parts(without_all_clear(result.output)))
            # The end of a review may hold the finding that matters.
            whole = self.guided or task.role_required in REVIEWER_ROLES
            shown = answer if whole else answer[:4000]
            print_answer(
                self.console, shown + ("\n\n[shortened]" if len(answer) > len(shown) else "")
            )
        if result.security_note:
            self._say(
                f"The agent says this affects security: {result.security_note} "
                "Look at it with care.",
                style="yellow",
            )
        if is_read_only_task(task):
            change = proposal_under_review(self.db, task)
            found = flagged(result.output) if task.role_required in REVIEWER_ROLES else None
            if found and change is None:
                # Too late to send the change back, so the repair is a task of its own.
                self._hint(
                    "The change is merged already. To have it repaired, ask: "
                    f"Fix this security problem: {found.replace('`', '')}"
                )
            if self.guided:
                return
            if change is not None:
                identifier = short_id(change.id)
                self._hint(
                    f"Your decision: /approve {identifier}, or /deny {identifier} <what is wrong> "
                    f"and then /resume {short_id(change.task_id)} to have it corrected"
                )
            elif not self._from_shell:
                self._say_next()
            return
        if result.changed_files and not self.guided:
            self._say(f"Changed: {', '.join(result.changed_files)}")
        if result.left_out:
            self._say(
                f"Left out, because they may hold secrets or are build output: "
                f"{', '.join(result.left_out)}",
                style="yellow",
            )
        if result.security_unanswered:
            self._say(
                "The agent did not say whether this affects security. Check that yourself.",
                style="yellow",
            )
        if result.covered_steps:
            self._say(f"This also covers: {', '.join(result.covered_steps)}")
        if result.proposal_id is None:
            self._error(f"No proposal was created: {result.proposal_error}")
            self._hint(f"The work is saved. Try again with /resume {short_id(task.id)}")
            return
        proposal = short_id(result.proposal_id)
        if not self.guided and checks_wait_for_person(self._proposal(result.proposal_id)):
            # Nothing failed. The change is made and only its checks need a yes.
            command = "agentos integration verify" if self._from_shell else "/verify"
            self._say(f"Proposal {proposal} is made. Its checks wait for your permission.")
            self._hint(f"To run them: {command} {proposal}", style="dim")
            return
        if not self.guided or result.proposal_error:
            self._say(f"Proposal {proposal}: {result.proposal_status}")
        if result.proposal_error:
            self._say(result.proposal_error, style="yellow")
            row = self._proposal(result.proposal_id)
            if failed_check_output(self.db, row, limit=1500) or has_conflicts(row):
                self._say_failed_checks(row)
            else:
                self._hint(f"After fixing it: /verify {proposal}", style="dim")
        else:
            if missing := missing_programs(self._proposal(result.proposal_id).verification_json):
                self._say(missing, style="yellow")
            if self.guided:
                return
            self._hint(f"Review it with /diff {proposal}, then /approve {proposal}")
            self._offer_senior_review()

    def _cmd_scope(self, argument: str) -> None:
        task_text, _, paths = argument.partition(" ")
        if not task_text or not paths.strip():
            raise UsageError()
        task = self._task(task_text)
        if is_read_only_task(task):
            raise CodingRunError("READ_ONLY_TASK", "This task only reads files; it needs no scope.")
        service = CodingRunService(
            self.db,
            workforce=self.orchestrator.workforce,
            guard=self.orchestrator.permission_guard,
            confirm=_confirm_tui_ask_action,
        )
        scope = service.declare_scope(self._require_project(), task, paths.split())
        self._say(f"Task {short_id(task.id)} may change: {', '.join(scope)}", style="green")

    def _reopen(self, task: Task) -> None:
        """Make an interrupted, paused or failed task ready to run again."""
        status = TaskStatus(task.status)
        if status in {TaskStatus.INTERRUPTED, TaskStatus.PAUSED, TaskStatus.BLOCKED}:
            transition_task(task.status, TaskStatus.READY)
            task.status = TaskStatus.READY.value
            task.error_message = None
            self.db.commit()
        elif status is TaskStatus.FAILED:
            DAGScheduler(self.db).retry(task.id)
        elif status not in {TaskStatus.READY, TaskStatus.QUEUED}:
            raise CodingRunError(
                "NOTHING_TO_RESUME", f"Task {short_id(task.id)} is {task.status}."
            )

    def _cmd_resume(self, argument: str) -> None:
        text, _ = self._one(argument)
        try:
            task = self._task(text)
        except IdLookupError as task_error:
            try:
                session = resolve_record(self.db, SessionRow, text, label="session")
            except IdLookupError:
                raise IdLookupError(f"No task or session matches '{text}'.") from task_error
            self._resume_session(self._in_project(session, "session"))
            return
        if task.status == TaskStatus.VERIFYING.value:
            if self._propose_again(task):
                return
            reason = self._send_back(task)
            if reason is not None:
                self._say(f"Sent back for correction: {reason}")
                if self.guided:
                    self._go_on_with(task)
                    return
                self._say_run_again(task)
                return
            self._refuse_waiting(task)
        self._reopen(task)
        if self.guided:
            self._go_on_with(task)
            return
        self._say(f"Task {short_id(task.id)}: {task.status}", style="green")
        last = (
            self.db.query(SessionRow)
            .filter(SessionRow.task_id == task.id)
            .order_by(SessionRow.created_at.desc())
            .first()
        )
        if last is not None:
            self._say(f"Continue the last session with /resume {short_id(last.id)}.")

    def _refuse_waiting(self, task: Task) -> None:
        """Explain why a task with a finished change does not simply run again."""
        proposal = latest_proposal(self.db, task)
        if proposal is None:
            return
        identifier = short_id(proposal.id)
        if proposal.status == "CHECKS_FAILED":
            raise CodingRunError(
                "CHECKS_NOT_RUN",
                f"The agent cannot solve this: {proposal.error_message}. Then run the checks "
                f"again: /verify {identifier}",
            )
        raise CodingRunError(
            "WAITS_FOR_REVIEW",
            "The change waits for your decision. To have it corrected, first say what is wrong: "
            f"/deny {identifier} <what is wrong>",
        )

    def _send_back(self, task: Task) -> str | None:
        try:
            return reopen_for_correction(self.db, task)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            self.db.rollback()
            raise CodingRunError(
                "CANNOT_BE_CORRECTED",
                f"{exc} Cancel this task and start again with /plan --new <objective>.",
            ) from exc

    def _say_run_again(self, task: Task) -> None:
        scope = CodingRunService(
            self.db,
            workforce=self.orchestrator.workforce,
            guard=self.orchestrator.permission_guard,
            confirm=_confirm_tui_ask_action,
        ).declared_scope(task)
        known = "" if scope else f" --scope {suggested_scope(self.db, task, self.project_root)}"
        self._hint(
            f"Next: /run {short_id(task.id)}{known}  (the agent gets the reason and corrects its "
            "own work)"
        )

    def _propose_again(self, task: Task) -> bool:
        """Finished work without a proposal cannot be reviewed, so make the proposal now."""
        exists = self.db.query(IntegrationProposal).filter_by(task_id=task.id).count()
        workspace = self.db.get(Workspace, task.workspace_id) if task.workspace_id else None
        if exists or workspace is None:
            return False
        human = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout).is_interactive()
        service = CodingRunService(
            self.db,
            workforce=self.orchestrator.workforce,
            guard=self.orchestrator.permission_guard,
            confirm=_confirm_tui_ask_action,
            human_actor="tui" if human else None,
        )
        result = CodingRunResult(
            status="completed", task_id=task.id, worker_id="", session_id=""
        )
        result = service.propose(result, self._require_project(), task, workspace)
        if result.proposal_id is None:
            self._error(f"No proposal was created: {result.proposal_error}")
            return True
        proposal = short_id(result.proposal_id)
        self._say(f"Proposal {proposal}: {result.proposal_status}")
        self._hint(f"Review it with /diff {proposal}, then /approve {proposal}")
        return True

    def _resume_session(self, session: SessionRow) -> None:
        task = self.db.get(Task, session.task_id) if session.task_id else None
        provider = self.db.get(Provider, session.provider_id)
        if task is None or provider is None:
            raise CodingRunError("NOTHING_TO_RESUME", "This session has no task to continue.")
        self.orchestrator.workforce.rehydrate_from_db(session.project_id)
        self._reopen(task)
        self._run_real_coding_turn(
            provider.provider_type, task_text=task.id, resume_session_id=session.id
        )

    def _cmd_pause(self, argument: str) -> None:
        text, _ = self._one(argument)
        try:
            task = DAGScheduler(self.db).pause(self._task(text).id)
        except ValueError as exc:
            self._error(exc)
            return
        self._say(f"Task {short_id(task.id)}: {task.status}")

    def _cmd_cancel(self, argument: str) -> None:
        text, _ = self._one(argument)
        if text.upper().startswith("W-"):
            worker = self.orchestrator.workforce.cancel_worker(self._worker(text).worker_id)
            self._say(f"Cancelled worker {worker.worker_id}")
            return
        task = self._task(text)
        try:
            DAGScheduler(self.db).cancel(task.id)
        except ValueError as exc:
            self._error(exc)
            return
        self.orchestrator.workflows.sync_objective(task)
        self._say(f"Task {short_id(task.id)}: {task.status}")

    def _cmd_workflow(self, argument: str) -> None:
        workflows = self.orchestrator.workflows
        if not argument:
            table = self._table("Workflows", "ID", "Name", "Steps", "Yours")
            for item in workflows.list_workflows():
                table.add_row(
                    item.id, Text(item.name), str(len(item.steps)), "yes" if item.custom else "no"
                )
            self.console.print(table)
            return
        word = argument.split()[0].lower()
        if word == "discard":
            self._draft_workflow = None
            self._say("Draft discarded.")
            return
        if word == "save":
            if self._draft_workflow is None:
                self._say("There is no draft. Describe one with /workflow <description>.")
                return
            try:
                path = workflows.save_custom_workflow(self._draft_workflow, approved=True)
            except ValueError as exc:
                self._error(exc)
                return
            self._say(f"Saved '{self._draft_workflow.id}' to {path}", style="green")
            self._draft_workflow = None
            return
        template = workflows.get_workflow(argument)
        draft = template is None
        if template is None:
            template = self._draft_workflow = workflows.propose_custom_workflow(argument)
        self._say(f"{template.name}: {template.plan_summary}")
        table = self._table(f"Steps of {template.id}", "Step", "Name", "Role", "Waits for")
        for step in template.steps:
            waits = ", ".join(step.depends_on) or "nothing"
            table.add_row(step.step_id, Text(step.name), step.role.value, waits)
        self.console.print(table)
        if draft:
            self._say("This is a draft. Keep it with /workflow save, or /workflow discard.")

    # -- review ----------------------------------------------------------------------------

    def _cmd_diff(self, argument: str) -> None:
        if argument:
            text, _ = self._one(argument)
            proposal = self._proposal(text)
            interactive = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout).is_interactive()
            print_diff(
                self.console,
                f"Proposal {short_id(proposal.id)} [{proposal.status}] "
                f"{proposal.source_branch} -> {proposal.target_branch}",
                proposal.diff_text or "",
                page=interactive,
            )
            if self.guided and proposal.status in WAITING:
                self._decide_and_go_on(proposal, shown=True)
            return
        waiting = self._open_changes() if self.guided else []
        if len(waiting) == 1:
            self._decide_and_go_on(waiting[0])
            return
        project = self.project
        rows = (
            IntegrationProposalService(self.db).list_proposals(project_id=project.id)
            if project is not None
            else []
        )
        if not rows:
            self._say("There are no proposals yet.")
            return
        table = self._table(f"Proposals ({len(rows)})", "Proposal", "Status", "Into", "Files")
        for row in rows[:20]:
            files = ", ".join((row.changed_files_json or [])[:4])
            table.add_row(short_id(row.id), row.status, row.target_branch, Text(files))
        self.console.print(table)

    def _cmd_verify(self, argument: str) -> None:
        if not argument:
            pending = (
                self.db.query(Approval)
                .join(Task, Approval.task_id == Task.id)
                .filter(
                    Approval.approval_status == "pending",
                    Task.project_id == self._require_project().id,
                )
                .count()
            )
            self._cmd_diff("")
            self._say(f"{pending} pending request(s). Re-run checks with /verify <proposal>.")
            return
        text, _ = self._one(argument)
        proposal = self._proposal(text)
        was_approved = proposal.status == "APPROVED"
        if proposal.status == "REJECTED":
            self._say(f"You rejected this before: {proposal.rejected_reason}", style="yellow")
        human = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout).is_interactive()
        try:
            proposal = IntegrationProposalService(self.db).refresh_proposal(
                proposal.id, human_actor="tui" if human else None
            )
        except PROPOSAL_ERRORS as exc:
            self._error(exc)
            return
        done = self.db.get(Task, proposal.task_id)
        if done is not None and done.status == TaskStatus.COMPLETED.value:
            self.orchestrator.workflows.sync_objective(done)
            self._say(proposal.error_message or "This change is done.", style="green")
            return
        self._say(f"Proposal {short_id(proposal.id)}: {proposal.status}")
        for check in (proposal.verification_json or {}).get("checks") or []:
            self._say(f"  {check['check_type']}: {check['status']}  {check['command']}")
        if proposal.error_message:
            self._say(proposal.error_message, style="yellow")
            self._say_failed_checks(proposal)
        elif (proposal.verification_json or {}).get("all_passed") is not True:
            missing = missing_programs(proposal.verification_json)
            self._say(missing or NO_CHECKS, style="yellow")
            identifier = short_id(proposal.id)
            self._say(f"Or approve it as it is: /approve {identifier} --accept-unverified")
        if was_approved and proposal.status != "APPROVED":
            self._hint(
                "Checking it again ended your approval. Before merging, approve it once more: "
                f"/approve {short_id(proposal.id)}",
                style="yellow",
            )

    def _say_failed_checks(self, proposal: IntegrationProposal) -> None:
        output = failed_check_output(self.db, proposal, limit=1500)
        if output:
            self._say(output)
        if output or has_conflicts(proposal):
            self._hint(f"To have it corrected: /resume {short_id(proposal.task_id)}")

    def _say_review_state(self, proposal: IntegrationProposal) -> None:
        notice = review_notice(self.db, proposal)
        if notice is not None:
            text, review = notice
            identifier = short_id(review.id)
            command = f"/run {identifier}"
            if review.status == TaskStatus.COMPLETED.value:
                command = f"/run --senior {identifier}"
            elif review.status in _STOPPED:
                command = f"/resume {identifier}, then /run {identifier}"
            self._hint(f"{text}: {command}", style="yellow")

    def _request_or_proposal(self, text: str) -> Approval | IntegrationProposal:
        try:
            return self._proposal(text)
        except IdLookupError as proposal_error:
            try:
                request = resolve_record(self.db, Approval, text, label="request")
            except IdLookupError:
                raise IdLookupError(f"No proposal or request matches '{text}'.") from proposal_error
            owner = self.db.get(Task, request.task_id)
            if owner is None or owner.project_id != self._require_project().id:
                raise IdLookupError("That request belongs to another project.") from proposal_error
            return request

    @staticmethod
    def _require_person(command: str, flags: set[str]) -> None:
        """Typing the command is the confirmation, but only if a person typed it."""
        interactive = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout).is_interactive()
        if not interactive and "--yes" not in flags:
            raise CodingRunError(
                "CONFIRMATION_DENIED",
                f"{command} from a script needs --yes, because nobody is there to confirm it.",
            )

    def _cmd_approve(self, argument: str) -> None:
        text, flags = self._one(argument, flags=("--accept-unverified", "--yes"))
        row = self._request_or_proposal(text)
        self._require_person("/approve", flags)
        if isinstance(row, Approval):
            self._resolve_request(row, approved=True)
            return
        try:
            proposal = IntegrationProposalService(self.db).approve(
                row.id, actor="tui", accept_unverified="--accept-unverified" in flags
            )
        except UnverifiedProposalError:
            self._error("No checks have passed for this proposal.")
            if missing := missing_programs(row.verification_json):
                self._say(missing)
            elif (row.verification_json or {}).get("status") == "NOT_CONFIGURED":
                self._say(NO_CHECKS)
            else:
                self._say(f"Run them with /verify {short_id(row.id)}")
            self._say(f"Or approve it as it is: /approve {short_id(row.id)} --accept-unverified")
            return
        except PROPOSAL_ERRORS as exc:
            self._error(exc)
            return
        proposal_id = short_id(proposal.id)
        self._say(f"Proposal {proposal_id}: {proposal.status}", style="green")
        self._say_review_state(proposal)
        hint = f"/apply {proposal_id}"
        project = self._require_project()
        if IntegrationProposalService(self.db).git_manager.is_protected_branch(
            project, proposal.target_branch
        ):
            hint += " --allow-protected"
        if not self._merging:
            self._say(f"Merge it into {proposal.target_branch} with {hint}")

    def _resolve_request(self, row: Approval, *, approved: bool) -> None:
        ApprovalService(self.db).expire_pending()
        resolved = ApprovalService(self.db).resolve(row.id, approved=approved, resolved_by="tui")
        assert resolved is not None
        self._say(f"Request {short_id(resolved.id)}: {resolved.approval_status}")

    def _cmd_deny(self, argument: str) -> None:
        text, _, reason = argument.strip().partition(" ")
        if not text:
            raise UsageError()
        row = self._request_or_proposal(text)
        if isinstance(row, Approval):
            self._resolve_request(row, approved=False)
            return
        try:
            proposal = IntegrationProposalService(self.db).reject(
                row.id, actor="tui", reason=reason.strip() or "The reviewer gave no reason"
            )
        except PROPOSAL_ERRORS as exc:
            self._error(exc)
            return
        self._say(f"Proposal {short_id(proposal.id)}: {proposal.status}")
        self._hint(f"To have it corrected: /resume {short_id(proposal.task_id)}")

    def _elsewhere(self) -> str:
        """Name the folder if it is not the one the person is in, as from a linked worktree."""
        here = Path.cwd().resolve()
        return "" if here.is_relative_to(self.project_root) else f" in {self.project_root}"

    def _cmd_apply(self, argument: str) -> None:
        text, flags = self._one(argument, flags=("--allow-protected", "--yes"))
        row = self._proposal(text)
        self._require_person("/apply", flags)
        try:
            proposal = IntegrationProposalService(self.db).apply(
                row.id, actor="tui", allow_protected="--allow-protected" in flags
            )
        except PROPOSAL_ERRORS as exc:
            self._error(f"Apply blocked: {exc}")
            if row.status == "READY_FOR_REVIEW":
                self._hint(f"Approve it first: /approve {short_id(row.id)}")
            if row.status == "CHECKS_FAILED" and has_conflicts(row):
                self._hint(
                    f"To have it combined with the newer version: /resume {short_id(row.task_id)}"
                )
            return
        task = self.db.get(Task, proposal.task_id)
        if task is not None:
            self.orchestrator.workflows.sync_objective(task)
        self._say(
            f"Merged into {proposal.target_branch}{self._elsewhere()} as "
            f"{(proposal.merge_commit or '')[:12]}. "
            "Nothing was pushed.",
            style="green",
        )
        for name in (proposal.verification_json or {}).get("delivered") or []:
            self._say(f"New in your folder: {about_result(self.project_root, name)}", style="green")
        for path in (proposal.verification_json or {}).get("not_delivered") or []:
            self._say(f"Could not be put into your folder, so it lies here: {path}", style="yellow")
        self._say_later(task)
        signs = run_git(self.project_root, "config", "--get-all", "commit.gpgSign", check=False)
        if "true" in signs.stdout.split():
            self._say(
                "You sign your commits. AgentOS cannot do that for you, so these are unsigned.",
                style="yellow",
            )
        if proposal.error_message:
            self._say(proposal.error_message, style="yellow")
        self._update_memory(self._require_project())
        if not self.guided:
            self._say_next()

    # -- inspect ---------------------------------------------------------------------------

    def _cmd_status(self, _argument: str) -> None:
        self.render_banner()

    def _cmd_tasks(self, argument: str) -> None:
        _positions, flags, _ = parse_arguments(argument, flags=("--all",))
        project = self.project
        query = self.db.query(Task).filter(Task.project_id == (project.id if project else ""))
        rows = query.order_by(Task.created_at.asc()).all()
        everything = "--all" in flags
        shown = [t for t in rows if everything or t.status not in FINISHED_TASK_STATES]
        table = self._table(f"Tasks ({len(shown)} of {len(rows)})", "Task", "Status", "Name", "Of")
        for task in shown:
            parent = short_id(task.parent_task_id)
            table.add_row(short_id(task.id), task.status, Text(task.name), parent)
        self.console.print(table)

    def _cmd_dag(self, _argument: str) -> None:
        self._print_dag("Tasks")

    def _cmd_sessions(self, _argument: str) -> None:
        project = self.project
        rows = (
            self.db.query(SessionRow)
            .filter(SessionRow.project_id == (project.id if project else ""))
            .order_by(SessionRow.created_at.desc())
            .limit(30)
            .all()
        )
        table = self._table("Sessions", "Session", "Status", "Agent", "Task")
        for row in rows:
            provider = self.db.get(Provider, row.provider_id)
            name = provider.provider_type if provider else "unknown"
            table.add_row(short_id(row.id), row.status, name, short_id(row.task_id))
        self.console.print(table)

    def _cmd_team(self, _argument: str) -> None:
        summary = self.orchestrator.summarize_workspace()
        self._say(
            f"{summary.get('project_name')}: {summary.get('active_workers')} active of "
            f"{summary.get('total_workers')} workers, {summary.get('workflows_available')} "
            f"workflows, reasoning {summary.get('reasoning_profile')}, "
            f"permission {summary.get('permission_mode')}"
        )

    def _cmd_workers(self, _argument: str) -> None:
        workers = self.orchestrator.workforce.list_workers()
        if not workers:
            self._say("No workers yet.")
            return
        table = self._table("Workers", "Worker", "Status", "Role", "Agent", "Task")
        for worker in workers:
            table.add_row(
                worker.worker_id,
                worker.status,
                worker.role.value,
                worker.provider_type,
                short_id(worker.task_id) or "none",
            )
        self.console.print(table)

    def _cmd_worker(self, argument: str) -> None:
        text, _ = self._one(argument)
        self._say(self._worker(text).model_dump_json(indent=2))

    def _cmd_logs(self, argument: str) -> None:
        text, _ = self._one(argument)
        for entry in self._worker(text).history:
            self._say(f"  {entry}")

    def _cmd_messages(self, _argument: str) -> None:
        project = self.project
        messages = self.orchestrator.workforce.list_messages(project.id) if project else []
        self._say(f"Messages: {len(messages)}")
        for item in messages[:10]:
            self._say(f"  {short_id(item.id)} {item.message_type}: {item.delivery_status}")

    def _cmd_queue(self, _argument: str) -> None:
        runs = (
            self.db.query(WorkerRun)
            .outerjoin(Task, WorkerRun.task_id == Task.id)
            .filter(
                WorkerRun.execution_status.in_(("queued", "running")),
                or_(WorkerRun.task_id.is_(None), Task.project_id == self._require_project().id),
            )
            .all()
        )
        self._say(f"Queued or active model runs: {len(runs)}")
        for run in runs:
            model = f"{run.provider_type}:{run.model_id}"
            self._say(f"  {run.request_id} {model} {run.execution_status}")

    def _cmd_usage(self, _argument: str) -> None:
        found = measure(self.db, self._require_project())
        self._say(f"Inference workers: {found.inference.text()}")
        self._say(f"Senior agents: {found.senior.text()}")
        if found.api_seniors.turns:
            self._say(f"API models at senior level: {found.api_seniors.text()}")
        accepted = sum(rate.accepted for rate in found.rates)
        judged = sum(rate.judged for rate in found.rates)
        self._say(f"Answers of inference workers accepted: {accepted} of {judged}")
        self._say("More: agentos usage", style="dim", copyable=True)
        self._say("Paid APIs are off. Remaining quota is not known.")

    _cmd_cost = _cmd_usage

    def _cmd_graph(self, _argument: str) -> None:
        project = self.project
        state = (
            self.db.query(GraphSyncState).filter(GraphSyncState.project_id == project.id).first()
            if project is not None
            else None
        )
        if state is None:
            self._say("This project is not indexed yet. Run `agentos graph index`.")
            return
        self._say(
            f"Graph: {state.node_count} nodes, {state.edge_count} edges, "
            f"revision {state.indexed_revision}, {state.pending_sync_state}"
        )

    def _cmd_memory(self, _argument: str) -> None:
        project = self._require_project()
        self._update_memory(project)
        proposals = (
            self.db.query(MemoryProposal)
            .filter(MemoryProposal.project_id == project.id, MemoryProposal.status == "pending")
            .count()
        )
        files = ContextFiles(self.db, project)
        manifest = files.manifest()
        self._say(
            f"Project memory, revision {manifest['revision']}: {proposals} proposal(s) to review, "
            f"{len(Projector(self.db, project).waiting())} update(s) waiting"
        )
        for name, (_owner, purpose) in FILES.items():
            self._say(f"  {name}: {purpose}", style="dim")
        self._say(f"In {files.folder}", style="dim", copyable=True)

    # -- settings --------------------------------------------------------------------------

    def _cmd_providers(self, _argument: str) -> None:
        table = self._table("Providers", "Provider", "Kind", "Health", "Sign-in")
        for row in self.db.query(Provider).order_by(Provider.provider_type.asc()).all():
            kind = (row.capabilities_json or {}).get("category")
            senior = "API model at senior level" if is_api_senior(row.provider_type) else None
            table.add_row(
                row.provider_type,
                senior or ("models" if kind == "inference" else "coding agent"),
                row.health_status,
                row.authentication_status,
            )
        self.console.print(table)

    def _cmd_models(self, _argument: str) -> None:
        table = self._table("Inference models", "Model", "Provider", "Runs", "Cost")
        models = InferenceModelRegistry(self.db).list_models(enabled_only=False)
        usable = [model for model in models if could_be_used(model)]
        for model in usable:
            table.add_row(
                model.model_id,
                model.provider_type,
                model.execution_location,
                model.cost_classification.value,
            )
        self.console.print(table)
        if left := len(models) - len(usable):
            self._say(f"{left} more cannot be used. `agentos models discover --all` lists them.")

    def _cmd_agents(self, _argument: str) -> None:
        table = self._table("Agents", "Agent", "Kind", "State")
        table.add_row("orchestrator", "AgentOS", "active")
        rows = {row.provider_type: row for row in self.db.query(Provider).all()}
        for name in self._agents():
            state = rows[name].health_status if name in rows else "not used yet"
            if until := SeniorPool(self.db).unavailable_until(name):
                state = f"left out until {until.astimezone():%d %b %H:%M}"
            kind = "API model at senior level" if is_api_senior(name) else "coding agent"
            table.add_row(name, kind, state if self._installed(name) else "not installed")
        for agent in self.db.query(Agent).all():
            table.add_row(agent.logical_role, "role", "enabled" if agent.enabled else "disabled")
        self.console.print(table)

    def _cmd_tools(self, _argument: str) -> None:
        from app.mcp.server import TOOL_REGISTRY

        self._say(
            f"{len(TOOL_REGISTRY)} tools are available to MCP clients. "
            "List them with `agentos tools list`."
        )

    def _save_policy(self, setting: str, value: str) -> None:
        """Keep a setting for later sessions. Widening what agents may do needs a yes."""
        try:
            current: PolicyConfig = self.policy_service.load()
            proposed = PolicyConfig.model_validate({**current.model_dump(), setting: value})
            if proposed == current:
                return
            confirmed = False
            if is_authority_widening(current, proposed):
                confirmed = _confirm_tui_ask_action(f"Keep {value} for future sessions too?")
                if not confirmed:
                    option = setting.replace("_", "-")
                    self._say(
                        f"This applies to this session only. To keep it: "
                        f"agentos policy set --{option} {value} --confirm"
                    )
                    return
            self.policy_service.save(proposed, confirmed=confirmed)
            self.policy = proposed
            self._say("Saved for future sessions.")
        except (PolicyConfigError, ValueError) as exc:
            self._error(f"The setting was not saved: {exc}")

    def _cmd_permission(self, argument: str) -> None:
        guard = self.orchestrator.permission_guard
        if not argument:
            self._say(f"Permission mode: {guard.mode.value}")
            self._say(
                "READ_ONLY and PLAN change nothing. ASK confirms each change. "
                "AUTO_EDIT allows edits inside a task's declared files.",
                style="dim",
            )
            return
        try:
            mode = self._mode_authority.set_mode(argument, actor="human_tui")
        except ValueError:
            valid = ", ".join(item.value for item in PermissionMode)
            self._error(f"Unknown permission mode '{argument}'. Choose: {valid}")
            return
        self._say(f"Permission mode set to {mode.value}", style="green")
        self._save_policy("permission_mode", mode.value)

    def _cmd_mode(self, argument: str) -> None:
        if not argument:
            self._say(f"Current mode: {self.active_mode.value}")
            return
        try:
            selected = RoutingMode(argument.lower())
        except ValueError:
            valid = ", ".join(mode.value for mode in RoutingMode)
            self._error(f"Invalid mode '{argument}'. Choose: {valid}")
            return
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
        self._say(f"Routing mode updated to {selected.value}", style="green")
        if selected in {RoutingMode.FREE_ONLY, RoutingMode.LOCAL_ONLY}:
            self._save_policy("routing_mode", selected.value.upper())
        else:
            self._say("This applies to this session only. Paid models stay blocked.")

    def _cmd_routing(self, argument: str) -> None:
        self._say(f"Active routing mode: {self.active_mode.value}")
        if argument:
            decisions = InferenceRouter(self.db).explain_task(self._task(argument).id)
            if not decisions:
                self._say("Nobody was chosen for this task yet.")
            for decision in decisions:
                for line in explained(decision):
                    self._say(f"  {line}")

    def _cmd_reasoning(self, argument: str) -> None:
        if not argument:
            self._say(f"Reasoning profile: {self.orchestrator.reasoning_profile.value}")
            return
        text, flags = self._one(argument, flags=("--confirm",))
        try:
            spec = resolve_reasoning_profile(text, explicit_maximum_opt_in="--confirm" in flags)
        except PermissionError:
            self._error("MAXIMUM uses the most model calls, so it needs an explicit yes.")
            self._say("To turn it on: /reasoning MAXIMUM --confirm")
            return
        except ValueError:
            valid = ", ".join(item.value for item in ReasoningProfile)
            self._error(f"Unknown reasoning profile '{text}'. Choose: {valid}")
            return
        self.orchestrator.reasoning_profile = spec.profile
        self._say(
            f"Reasoning profile set to {spec.profile.value} for this session: up to "
            f"{spec.max_model_calls} model calls and {spec.context_token_budget} context tokens.",
            style="green",
        )

    # -- session ---------------------------------------------------------------------------

    def _cmd_help(self, argument: str) -> None:
        if argument:
            name = "/" + argument.strip().lstrip("/").lower()
            spec = COMMANDS_BY_NAME.get(name)
            if spec is None:
                self._say(f"Unknown command: {name}. Type /help.", style="yellow")
                return
            self._say(f"{spec.name} {spec.usage}".rstrip(), style="bold")
            self._say(spec.summary)
            return
        for group in GROUPS:
            self._say(group, style="bold")
            for spec in COMMANDS:
                if spec.group == group:
                    self._say(f"  {spec.name:<12} {spec.summary}")
        self._say(
            "\nShort IDs work everywhere. Tab completes, Up recalls, Ctrl+C stops a run.\n"
            'For several lines, start with """ or end a line with \\.',
            style="dim",
        )

    def _cmd_clear(self, _argument: str) -> None:
        self.console.clear()
        if self.guided:
            self._welcome()
        else:
            self.render_banner()

    def _cmd_compact(self, _argument: str) -> None:
        if not self.history:
            self._say("Nothing to compact.")
            return
        self.compacted_summary = (
            f"{len(self.history)} turns compacted; last={self.history[-1]['content'][:120]}"
        )
        self.history = self.history[-2:]
        self._say(f"Context compacted: {self.compacted_summary}", style="green")

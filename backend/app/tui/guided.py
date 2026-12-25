"""What AgentOS does by itself at a real terminal: work through the steps, show each change, and
ask one question where a person has to decide. Piped input keeps the single commands."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.panel import Panel
from rich.text import Text
from sqlalchemy import func

from app.core.dag_scheduler import DAGScheduler
from app.core.roles import REVIEWER_ROLES
from app.credentials.registry import ProviderCategory, ProviderConnectionRegistry
from app.database.models import (
    IntegrationCheck,
    IntegrationProposal,
    ProposalStatus,
    ProviderCredential,
    Task,
    WorkerRun,
    Workspace,
)
from app.database.session import create_session_factory
from app.inference.free_models import is_api_senior
from app.inference.registry import InferenceModelRegistry
from app.paths import resolve_app_paths
from app.routing.senior_pool import SeniorPool
from app.security.file_policy import is_sensitive_name
from app.security.git import run_git
from app.services.coding_run_service import CodingRunError, is_read_only_task
from app.services.correction import can_be_corrected, has_conflicts
from app.services.delegated_step_service import FREE_COSTS
from app.services.history import can_start, start_history
from app.services.id_lookup import short_id
from app.services.outcomes import (
    about_result,
    loads_something,
    open_for_person,
    pages_of,
    to_look_at,
)
from app.services.project_service import repository_problem
from app.services.review_state import latest_proposal, proposal_under_review
from app.tui.board import Board
from app.tui.menu import Choice, choose
from app.tui.prompt import TerminalPromptDriver
from app.tui.render import print_answer, print_change, print_diff
from app.workforce.permissions import PermissionMode
from app.workspaces.integration import GitIntegrationError

if TYPE_CHECKING:
    from collections.abc import Iterable

DONE, FAILED, STOPPED = 0, 1, 2
SHOWN_LINES = 80  # Of a change. The rest is one key away.
# "Make it funnier", "now translate this into German".
_MEANS_THE_LAST = re.compile(
    r"\W*(?:(?:now|please|and|also|then|ok|can you|could you)\W+)*"
    r"(?:make|shorten|lengthen|rewrite|rephrase|reword|translate|turn|convert|improve|fix|change|"
    r"extend|expand|simplify|polish|proofread|correct|update|redo|summari[sz]e|add to|remove from)"
    # "Update this folder's README" and "fix this error: ..." name something else.
    r"\s+(?:(?:it|them)\b|(?:this|that)(?=\s*(?:$|[.,!?])|\s+(?:in|into|to|for|with|more|less|a|"
    r"shorter|longer|funnier|warmer|simpler|clearer|friendlier|nicer|better|smaller|bigger|softer|"
    r"stronger|easier)\b))",
    re.I,
)
_MAKES_FROM = re.compile(r"\W*(?:\w+\W+){0,3}?(?:translate|turn|convert|summari[sz]e)\b", re.I)
SHOWN_RESULT = 6_000  # Bytes of a text that a program made.
OPEN = frozenset({"READY_FOR_REVIEW", "APPROVED"})
WAITING = OPEN | {"CHECKS_FAILED"}
_MODE_KEY_ORDER = (PermissionMode.ASK, PermissionMode.AUTO_EDIT, PermissionMode.PLAN)
_MODE_WORDS = {
    PermissionMode.READ_ONLY: "reads only",
    PermissionMode.PLAN: "plans only",
    PermissionMode.ASK: "asks before changes",
    PermissionMode.AUTO_EDIT: "edits the files you name",
}
_FILE = re.compile(r"""(?<![\w@])@(?:"([^"\n]+)"|([^\s"]+))""")
_MAY_HOLD_SECRETS = re.compile(
    r"(?:credential|secret|passw)[^/]*\.(?:txt|csv|json|ya?ml|ini|cfg|conf|toml|xml)\Z", re.I
)
SHORTCUTS = (
    ("/", "commands"),
    ("@", "name a file"),
    ("Shift+Tab", "change what agents may do"),
    ("Alt+Enter", "new line"),
    ("Up / Ctrl+R", "earlier input, search in it"),
    ("Ctrl+C", "stop a run, discard input; twice to leave"),
    ("Ctrl+L", "clear the screen"),
)


def _private(name: str) -> bool:
    """Whether a file is likely to hold secrets, so that it is not even suggested."""
    return is_sensitive_name(name) or _MAY_HOLD_SECRETS.search(name) is not None


class GuidedWork:
    """Part of ``AgentOSTerminal``. ``guided`` is only true at a real terminal."""

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    guided = False
    _merging = False  # The menu merges, so no command has to be typed for it.
    _listed: tuple[float, list[str]] = (0.0, [])
    _facts: tuple[str, ...] = ()

    # -- the input box ----------------------------------------------------------------------

    def _project_files(self) -> Iterable[str]:
        """Files of this project for ``@``, without those that may hold secrets."""
        looked, names = self._listed
        if time.monotonic() - looked > 5 or not names:
            listed = run_git(
                self.project_root, "ls-files", "-z", "-co", "--exclude-standard", check=False
            ).stdout.split("\0")
            names = [
                name
                for name in listed
                if name and '"' not in name and name.isprintable() and not _private(name)
            ]
            self._listed = (time.monotonic(), names)
        return names

    def _without_marks(self, text: str) -> str:
        """``@src/a.py`` names a file. The agents only need its path."""

        def plain(found: re.Match[str]) -> str:
            name = found[1] or found[2]
            path = name.rstrip(".,;:!?)")
            try:
                exists = (self.project_root / path).exists()
            except OSError:  # Such as a name that is too long to be one.
                exists = False
            return name if exists or found[1] else found[0]

        return _FILE.sub(plain, text)

    def _look_around(self) -> None:
        """Facts for the status line, once per prompt and not at every key."""
        project = self.project
        day = datetime.now(UTC) - timedelta(days=1)
        tokens = (
            self.db.query(func.sum(WorkerRun.total_tokens))
            .filter(WorkerRun.created_at > day)
            .scalar()
        )
        waiting = (
            self.db.query(IntegrationProposal)
            .filter_by(project_id=project.id)
            .filter(IntegrationProposal.status.in_(WAITING))
            .count()
            if project is not None
            else 0
        )
        try:
            branch = run_git(
                self.project_root, "branch", "--show-current", check=False
            ).stdout.strip()
        except (OSError, GitIntegrationError):
            branch = ""
        facts = [f"{waiting} change{'s' if waiting > 1 else ''} to decide"] if waiting else []
        facts.append(self.project_root.name + (f" ({branch})" if branch else ""))
        if tokens:
            facts.append(f"{tokens:,} model tokens today")
        self._facts = tuple(facts)

    def _status_parts(self) -> list[tuple[str, str]]:
        mode = self.orchestrator.permission_guard.mode
        style = "class:wide" if mode is PermissionMode.AUTO_EDIT else "class:mode"
        routing = self.active_mode.value.replace("_", " ")
        rest = " · ".join([" (Shift+Tab)", *self._facts, routing])
        words = f": {_MODE_WORDS[mode]}" if self.console.width >= 70 else ""
        return [(style, f" {mode.value}{words}"), ("", rest)]

    def _next_mode(self) -> None:
        """Shift+Tab. For this window only; `/permission` also keeps it for later ones."""
        mode = self.orchestrator.permission_guard.mode
        at = _MODE_KEY_ORDER.index(mode) if mode in _MODE_KEY_ORDER else -1
        following = _MODE_KEY_ORDER[(at + 1) % len(_MODE_KEY_ORDER)]
        self._mode_authority.set_mode(following.value, actor="human_tui")

    # -- the start --------------------------------------------------------------------------

    def _welcome(self) -> None:
        pool = SeniorPool(self.db)
        body = Text()
        body.append("AgentOS", style="bold cyan")
        body.append(f"  {self._place()}\n", style="dim")

        def line(label: str, parts: list[tuple[str, str, str]], none: str) -> None:
            body.append(f"\n{label:<13}", style="bold")
            for number, (mark, style, name) in enumerate(parts):
                body.append("  " if number else "")
                # Kept together, so that a narrow window does not break between them.
                body.append(f"{mark}\u00a0", style=style)
                body.append(name.replace(" ", "\u00a0"))
            if not parts:
                body.append(none, style="dim")

        seniors = []
        for name in self._agents():
            if self._installed(name):
                until = pool.unavailable_until(name)
                shown = name.split(":", 1)[-1].rsplit("/", 1)[-1] if is_api_senior(name) else name
                again = " (sign in)" if pool.signed_out(name) else ""
                again = again or (f" (again {until.astimezone():%d %b %H:%M})" if until else "")
                mark, style = ("○", "yellow") if again else ("●", "green")
                seniors.append((mark, style, shown + again))
        models = InferenceModelRegistry(self.db).list_models()
        free = [model for model in models if model.cost_classification in FREE_COSTS]
        usable = sorted({model.provider_type for model in free})
        line("Seniors", seniors, "none yet. Type /connect")
        found = [("●", "green", name) for name in usable]
        line("Free models", found, "none yet. Type /connect")
        self.console.print(Panel(body, border_style="cyan", expand=False, padding=(0, 1)))
        waiting = self._open_changes()
        if waiting:
            wait = "changes wait" if len(waiting) > 1 else "change waits"
            self._say(f"{len(waiting)} {wait} for your decision. Type /diff", style="yellow")
        self._say("Type ? for shortcuts, /help for all commands.", style="dim")

    def _place(self) -> str:
        home = str(Path.home())
        place = str(self.project_root)
        return "~" + place[len(home) :] if place.startswith(home + "/") else place

    def _shortcuts(self) -> None:
        for keys, meaning in SHORTCUTS:
            line = Text(f"  {keys:<13}", style="cyan")
            line.append(meaning, style="default")
            self.console.print(line)

    def _in_short(self, question: str) -> str:
        """The long path of AgentOS's own copy says nothing to a person who decides."""
        if not self.guided:
            return question
        copies = re.escape(str(resolve_app_paths().root_dir)) + r"/projects/[\w-]+/worktrees/[\w-]+"
        return re.sub(rf" in {copies}\?", " in a separate copy of the project?", question)

    def _new_board(self) -> Board | None:
        """The steps with who works on them, for the picture during a run."""
        if not self.guided or self._objective_id is None:
            return None
        if self._board is None or self._board_for != self._objective_id:
            sessions = create_session_factory(self.db.get_bind())
            self._board, self._board_for = Board(sessions, self._objective_id), self._objective_id
        return self._board

    _board: Board | None = None
    _board_for: str | None = None
    _seen_change: tuple[str, bool] = ("", False)  # What was shown last, and if all of it.

    # -- working through the steps ----------------------------------------------------------

    def _work_through(self, planned: set[str]) -> None:
        """Go on by itself until everything is done or a person has to decide."""
        while True:
            self.db.expire_all()
            change = self._change_to_decide(planned)
            if change is not None:
                if not self._decide(change, planned):
                    return
                continue
            ready = [
                task
                for task in DAGScheduler(self.db).get_ready_tasks(self._require_project().id)
                if task.id in planned
            ]
            if not ready:
                self._explain_waiting(planned)
                return
            mode = self.orchestrator.permission_guard.mode
            looks_only = {PermissionMode.PLAN, PermissionMode.READ_ONLY}
            if mode in looks_only and not is_read_only_task(ready[0]):
                self._say(
                    f"In {mode.value} mode nothing is changed, so AgentOS stops here. To go on: "
                    "Shift+Tab, then /run",
                    style="yellow",
                )
                return
            if self._run_step(ready[0].id) != DONE:
                return

    def _open_changes(self) -> list[IntegrationProposal]:
        project = self.project
        if project is None:
            return []
        return (
            self.db.query(IntegrationProposal)
            .filter_by(project_id=project.id)
            .filter(IntegrationProposal.status.in_(WAITING))
            .order_by(IntegrationProposal.created_at.desc())
            .all()
        )

    def _change_to_decide(self, planned: set[str]) -> IntegrationProposal | None:
        return next((row for row in self._open_changes() if row.task_id in planned), None)

    def _steps_with(self, task: Task) -> set[str]:
        """All steps of the objective that ``task`` belongs to."""
        if task.parent_task_id is None:
            return {task.id}
        rows = self.db.query(Task.id).filter(Task.parent_task_id == task.parent_task_id)
        return {key for (key,) in rows}

    # -- one decision -----------------------------------------------------------------------

    def _review_step(self, change: IntegrationProposal, planned: set[str]) -> Task | None:
        for task in DAGScheduler(self.db).get_ready_tasks(change.project_id):
            if task.id in planned and task.role_required in REVIEWER_ROLES:
                about = proposal_under_review(self.db, task)
                if about is not None and about.id == change.id:
                    return task
        return None

    def _show_change(self, change: IntegrationProposal, *, whole: bool = False) -> bool:
        """Print the change. True if all of it was shown."""
        diff = change.diff_text or ""
        if whole:
            title = f"Change {short_id(change.id)} for {change.target_branch}"
            print_diff(self.console, title, diff, page=True)
            return True
        return print_change(self.console, diff, limit=SHOWN_LINES)

    def _show_results(self, change: IntegrationProposal) -> tuple[Path | None, list[str]]:
        """What the programs of this change made: a person decides about that, not a script."""
        folder, names = to_look_at(self.db, change)
        if folder is not None and names:
            self._say("This came out. It goes into your folder when you merge:", style="bold")
            for name in names:
                self._say(f"  {about_result(folder, name)}")
            for name in names:
                path = folder / name
                if path.suffix.lower() in {".md", ".txt"} and path.stat().st_size <= SHOWN_RESULT:
                    self._say(f"{name}:", style="bold")
                    print_answer(self.console, path.read_text(encoding="utf-8", errors="replace"))
            return folder, names
        workspace = self.db.get(Workspace, change.workspace_id) if change.workspace_id else None
        copy = Path(workspace.worktree_path) if workspace is not None else None
        if copy is None or not copy.is_dir():
            return None, []
        return copy, pages_of(change, copy)

    def _checks(self, change: IntegrationProposal) -> tuple[bool, str]:
        facts = change.verification_json or {}
        if facts.get("all_passed") is True:
            return True, "Checks passed"
        if unknown := facts.get("not_measured"):
            return False, f"Nothing is wrong, but this was not measured: {', '.join(unknown)}"
        if facts.get("status") == "NOT_CONFIGURED":
            return False, "No checks are set up"
        return False, "The checks have not passed"

    def _decide(
        self, change: IntegrationProposal, planned: set[str], *, shown: bool = False
    ) -> bool:
        """Show a change and ask what to do with it. True to go on with the next step."""
        seen = change.diff_hash
        if shown:
            self._seen_change = (seen, True)
        if self._seen_change[0] != seen:  # After a review it is still on the screen.
            self._seen_change = (seen, self._show_change(change))
        whole = self._seen_change[1]
        self._say_quality(change)
        self._say_doubts(change.task_id)
        if change.status == "CHECKS_FAILED":
            return self._after_failed_checks(change)
        place, names = self._show_results(change)
        if place is not None and (loads := loads_something(place, names)):
            self._say(
                f"{', '.join(loads)} may load something from the internet when you open it.",
                style="yellow",
            )
        while True:
            review = self._review_step(change, planned)
            passed, checks = self._checks(change)
            into = f"Merge it into {change.target_branch}"
            merge = into if passed else f"{into} without passed checks"
            choices = [Choice("merge", merge, weighty=True)]
            if not whole:
                choices.insert(0, Choice("whole", "Show all of it first"))
            if place is not None and names:
                listed = ", ".join(names[:3]) + (" and more" if len(names) > 3 else "")
                choices.insert(0, Choice("open", "Look at the result", listed))
            if review is not None:
                choices.append(self._review_choice(review))
            if change.status == "READY_FOR_REVIEW":
                choices.append(Choice("correct", "Say what should be different"))
            choices.append(Choice("later", "Decide later", "/diff shows it again"))
            # Enter alone must never merge anything.
            harmless = next(
                number
                for value in ("open", "whole", "review", "later")
                for number, choice in enumerate(choices)
                if choice.value == value
            )
            checks += self._found_wrong(change)
            answer = choose(f"{checks}. What should happen with this change?", choices,
                            selected=harmless)  # fmt: skip
            self.db.refresh(change)
            if change.diff_hash != seen or change.status not in OPEN:
                self._say("The change is not the one shown above any more.", style="yellow")
                return change.status in OPEN
            if answer == "open" and place is not None:
                closed = [name for name in names[:6] if not open_for_person(place, name)]
                if closed:
                    self._say(f"Not opened: {', '.join(closed)}. It is in {place}", style="yellow")
            elif answer == "whole":
                whole = self._show_change(change, whole=True)
                self._seen_change = (seen, whole)
            elif answer == "review" and review is not None:
                # Whatever comes out of it, the change is still to be decided.
                return self._run_step(review.id) != STOPPED
            elif answer == "merge":
                return self._merge(change, passed)
            elif answer == "correct":
                wish = TerminalPromptDriver().ask_line("What should be different? ")
                if wish is not None:
                    return self._have_corrected(change, wish)
                self._say("Nothing was changed.")
            else:
                identifier = short_id(change.id)
                self._say(f"Nothing was merged. /diff {identifier} shows the change again.")
                return False

    def _merge(self, change: IntegrationProposal, passed: bool) -> bool:
        identifier = short_id(change.id)
        if change.status == "READY_FOR_REVIEW":
            self._merging = True
            try:
                self._cmd_approve(identifier + ("" if passed else " --accept-unverified"))
            finally:
                self._merging = False
            self.db.refresh(change)
        if change.status != "APPROVED":
            return False
        # The menu named the branch, so choosing it is the consent that a protected one needs.
        self._cmd_apply(f"{identifier} --allow-protected")
        self.db.refresh(change)
        return change.status == "MERGED"

    def _review_choice(self, review: Task) -> Choice:
        """Say so if only the author itself is left to review the change."""
        pool = SeniorPool(self.db)
        able = [
            agent
            for agent in self._capable_agents(True, review)
            if pool.unavailable_until(agent) is None
        ]
        authors = pool.authors(review)
        if able and all(agent in authors for agent in able):
            hint = f"only by {able[0]}, which wrote it"
            return Choice("review", "Have it reviewed first", hint)
        return Choice("review", "Have another agent review it first")

    def _after_failed_checks(self, change: IntegrationProposal) -> bool:
        """The checks said no, or did not run. True to go on."""
        identifier = short_id(change.id)
        if why := self._why_it_stopped(change):
            self._say(f"The program did not work: {why}", style="bold")
        else:
            self._show_results(change)
        can_correct = can_be_corrected(self.db, change)
        if can_correct:
            question = "The checks did not pass. What should happen with this change?"
            choices = [Choice("correct", "Have the agent correct it")]
        else:
            question = "The checks have not run. What should happen with this change?"
            choices = []
        choices += [Choice("check", "Run the checks"), Choice("later", "Decide later")]
        answer = choose(question, choices, selected=len(choices) - 1)
        self.db.refresh(change)
        task = self.db.get(Task, change.task_id)
        if answer == "check":
            self._cmd_verify(identifier)
            self.db.refresh(change)
            return True
        if answer == "correct" and task is not None:
            self._send_back(task)
            return self._run_step(task.id) != STOPPED
        self._say(f"Nothing was merged. /diff {identifier} brings this question back.")
        return False

    def _why_it_stopped(self, change: IntegrationProposal) -> str:
        """The last line of an error names the cause. The rest is for the one who repairs it."""
        row = (
            self.db.query(IntegrationCheck)
            .filter_by(proposal_id=change.id, check_type="program", status="FAILED")
            .order_by(IntegrationCheck.executed_at.desc())
            .first()
        )
        lines = [line.strip() for line in (row.stderr or "").splitlines()] if row else []
        return next((line[:300] for line in reversed(lines) if line), "")

    def _have_corrected(self, change: IntegrationProposal, wish: str) -> bool:
        self._cmd_deny(f"{short_id(change.id)} {wish}")
        task = self.db.get(Task, change.task_id)
        if task is None or self._send_back(task) is None:
            return False
        return self._run_step(task.id) != STOPPED

    def _decide_and_go_on(self, change: IntegrationProposal, *, shown: bool = False) -> None:
        task = self.db.get(Task, change.task_id)
        planned = self._steps_with(task) if task is not None else set()
        if task is not None and task.parent_task_id is not None:
            self._objective_id = task.parent_task_id
        if self._decide(change, planned, shown=shown):
            self._work_through(planned)

    def _go_on_with(self, task: Task) -> None:
        """Continue with a step that was interrupted or sent back, and with what follows it."""
        if task.parent_task_id is not None:
            self._objective_id = task.parent_task_id
        if self._run_step(task.id) != STOPPED:
            self._work_through(self._steps_with(task))

    def _really_meant(self, wish: str) -> bool:
        """One or two words may be a greeting. A step costs time and quota."""
        if len(wish.split()) > 2:
            return True
        answer = choose(
            f"Should AgentOS start working on '{wish}'?",
            [Choice("no", "No", key="n"), Choice("yes", "Yes, start", key="y")],
        )
        if answer != "yes":
            self._say("Not started. Say in a sentence what you want done, or type /help.")
        return answer == "yes"

    def _about_the_last(self, wish: str) -> tuple[str, str | None]:
        """"Make it shorter" is about what was merged last. Nobody else could know that.

        Returns the wish with the files it is about, and the way it has to go, if that is certain.
        """
        project = self.project
        if project is None or not _MEANS_THE_LAST.match(wish) or len(wish.split()) > 25:
            return wish, None
        last = (
            self.db.query(IntegrationProposal)
            .filter_by(project_id=project.id, status=ProposalStatus.MERGED.value)
            .order_by(IntegrationProposal.created_at.desc())
            .first()
        )
        if last is None:
            return wish, None

        def there(names: object) -> list[str]:
            listed = [str(name) for name in names] if isinstance(names, list) else []
            return [name for name in listed if (self.project_root / name).is_file()][:3]

        files = there(last.changed_files_json)
        made = there((last.verification_json or {}).get("delivered"))
        if not files or any(name in wish for name in [*files, *made]):
            return wish, None
        named = ", ".join(files)
        self._say(f"Taken to be about {', '.join(made) or named}.", style="dim")
        if made:
            # The next run of the script would undo a change in its result.
            return f"Change {named}, which makes {', '.join(made)}: {wish}", "general_task"
        verb = "From" if _MAKES_FROM.match(wish) else "Change"
        return f"{verb} {named}: {wish}", None

    def _has_history(self) -> bool:
        """Without a history nothing could be undone. Offer to start one for this folder."""
        problem = repository_problem(self.project_root)
        new = not (self.project_root / ".git").exists() or (problem or "").find("no commits") >= 0
        if problem is None or not new or not can_start(self.project_root):
            return True  # What is missing, if anything, is said after the plan.
        answer = choose(
            "This folder has no history yet. AgentOS needs one, so that you can see and undo "
            "every change. It stays on this Mac. Start one now?",
            [
                Choice("yes", "Yes, start one", "records the files as they are, with Git"),
                Choice("no", "No"),
            ],
        )
        if answer != "yes":
            self._say("Nothing was started. Up brings your text back.")
            return False
        try:
            left_out = start_history(self.project_root)
        except ValueError as exc:
            self._error(str(exc))
            return False
        self._say("The history is started. Clips, pictures and large files are not copied into it.")
        if left_out:
            self._say(f"Also left out: {', '.join(left_out[:5])}", style="dim")
        return repository_problem(self.project_root) is None

    def _waiting_changes_first(self) -> bool:
        """A waiting change may be about the same files. True to go on with the new wish."""
        waiting = self._open_changes()
        if not waiting:
            return True
        many = len(waiting) > 1
        count = f"{len(waiting)} changes wait" if many else "A change from before waits"
        answer = choose(
            f"{count} for your decision. The new work would start without it.",
            [
                Choice("decide", "Decide about it now"),
                Choice("go", "Start the new work anyway"),
                Choice("stop", "Neither"),
            ],
        )
        if answer == "decide":
            for change in waiting:
                self._decide_and_go_on(change)
            self.db.expire_all()
            left = [change for change in self._open_changes() if change in waiting]
            if left:
                self._say("The new work was not started. Up brings your text back.")
            return not left
        if answer != "go":
            self._say("Nothing was started. Up brings your text back.")
        return answer == "go"

    def _say_files_wait(self, exc: Exception) -> None:
        """Whoever holds the files may wait for a decision, or be a step that has not even run."""
        found = getattr(exc.__cause__, "conflicts", None) or []
        holders = {str(item.get("existing_task_id")) for item in found}
        waiting = [change for change in self._open_changes() if change.task_id in holders]
        if not waiting:
            self._error(str(exc))
            return
        names = ", ".join(f"/diff {short_id(change.id)}" for change in waiting)
        self._error("These files belong to a change that still waits for your decision.")
        self._say(f"Decide about it first: {names or '/diff'}. Then /run goes on here.")

    def _after_command(self, name: str, argument: str, before: set[str]) -> None:
        """After `/run` and the like: decide about the change they made, and go on."""
        if name not in {"/run", "/resume", "/verify"} or "--mock" in argument:
            return
        self.db.expire_all()
        open_now = self._open_changes()
        if name == "/verify":
            key = argument.strip()
            checked = [change for change in open_now if key and change.id.startswith(key)]
            if checked and checked[0].status in OPEN:
                self._decide_and_go_on(checked[0])
            return
        new = [change for change in open_now if change.id not in before]
        if new:
            self._decide_and_go_on(new[0])
        elif name == "/run" and not self._failed_to_start and self._objective_id is not None:
            rows = self.db.query(Task.id).filter(Task.parent_task_id == self._objective_id)
            planned = {key for (key,) in rows}
            ready = DAGScheduler(self.db).get_ready_tasks(self._require_project().id)
            if self._change_to_decide(planned) or any(task.id in planned for task in ready):
                self._work_through(planned)

    def _change_of(self, objective_id: str | None) -> IntegrationProposal | None:
        """The change of this objective that waits for the person."""
        rows = self.db.query(Task.id).filter(Task.parent_task_id == objective_id)
        return self._change_to_decide({key for (key,) in rows})

    def _run_step(self, task_id: str) -> int:
        """Run one step: ``DONE`` to go on, ``FAILED``, or ``STOPPED`` by the person."""
        self._failed_to_start = False
        try:
            task = self._task(task_id)
            change = latest_proposal(self.db, task) if task.status == "VERIFYING" else None
            if change is not None and (change.status == "CHECKS_FAILED" or has_conflicts(change)):
                self._send_back(task)
            self._cmd_run(task_id)
        except CodingRunError as exc:
            self._error(f"{exc.code}: {exc}")
            return STOPPED
        if self._failed_to_start:
            return STOPPED
        self.db.expire_all()
        task = self.db.get(Task, task_id)
        finished = task is None or task.status in {"COMPLETED", "VERIFYING"}
        return DONE if finished else FAILED

    # -- keys -------------------------------------------------------------------------------

    def _cmd_connect(self, argument: str) -> None:
        """Connect a provider without leaving the terminal."""
        import typer

        from app import cli

        name = argument.strip().lower() or self._pick_provider()
        if name is None:
            return
        try:
            cli.connect_provider(name)
            if self._ready_for_models(name) and self.guided:
                cli.models_discover(show_all=False)
                self._say(f"Now choose what it may do: /allow {name}")
        except typer.Exit:
            pass  # The reason is on the screen already.
        self.db.expire_all()

    def _ready_for_models(self, name: str) -> bool:
        row = self.db.query(ProviderCredential).filter_by(provider_type=name).first()
        category = ProviderConnectionRegistry().require(name).category
        return row is not None and category == ProviderCategory.INFERENCE

    def _pick_provider(self) -> str | None:
        connected = {
            row.provider_type
            for row in self.db.query(ProviderCredential).filter(
                ProviderCredential.revoked_at.is_(None)
            )
            if row.connection_status not in {"not_configured", "revoked"}
        }
        known = ProviderConnectionRegistry().list_all()
        if not self.guided:
            for item in known:
                state = "connected" if item.provider_type in connected else "not connected"
                self._say(f"  {item.provider_type:<13} {state}  {item.key_url or item.docs_url}")
            self._say("Connect one: /connect <name>")
            return None
        choices = [
            Choice(
                item.provider_type,
                item.display_name,
                "connected" if item.provider_type in connected else item.key_url or item.docs_url,
            )
            for item in known
        ]
        return choose(f"Which of these {len(choices)} providers?", choices)

    def _cmd_allow(self, argument: str) -> None:
        """Allow models of a connected provider."""
        import typer

        from app import cli
        from app.tui.commands import UsageError, parse_arguments

        names, flags, _ = parse_arguments(argument, flags=("--senior", "--withdraw"))
        if not names:
            raise UsageError()
        provider, *models = names
        try:
            if provider in cli.SEARCH_PROVIDERS:
                cli.models_allow_search(provider, withdraw="--withdraw" in flags)
            else:
                cli.models_allow(
                    provider,
                    models or None,
                    withdraw="--withdraw" in flags,
                    senior="--senior" in flags,
                )
        except typer.Exit:
            pass  # The reason is on the screen already.
        self.db.expire_all()

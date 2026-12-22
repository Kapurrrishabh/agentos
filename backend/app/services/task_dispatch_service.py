import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import (
    Agent,
    Approval,
    Project,
    Provider,
    ProviderEvent,
    ProviderTurn,
    Task,
    TaskCheckpoint,
)
from app.database.models import Session as SessionRow
from app.models.provider import serialize_provider_usage
from app.providers.base import AgentProvider
from app.providers.manager import ProviderManager
from app.providers.mock_provider import MockProvider
from app.security.redaction import SecretRedactor
from app.services.approval_service import ApprovalService
from app.services.workspace_service import WorkspaceService
from app.workspaces.ownership import FileOwnershipManager


class NoEligibleProviderError(RuntimeError):
    pass


class NoWorkspaceChangesError(RuntimeError):
    pass


PermissionApprover = Callable[[Approval, dict[str, object]], Awaitable[bool]]


class TaskDispatchService:
    def __init__(
        self,
        db: Session,
        provider_types: set[str] | None = None,
        permission_approver: PermissionApprover | None = None,
        allow_copilot_workspace_writes: bool = False,
    ) -> None:
        self.db = db
        self.workspace_service = WorkspaceService(db)
        self._adapters: dict[str, AgentProvider] = {}
        self.provider_types = provider_types
        self.permission_approver = permission_approver
        self.allow_copilot_workspace_writes = allow_copilot_workspace_writes

    async def _resolve_permission(
        self,
        task: Task,
        workspace_path: str,
        provider_session: SessionRow | None,
        params: dict[str, object],
    ) -> dict[str, object]:
        cancelled: dict[str, object] = {"outcome": "cancelled"}
        if self.permission_approver is None or provider_session is None:
            return cancelled

        tool_call = params.get("toolCall")
        if not isinstance(tool_call, dict):
            return cancelled
        raw_input = tool_call.get("rawInput", tool_call.get("input", {}))
        if not isinstance(raw_input, dict):
            return cancelled
        arguments = raw_input.get("arguments")
        if isinstance(arguments, dict):
            raw_input = arguments

        path_value = next(
            (
                raw_input[key]
                for key in ("path", "filePath", "file_path", "uri")
                if isinstance(raw_input.get(key), str)
            ),
            None,
        )
        tool_name = " ".join(
            str(tool_call.get(key, "")) for key in ("name", "title", "kind")
        ).lower()
        if not path_value or not any(
            word in tool_name for word in ("write", "edit", "create", "patch")
        ):
            return cancelled

        workspace_root = Path(workspace_path).resolve()
        requested_path = Path(path_value)
        if not requested_path.is_absolute():
            requested_path = workspace_root / requested_path
        requested_path = requested_path.resolve()
        if not requested_path.is_relative_to(workspace_root):
            return cancelled

        if provider_session.workspace_id:
            ownership = FileOwnershipManager(self.db)
            if not ownership.is_write_authorized(
                workspace_id=provider_session.workspace_id,
                target_path=str(requested_path),
                project_root=workspace_root,
                worktree_root=workspace_root,
            ):
                return cancelled

        options = params.get("options")
        if not isinstance(options, list):
            return cancelled
        allow_once = next(
            (
                option
                for option in options
                if isinstance(option, dict)
                and str(option.get("kind", "")).lower().replace("-", "_") == "allow_once"
                and isinstance(option.get("optionId"), str)
            ),
            None,
        )
        if allow_once is None:
            return cancelled

        approval = ApprovalService(self.db).create(
            task_id=task.id,
            session_id=provider_session.id,
            action_type="workspace_file_write",
            action_description=f"{tool_name}: {requested_path}",
            risk_classification="medium",
        )
        approved = await self.permission_approver(approval, params)
        ApprovalService(self.db).resolve(
            approval.id,
            approved=approved,
            resolved_by="cli",
        )
        if not approved:
            return cancelled
        return {"outcome": "selected", "optionId": allow_once["optionId"]}

    def _adapter(self, provider: Provider) -> AgentProvider:
        adapter = self._adapters.get(provider.provider_type)
        if adapter is not None:
            return adapter
        if provider.provider_type.startswith("mock-"):
            adapter = MockProvider()
        else:
            adapter = ProviderManager().get(provider.provider_type)
        self._adapters[provider.provider_type] = adapter
        return adapter

    async def select_provider(self, task: Task) -> Provider:
        query = self.db.query(Provider).filter(Provider.enabled.is_(True))
        if self.provider_types is not None:
            query = query.filter(Provider.provider_type.in_(self.provider_types))
        candidates = query.order_by(Provider.provider_type.asc(), Provider.id.asc()).all()
        for provider in candidates:
            if provider.health_status not in {"HEALTHY", "UNKNOWN"}:
                continue
            if provider.authentication_status not in {"AUTHENTICATED", "UNKNOWN"}:
                continue

            adapter = self._adapter(provider)
            try:
                availability = await asyncio.wait_for(
                    adapter.get_availability(),
                    timeout=min(get_settings().execution_timeout_seconds, 15),
                )
            except Exception:
                continue

            if not availability.healthy or not availability.authenticated:
                continue

            active = (
                self.db.query(SessionRow)
                .filter(
                    SessionRow.provider_id == provider.id,
                    SessionRow.status.in_(("created", "running", "blocked")),
                )
                .count()
            )
            if active >= provider.concurrency_limit:
                continue

            provider.health_status = "HEALTHY"
            provider.authentication_status = "AUTHENTICATED"
            provider.last_health_check = datetime.now(UTC)
            self.db.add(provider)
            self.db.commit()
            return provider

        raise NoEligibleProviderError(
            f"No eligible provider for task {task.id}; require role {task.role_required}"
        )

    def _resolve_agent(self, task: Task) -> Agent:
        agent = self.db.query(Agent).filter(Agent.logical_role == task.role_required).one_or_none()
        if agent is None:
            agent = Agent(
                logical_role=task.role_required,
                display_name=task.role_required.title(),
                capability_profile={},
            )
            self.db.add(agent)
            self.db.commit()
            self.db.refresh(agent)
        task.assigned_agent_id = agent.id
        self.db.add(task)
        self.db.commit()
        return agent

    @staticmethod
    def _json_safe(value):
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if type(value).__name__.endswith("View"):
            return str(value)
        if isinstance(value, dict):
            return {str(key): TaskDispatchService._json_safe(item) for key, item in value.items()}
        if isinstance(value, (list, tuple, set, frozenset)):
            return [TaskDispatchService._json_safe(item) for item in value]
        if hasattr(value, "model_dump"):
            return TaskDispatchService._json_safe(value.model_dump(by_alias=True))
        if hasattr(value, "items"):
            try:
                return {
                    str(key): TaskDispatchService._json_safe(item) for key, item in value.items()
                }
            except Exception:
                pass
        if hasattr(value, "__dict__"):
            return TaskDispatchService._json_safe(vars(value))
        return str(value)

    def _persist_event(
        self,
        provider: Provider,
        provider_session: SessionRow,
        event_type: str,
        payload: dict[str, object],
    ) -> ProviderEvent:
        event = ProviderEvent(
            provider_id=provider.id,
            session_id=provider_session.id,
            event_type=event_type,
            payload_json=self._json_safe(payload),
            event_timestamp=datetime.now(UTC),
            received_at=datetime.now(UTC),
        )
        provider_session.last_event_at = datetime.now(UTC)
        self.db.add(event)
        self.db.add(provider_session)
        self.db.commit()
        self.db.refresh(event)
        return event

    async def dispatch(self, task: Task, provider: Provider | None = None) -> str:
        selected = provider or await self.select_provider(task)
        agent = self._resolve_agent(task)
        project = self.db.get(Project, task.project_id)
        if project is None:
            raise RuntimeError("Task project not found")

        workspace = self.workspace_service.create_or_resume(project, task)
        ownership_meta = dict(workspace.file_ownership_json or {})
        ownership_meta["task_id"] = task.id
        ownership_meta["role"] = task.role_required
        ownership_meta.setdefault("files", [])
        workspace.file_ownership_json = ownership_meta
        self.db.add(workspace)
        self.db.commit()

        adapter = self._adapter(selected)
        agentos_session_id = str(uuid4())
        session_ref: dict[str, SessionRow] = {}

        async def approval_resolver(params: dict[str, object]) -> dict[str, object]:
            return await self._resolve_permission(
                task,
                workspace.worktree_path,
                session_ref.get("session"),
                params,
            )

        existing = (
            self.db.query(SessionRow)
            .filter(
                SessionRow.task_id == task.id,
                SessionRow.provider_id == selected.id,
            )
            .order_by(SessionRow.created_at.desc())
            .first()
        )

        if existing is not None and existing.provider_session_id:
            provider_session_result = await adapter.resume_session(existing.provider_session_id)
            provider_session = existing
            provider_session.status = "running"
            provider_session.workspace_id = workspace.id
            provider_session.last_event_at = datetime.now(UTC)
            self.db.add(provider_session)
            self.db.commit()
            provider_session_id = existing.provider_session_id
        else:
            provider_session = SessionRow(
                agent_id=agent.id,
                provider_id=selected.id,
                project_id=project.id,
                task_id=task.id,
                workspace_id=workspace.id,
                status="created",
            )
            self.db.add(provider_session)
            self.db.commit()
            self.db.refresh(provider_session)
            session_ref["session"] = provider_session

            session_config: dict[str, object] = {
                "agentos_session_id": agentos_session_id,
                "cwd": workspace.worktree_path,
                "approval_resolver": approval_resolver,
                "request_timeout_seconds": get_settings().execution_timeout_seconds,
            }
            if selected.provider_type == "copilot" and self.allow_copilot_workspace_writes:
                if self.permission_approver is None:
                    raise PermissionError("Copilot worktree write scope requires explicit approval")
                workspace_root = str(Path(workspace.worktree_path).resolve())
                approval = ApprovalService(self.db).create(
                    task_id=task.id,
                    session_id=provider_session.id,
                    action_type="copilot_workspace_write_scope",
                    action_description=(
                        "Allow Copilot file writes for this session only within "
                        f"{workspace_root}; shell is denied"
                    ),
                    risk_classification="medium",
                )
                approved = await self.permission_approver(
                    approval,
                    {
                        "workspace_id": workspace.id,
                        "allowed_write_root": workspace_root,
                        "shell_allowed": False,
                    },
                )
                ApprovalService(self.db).resolve(
                    approval.id,
                    approved=approved,
                    resolved_by="cli",
                )
                if not approved:
                    provider_session.status = "cancelled"
                    self.db.commit()
                    raise PermissionError("Copilot worktree write scope was rejected")
                session_config["allowed_write_root"] = workspace_root

            try:
                provider_session_result = await adapter.create_session(session_config)
            except BaseException:
                provider_session.status = "failed"
                self.db.commit()
                raise
            provider_session_id = provider_session_result.provider_session_id or ""
            provider_session.provider_session_id = provider_session_id
            provider_session.status = "running"
            provider_session.last_event_at = datetime.now(UTC)
            self.db.add(provider_session)
            self.db.commit()
            self.db.refresh(provider_session)
        session_ref["session"] = provider_session

        task.assigned_provider_id = selected.id
        task.assigned_agent_id = agent.id
        task.workspace_id = workspace.id
        self.db.add(task)
        self.db.commit()

        self._persist_event(
            selected,
            provider_session,
            "session.started",
            {
                "agentos_session_id": agentos_session_id,
                "provider_session_id": provider_session_id,
            },
        )
        self._persist_event(
            selected,
            provider_session,
            "execution.started",
            {
                "task_id": task.id,
                "workspace_id": workspace.id,
            },
        )

        turn = ProviderTurn(
            session_id=provider_session.id,
            provider_turn_id=None,
            status="running",
        )
        self.db.add(turn)
        self.db.commit()
        self.db.refresh(turn)

        context = (
            f"Engineering task: {task.name}\n"
            f"Description: {task.description}\n"
            f"Acceptance criteria: {', '.join(task.acceptance_criteria)}\n"
            f"Repository worktree: {workspace.worktree_path}\n"
            "Make the required changes in this worktree and do not modify the main branch."
        )

        try:
            result = await asyncio.wait_for(
                adapter.send_message(provider_session_id, context),
                timeout=get_settings().execution_timeout_seconds,
            )
        except TimeoutError:
            await adapter.cancel_session(provider_session_id)
            await adapter.close_session(provider_session_id)
            provider_session.status = "failed"
            turn.status = "failed"
            turn.completed_at = datetime.now(UTC)
            self.db.add(provider_session)
            self.db.add(turn)
            self.db.commit()
            self._persist_event(
                selected,
                provider_session,
                "execution.failed",
                {
                    "reason": "execution timeout",
                    "timeout_seconds": get_settings().execution_timeout_seconds,
                },
            )
            raise RuntimeError("Provider execution timed out") from None
        except asyncio.CancelledError:
            await adapter.cancel_session(provider_session_id)
            await adapter.close_session(provider_session_id)
            provider_session.status = "cancelled"
            turn.status = "cancelled"
            turn.completed_at = datetime.now(UTC)
            self.db.add(provider_session)
            self.db.add(turn)
            self.db.commit()
            self._persist_event(
                selected,
                provider_session,
                "execution.cancelled",
                {
                    "task_id": task.id,
                },
            )
            raise
        except BaseException as exc:
            await adapter.cancel_session(provider_session_id)
            await adapter.close_session(provider_session_id)
            provider_session.status = "failed"
            turn.status = "failed"
            turn.completed_at = datetime.now(UTC)
            self.db.add(provider_session)
            self.db.add(turn)
            self.db.commit()
            self._persist_event(
                selected,
                provider_session,
                "execution.failed",
                {
                    "reason": str(exc),
                },
            )
            raise

        for event in result.events:
            self._persist_event(
                selected,
                provider_session,
                str(event.event_type),
                dict(event.payload),
            )

        turn.provider_turn_id = result.provider_turn_id
        turn.status = "completed"
        turn.final_output = result.output
        turn.usage_json = SecretRedactor().redact_mapping(serialize_provider_usage(result.usage))
        turn.completed_at = datetime.now(UTC)
        provider_session.status = "completed"
        provider_session.closed_at = datetime.now(UTC)
        self.db.add(turn)
        self.db.add(provider_session)
        self.db.commit()

        changes = self.workspace_service.inspect_changes(workspace)
        if changes["modified"]:
            changes = self.workspace_service.checkpoint_successful_changes(workspace)
        ownership_meta = dict(workspace.file_ownership_json or {})
        ownership_meta["task_id"] = task.id
        ownership_meta["role"] = task.role_required
        ownership_meta["files"] = changes["files"]
        if changes.get("commit"):
            ownership_meta["head_commit"] = changes["commit"]
        workspace.file_ownership_json = ownership_meta

        checkpoint = TaskCheckpoint(
            task_id=task.id,
            checkpoint_type="provider_completed",
            payload_json={
                "provider_id": selected.id,
                "provider_session_id": provider_session_id,
                "provider_turn_id": result.provider_turn_id,
                "workspace_id": workspace.id,
                "files": changes["files"],
                "commit": changes.get("commit"),
            },
        )
        self.db.add(checkpoint)
        self.db.commit()

        self._persist_event(
            selected,
            provider_session,
            "execution.completed",
            {
                "task_id": task.id,
                "provider_turn_id": result.provider_turn_id,
                "workspace_id": workspace.id,
                "modified_files": changes["files"],
            },
        )

        await adapter.close_session(provider_session_id)
        provider_session.closed_at = datetime.now(UTC)
        self.db.add(provider_session)
        self.db.commit()
        if task.role_required == "implementer" and not changes["modified"]:
            raise NoWorkspaceChangesError(
                "Provider reported completion but made no changes in the task worktree"
            )
        return result.output

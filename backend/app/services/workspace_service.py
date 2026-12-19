import shutil
import subprocess
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models import (
    Project,
    Task,
    TaskDependency,
    TaskStatus,
    Workspace,
)


class WorkspaceDependencyMergeError(RuntimeError):
    pass


class WorkspaceService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def _git(self, cwd: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    def create_or_resume(self, project: Project, task: Task) -> Workspace:
        existing = self.db.query(Workspace).filter(Workspace.task_id == task.id).first()
        if existing is not None:
            path = Path(existing.worktree_path)
            if path.is_dir():
                self._merge_dependency_branches(task, existing)
                existing.status = "active"
                self.db.add(existing)
                task.workspace_id = existing.id
                self.db.commit()
                self.db.refresh(existing)
                return existing

        repository = Path(project.root_path).resolve()
        if not (repository / ".git").exists():
            raise RuntimeError(f"Project root is not a Git repository: {repository}")

        branch = f"agentos/task-{task.id[:8]}"
        worktree_root = repository.parent / ".agentos-worktrees" / task.id
        worktree_root.parent.mkdir(parents=True, exist_ok=True)
        dependency_branches = self._dependency_branches(task)
        base_ref = dependency_branches[0] if dependency_branches else "HEAD"

        if worktree_root.exists():
            shutil.rmtree(worktree_root)

        self._git(repository, "worktree", "add", "-b", branch, str(worktree_root), base_ref)
        base_commit = self._git(worktree_root, "rev-parse", "HEAD")
        workspace = Workspace(
            project_id=project.id,
            task_id=task.id,
            branch_name=branch,
            worktree_path=str(worktree_root),
            status="active",
            file_ownership_json={
                "task_id": task.id,
                "base_commit": base_commit,
                "base_ref": base_ref,
                "parent_task_id": task.parent_task_id,
            },
        )
        self.db.add(workspace)
        self.db.flush()
        task.workspace_id = workspace.id
        self.db.add(task)
        self.db.commit()
        self.db.refresh(workspace)
        self._merge_dependency_branches(task, workspace)
        return workspace

    def _dependency_branches(self, task: Task) -> list[str]:
        dependencies = (
            self.db.query(TaskDependency)
            .filter(TaskDependency.task_id == task.id)
            .order_by(TaskDependency.depends_on_task_id.asc())
            .all()
        )
        branches: list[str] = []
        for dependency in dependencies:
            parent = self.db.get(Task, dependency.depends_on_task_id)
            if parent is None or parent.status != TaskStatus.COMPLETED.value:
                raise WorkspaceDependencyMergeError(
                    f"Dependency {dependency.depends_on_task_id} is not complete"
                )
            if not parent.workspace_id:
                raise WorkspaceDependencyMergeError(f"Dependency {parent.id} has no task workspace")
            parent_workspace = self.db.get(Workspace, parent.workspace_id)
            if parent_workspace is None:
                raise WorkspaceDependencyMergeError(
                    f"Dependency {parent.id} workspace record is missing"
                )
            branches.append(parent_workspace.branch_name)
        return branches

    def _merge_dependency_branches(self, task: Task, workspace: Workspace) -> None:
        branches = self._dependency_branches(task)
        path = Path(workspace.worktree_path)
        for branch in branches:
            ancestor = subprocess.run(
                ["git", "merge-base", "--is-ancestor", branch, "HEAD"],
                cwd=path,
                check=False,
                capture_output=True,
                text=True,
            )
            if ancestor.returncode == 0:
                continue
            try:
                self._git(path, "merge", "--no-edit", "--no-ff", branch)
            except subprocess.CalledProcessError as exc:
                subprocess.run(
                    ["git", "merge", "--abort"],
                    cwd=path,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                workspace.status = "dependency_conflict"
                self.db.add(workspace)
                self.db.commit()
                raise WorkspaceDependencyMergeError(
                    f"Could not merge dependency branch {branch} into task {task.id}"
                ) from exc

    def inspect_changes(self, workspace: Workspace) -> dict[str, object]:
        path = Path(workspace.worktree_path)
        if not path.is_dir():
            return {"modified": False, "files": [], "status": "missing"}
        status = self._git(path, "status", "--porcelain")
        files = [line[3:] for line in status.splitlines() if len(line) >= 3]
        return {"modified": bool(files), "files": files, "status": status}

    def preserve_failed_changes(self, workspace: Workspace) -> dict[str, object]:
        state = self.inspect_changes(workspace)
        if state["modified"]:
            path = Path(workspace.worktree_path)
            self._git(path, "add", "-A")
            self._git(
                path,
                "commit",
                "-m",
                f"AgentOS checkpoint for task {workspace.task_id}",
            )
            state["checkpointed"] = True
        else:
            state["checkpointed"] = False
        workspace.status = "preserved" if state["modified"] else workspace.status
        self.db.add(workspace)
        self.db.commit()
        return state

    def checkpoint_successful_changes(self, workspace: Workspace) -> dict[str, object]:
        state = self.inspect_changes(workspace)
        if state["modified"]:
            path = Path(workspace.worktree_path)
            self._git(path, "add", "-A")
            self._git(
                path,
                "commit",
                "-m",
                f"AgentOS completed task {workspace.task_id}",
            )
            state["commit"] = self._git(path, "rev-parse", "HEAD")
        workspace.status = "completed"
        self.db.add(workspace)
        self.db.commit()
        return state

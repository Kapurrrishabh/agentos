"""Git integration manager extending WorkspaceService with inspection and gated merges."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models import (
    IntegrationProposal,
    Project,
    Task,
    TaskDependency,
    Workspace,
)
from app.services.workspace_service import WorkspaceService

DEFAULT_PROTECTED_BRANCHES = frozenset({"main", "master"})


class GitIntegrationError(RuntimeError):
    """Base error for Git integration operations."""


class GitBaselineError(GitIntegrationError):
    """Raised when the repository lacks a valid commit history or base reference."""


class MainBranchProtectionError(PermissionError):
    """Raised when an operation attempts to modify a protected branch without explicit approval."""


def compute_diff_hash(diff_text: str) -> str:
    return hashlib.sha256(diff_text.encode("utf-8")).hexdigest()


def _run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )


class GitIntegrationManager:
    def __init__(self, db: Session, workspace_service: WorkspaceService | None = None) -> None:
        self.db = db
        self.workspace_service = workspace_service or WorkspaceService(db)

    def is_protected_branch(self, project: Project, branch_name: str) -> bool:
        normalized = branch_name.removeprefix("refs/heads/")
        protected = set(DEFAULT_PROTECTED_BRANCHES)
        if project.default_branch:
            protected.add(project.default_branch.removeprefix("refs/heads/"))
        return normalized in protected

    def verify_repository_and_baseline(
        self, project: Project, base_ref: str | None = None
    ) -> dict[str, str]:
        """Verify repository exists, has commit history, and resolves the requested base ref."""
        repo = Path(project.root_path).resolve()
        if not (repo / ".git").exists():
            raise GitBaselineError(f"Project root is not a Git repository: {repo}")

        head_check = _run_git(repo, "rev-parse", "--verify", "HEAD", check=False)
        if head_check.returncode != 0:
            raise GitBaselineError(
                f"Repository at {repo} has no commit history; establish a Git baseline first."
            )

        candidate_ref = base_ref or project.default_branch or ""
        if candidate_ref:
            ref_check = _run_git(
                repo, "rev-parse", "--verify", f"{candidate_ref}^{{commit}}", check=False
            )
            if ref_check.returncode == 0:
                return {
                    "repository": str(repo),
                    "base_ref": candidate_ref,
                    "base_commit": ref_check.stdout.strip(),
                }
            if base_ref is not None:
                raise GitBaselineError(
                    f"Specified base reference '{base_ref}' does not resolve to a commit in {repo}"
                )

        # Fallback: verify current HEAD rather than blindly assuming `main` exists
        current_branch = _run_git(repo, "branch", "--show-current", check=False).stdout.strip()
        head_commit = head_check.stdout.strip()
        return {
            "repository": str(repo),
            "base_ref": current_branch or "HEAD",
            "base_commit": head_commit,
        }

    def resolve_branch_commit(self, repo: Path, ref: str) -> str | None:
        result = _run_git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}", check=False)
        if result.returncode != 0:
            return None
        return result.stdout.strip()

    def inspect_worktree_status(self, workspace: Workspace) -> dict[str, object]:
        path = Path(workspace.worktree_path)
        if not path.is_dir():
            return {
                "exists": False,
                "branch": workspace.branch_name,
                "head_commit": None,
                "staged": [],
                "unstaged": [],
                "untracked": [],
                "conflicted": [],
                "clean": True,
            }

        branch = _run_git(path, "branch", "--show-current", check=False).stdout.strip()
        head_commit = self.resolve_branch_commit(path, "HEAD")
        porcelain = _run_git(path, "status", "--porcelain=v1", check=False).stdout

        staged: list[str] = []
        unstaged: list[str] = []
        untracked: list[str] = []
        conflicted: list[str] = []

        ignored_untracked_prefixes = (
            "__pycache__/",
            ".pytest_cache/",
            ".ruff_cache/",
            ".mypy_cache/",
        )
        for line in porcelain.splitlines():
            if len(line) < 4:
                continue
            x, y = line[0], line[1]
            entry = line[3:]
            if " -> " in entry:
                entry = entry.split(" -> ", 1)[1]
            if x == "?" and y == "?":
                if entry.startswith(ignored_untracked_prefixes) or entry.endswith(".pyc"):
                    continue
                untracked.append(entry)
            elif "U" in (x, y) or (x == "A" and y == "A") or (x == "D" and y == "D"):
                conflicted.append(entry)
            else:
                if x != " ":
                    staged.append(entry)
                if y != " ":
                    unstaged.append(entry)

        clean = not (staged or unstaged or untracked or conflicted)
        return {
            "exists": True,
            "branch": branch or workspace.branch_name,
            "head_commit": head_commit,
            "staged": sorted(set(staged)),
            "unstaged": sorted(set(unstaged)),
            "untracked": sorted(set(untracked)),
            "conflicted": sorted(set(conflicted)),
            "clean": clean,
        }

    def inspect_branch(
        self,
        project: Project,
        task: Task,
        workspace: Workspace,
        *,
        base_commit: str | None = None,
        target_branch: str | None = None,
    ) -> dict[str, object]:
        """Inspect task branch commits, worktree state, changed files, and unified diff."""
        baseline = self.verify_repository_and_baseline(project, base_ref=target_branch)
        repo = Path(baseline["repository"])
        effective_target = target_branch or baseline["base_ref"]

        head_commit = self.resolve_branch_commit(repo, workspace.branch_name)
        if head_commit is None:
            path = Path(workspace.worktree_path)
            if path.is_dir():
                head_commit = self.resolve_branch_commit(path, "HEAD")
        if head_commit is None:
            raise GitBaselineError(
                f"Task branch '{workspace.branch_name}' does not exist in {repo}"
            )

        recorded_base = (workspace.file_ownership_json or {}).get("base_commit")
        effective_base = base_commit
        if effective_base is None and isinstance(recorded_base, str) and recorded_base:
            if self.resolve_branch_commit(repo, recorded_base):
                effective_base = recorded_base
        if effective_base is None:
            merge_base = _run_git(
                repo, "merge-base", baseline["base_commit"], head_commit, check=False
            )
            effective_base = (
                merge_base.stdout.strip() if merge_base.returncode == 0 else baseline["base_commit"]
            )

        diff_files_proc = _run_git(
            repo, "diff", "--name-only", f"{effective_base}..{head_commit}", check=False
        )
        committed_files = [
            line.strip() for line in diff_files_proc.stdout.splitlines() if line.strip()
        ]
        diff_proc = _run_git(repo, "diff", f"{effective_base}..{head_commit}", check=False)
        diff_text = diff_proc.stdout

        worktree_status = self.inspect_worktree_status(workspace)
        dirty_files = (
            list(worktree_status["staged"])  # type: ignore[arg-type]
            + list(worktree_status["unstaged"])  # type: ignore[arg-type]
            + list(worktree_status["untracked"])  # type: ignore[arg-type]
        )
        changed_files = sorted(set(committed_files + dirty_files))

        # Include uncommitted worktree diff if present so diff_hash reflects all work
        if not worktree_status["clean"] and Path(workspace.worktree_path).is_dir():
            wt_diff = _run_git(Path(workspace.worktree_path), "diff", "HEAD", check=False).stdout
            if wt_diff:
                diff_text = (diff_text + "\n" + wt_diff).strip() + "\n"

        # Find parent dependency task ids
        deps = (
            self.db.query(TaskDependency)
            .filter(TaskDependency.task_id == task.id)
            .order_by(TaskDependency.depends_on_task_id.asc())
            .all()
        )
        parent_task_id = task.parent_task_id or (deps[0].depends_on_task_id if deps else None)

        return {
            "project_id": project.id,
            "task_id": task.id,
            "parent_task_id": parent_task_id,
            "dependency_task_ids": [d.depends_on_task_id for d in deps],
            "workspace_id": workspace.id,
            "source_branch": workspace.branch_name,
            "target_branch": effective_target,
            "base_commit": effective_base,
            "head_commit": head_commit,
            "changed_files": changed_files,
            "committed_files": sorted(set(committed_files)),
            "worktree_status": worktree_status,
            "diff_text": diff_text,
            "diff_hash": compute_diff_hash(diff_text),
        }

    def validate_dependency_branches(self, project: Project, task: Task) -> dict[str, object]:
        repo = Path(project.root_path).resolve()
        deps = (
            self.db.query(TaskDependency)
            .filter(TaskDependency.task_id == task.id)
            .order_by(TaskDependency.depends_on_task_id.asc())
            .all()
        )
        task_ws = self.db.get(Workspace, task.workspace_id) if task.workspace_id else None
        results: list[dict[str, object]] = []
        valid = True

        for dep in deps:
            parent = self.db.get(Task, dep.depends_on_task_id)
            parent_ws = (
                self.db.get(Workspace, parent.workspace_id)
                if parent and parent.workspace_id
                else None
            )
            if parent is None or parent_ws is None:
                valid = False
                results.append(
                    {
                        "dependency_task_id": dep.depends_on_task_id,
                        "branch": None,
                        "exists": False,
                        "is_ancestor": False,
                    }
                )
                continue
            exists = self.resolve_branch_commit(repo, parent_ws.branch_name) is not None
            is_ancestor = False
            if exists and task_ws is not None:
                check = _run_git(
                    repo,
                    "merge-base",
                    "--is-ancestor",
                    parent_ws.branch_name,
                    task_ws.branch_name,
                    check=False,
                )
                is_ancestor = check.returncode == 0
            if not exists or (task_ws is not None and not is_ancestor):
                valid = False
            results.append(
                {
                    "dependency_task_id": dep.depends_on_task_id,
                    "branch": parent_ws.branch_name,
                    "exists": exists,
                    "is_ancestor": is_ancestor,
                }
            )
        return {"valid": valid, "dependencies": results}

    def detect_overlapping_changes(
        self,
        project: Project,
        workspace: Workspace,
        changed_files: list[str],
    ) -> list[dict[str, object]]:
        """Detect files modified in this workspace that are also changed in sibling workspaces."""
        if not changed_files:
            return []
        target_set = set(changed_files)
        siblings = (
            self.db.query(Workspace)
            .filter(
                Workspace.project_id == project.id,
                Workspace.id != workspace.id,
                Workspace.status.in_(("active", "completed", "preserved")),
            )
            .all()
        )
        overlaps: list[dict[str, object]] = []
        repo = Path(project.root_path).resolve()
        for sibling in siblings:
            sibling_files = set()
            base = (sibling.file_ownership_json or {}).get("base_commit")
            if (
                isinstance(base, str)
                and self.resolve_branch_commit(repo, base)
                and self.resolve_branch_commit(repo, sibling.branch_name)
            ):
                proc = _run_git(
                    repo, "diff", "--name-only", f"{base}..{sibling.branch_name}", check=False
                )
                sibling_files.update(
                    line.strip() for line in proc.stdout.splitlines() if line.strip()
                )
            if isinstance((sibling.file_ownership_json or {}).get("files"), list):
                sibling_files.update(str(f) for f in sibling.file_ownership_json["files"])
            shared = sorted(target_set & sibling_files)
            if shared:
                overlaps.append(
                    {
                        "workspace_id": sibling.id,
                        "task_id": sibling.task_id,
                        "branch": sibling.branch_name,
                        "files": shared,
                    }
                )
        return overlaps

    def detect_merge_conflicts(
        self,
        project: Project,
        source_branch: str,
        target_branch: str,
    ) -> dict[str, object]:
        """Non-destructively detect merge conflicts between source_branch and target_branch."""
        repo = Path(project.root_path).resolve()
        if self.resolve_branch_commit(repo, source_branch) is None:
            raise GitBaselineError(f"Source branch not found: {source_branch}")
        if self.resolve_branch_commit(repo, target_branch) is None:
            raise GitBaselineError(f"Target branch not found: {target_branch}")

        # Modern Git (2.38+): `git merge-tree --write-tree target source` is purely in-object-db
        modern = _run_git(
            repo, "merge-tree", "--write-tree", target_branch, source_branch, check=False
        )
        if modern.returncode == 0:
            return {
                "has_conflicts": False,
                "conflicting_files": [],
                "output": modern.stdout.strip(),
            }
        if "unknown option" not in modern.stderr.lower() and "usage:" not in modern.stderr.lower():
            conflicts = [
                line.split("\t", 1)[1].strip()
                if "\t" in line
                else line.replace("CONFLICT", "").strip()
                for line in modern.stdout.splitlines()
                if "CONFLICT" in line or "\t" in line
            ]
            # Extract clean file paths from CONFLICT lines when possible
            clean_files: list[str] = []
            for line in modern.stdout.splitlines():
                if line.startswith("CONFLICT"):
                    marker = " in "
                    if marker in line:
                        clean_files.append(line.split(marker, 1)[1].strip())
                    else:
                        clean_files.append(line.strip())
            return {
                "has_conflicts": True,
                "conflicting_files": sorted(set(clean_files or conflicts)),
                "output": modern.stdout.strip(),
            }

        # Fallback for older Git using 3-argument merge-tree
        base = _run_git(repo, "merge-base", target_branch, source_branch, check=False)
        if base.returncode != 0:
            return {
                "has_conflicts": True,
                "conflicting_files": [],
                "output": "No common merge base",
            }
        legacy = _run_git(
            repo, "merge-tree", base.stdout.strip(), target_branch, source_branch, check=False
        )
        has_conflicts = "<<<<<<<" in legacy.stdout
        return {
            "has_conflicts": has_conflicts,
            "conflicting_files": [],
            "output": legacy.stdout[:4096],
        }

    def apply_merge(
        self,
        project: Project,
        proposal: IntegrationProposal,
        *,
        allow_protected_target: bool = False,
    ) -> dict[str, object]:
        """Execute an explicitly approved merge into target_branch. Never pushes remotely."""
        if self.is_protected_branch(project, proposal.target_branch) and not allow_protected_target:
            raise MainBranchProtectionError(
                f"Target branch '{proposal.target_branch}' is protected; "
                "explicit approval flag required."
            )
        repo = Path(project.root_path).resolve()
        current_branch = _run_git(repo, "branch", "--show-current", check=False).stdout.strip()
        if current_branch != proposal.target_branch:
            raise GitIntegrationError(
                f"Repository is currently on '{current_branch or 'detached HEAD'}', "
                f"not target branch '{proposal.target_branch}'. "
                "Switch branches explicitly before applying merge."
            )

        status = _run_git(repo, "status", "--porcelain", check=False).stdout.strip()
        if status:
            raise GitIntegrationError(
                "Target repository has uncommitted changes; "
                "refusing to merge onto dirty working tree."
            )

        merge_proc = _run_git(
            repo,
            "merge",
            "--no-ff",
            "--no-edit",
            "-m",
            f"AgentOS integrate proposal {proposal.id[:8]} "
            f"({proposal.source_branch} -> {proposal.target_branch})",
            proposal.source_branch,
            check=False,
        )
        if merge_proc.returncode != 0:
            _run_git(repo, "merge", "--abort", check=False)
            detail = (merge_proc.stderr or merge_proc.stdout).strip()
            raise GitIntegrationError(f"Merge failed and was aborted cleanly: {detail}")

        merge_commit = _run_git(repo, "rev-parse", "HEAD").stdout.strip()
        return {"merge_commit": merge_commit, "output": merge_proc.stdout.strip()}

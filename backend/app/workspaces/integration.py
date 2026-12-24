"""Git integration manager extending WorkspaceService with inspection and gated merges."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models import (
    IntegrationProposal,
    Project,
    Task,
    TaskDependency,
    Workspace,
)
from app.security.git import changed_paths, diff_bytes, run_git, run_git_bytes, status_entries
from app.services.workspace_service import WorkspaceService

DEFAULT_PROTECTED_BRANCHES = frozenset({"main", "master"})


class GitIntegrationError(RuntimeError):
    """Base error for Git integration operations."""


class GitBaselineError(GitIntegrationError):
    """Raised when the repository lacks a valid commit history or base reference."""


class MainBranchProtectionError(PermissionError):
    """Raised when an operation attempts to modify a protected branch without explicit approval."""


def compute_diff_hash(diff: str | bytes) -> str:
    """Hash the exact bytes, so that files in any encoding can be reviewed and approved."""
    raw = diff if isinstance(diff, bytes) else diff.encode("utf-8", errors="surrogateescape")
    return hashlib.sha256(raw).hexdigest()


def _run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return run_git(cwd, *args, check=check)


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

        staged: list[str] = []
        unstaged: list[str] = []
        untracked: list[str] = []
        conflicted: list[str] = []
        for code, entry in status_entries(path):
            x, y = code[0], code[1]
            if code == "??":
                untracked.append(entry)
            elif "U" in code or code in {"AA", "DD"}:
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

        # Compare with what a merge would really change. A base recorded earlier may already
        # contain commits that nobody has reviewed.
        effective_base = base_commit
        if effective_base is None:
            merge_base = _run_git(
                repo, "merge-base", baseline["base_commit"], head_commit, check=False
            )
            effective_base = (
                merge_base.stdout.strip() if merge_base.returncode == 0 else baseline["base_commit"]
            )

        committed_files = changed_paths(repo, effective_base, head_commit)
        diff = diff_bytes(repo, f"{effective_base}..{head_commit}")

        worktree_status = self.inspect_worktree_status(workspace)
        dirty_files = (
            list(worktree_status["staged"])  # type: ignore[arg-type]
            + list(worktree_status["unstaged"])  # type: ignore[arg-type]
            + list(worktree_status["untracked"])  # type: ignore[arg-type]
        )
        changed_files = sorted(set(committed_files + dirty_files))

        # Include uncommitted worktree diff if present so diff_hash reflects all work
        if not worktree_status["clean"] and Path(workspace.worktree_path).is_dir():
            uncommitted = diff_bytes(workspace.worktree_path, "HEAD")
            if uncommitted:
                diff = (diff + b"\n" + uncommitted).strip() + b"\n"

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
            "diff_text": diff.decode("utf-8", errors="replace"),
            "diff_hash": compute_diff_hash(diff),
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
            if parent is not None and not parent.workspace_id:
                continue  # Its result was text, so there is no branch that could be missing.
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
                sibling_files.update(changed_paths(repo, base, sibling.branch_name))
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
            named = _run_git(
                repo,
                "merge-tree",
                "--write-tree",
                "--name-only",
                "--no-messages",
                "-z",
                target_branch,
                source_branch,
                check=False,
            ).stdout.split("\0")
            return {
                "has_conflicts": True,
                "conflicting_files": sorted({name for name in named[1:] if name}),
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

    def preflight_problem(self, project: Project, target_branch: str) -> str | None:
        """Return why a merge cannot start now, or ``None``. All of these are fixable."""
        repo = Path(project.root_path).resolve()
        current_branch = _run_git(repo, "branch", "--show-current", check=False).stdout.strip()
        if current_branch != target_branch:
            return (
                f"The repository is on '{current_branch or 'detached HEAD'}', not "
                f"'{target_branch}'. Run `git switch {target_branch}` and apply again."
            )
        if self.open_merge(project) is not None:
            return (
                "A merge is already open in this project. Finish it with `git commit` or drop it "
                "with `git merge --abort`, then apply again."
            )
        # A file that Git does not know, such as a clip or a table, takes no part in a merge.
        # If the change adds one of the same name, ``files_in_the_way`` says so.
        dirty = [path for code, path in status_entries(repo) if code.strip() != "??"]
        if dirty:
            shown = ", ".join(dirty[:3]) + (" ..." if len(dirty) > 3 else "")
            return (
                f"The target repository has uncommitted changes ({shown}). "
                "Commit or stash them and apply again."
            )
        return None

    def finish_interrupted_merge(
        self, project: Project, proposal: IntegrationProposal
    ) -> str | None:
        """Return the merge commit if Git had made it; else clear up and return ``None``."""
        repo = Path(project.root_path).resolve()
        target = f"refs/heads/{proposal.target_branch}"
        merges = _run_git(
            repo, "log", "--merges", "--format=%H %P", "-n", "200", target, check=False
        ).stdout.splitlines()
        for line in merges:
            commit, *parents = line.split()
            if proposal.head_commit in parents[1:]:
                return commit
        if self.open_merge(project) == proposal.head_commit and self._untouched_own_merge(
            repo, proposal
        ):
            _run_git(repo, "merge", "--abort", check=False)
        return None

    def open_merge(self, project: Project) -> str | None:
        """The commit that is being merged in the project right now, by anyone."""
        repo = Path(project.root_path).resolve()
        pending = _run_git(repo, "rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False)
        return pending.stdout.strip() or None

    def _untouched_own_merge(self, repo: Path, proposal: IntegrationProposal) -> bool:
        """Whether the open merge is ours and holds nothing that a person added since.

        A person may merge the same commit, resolve conflicts, or have staged other work. Then
        aborting would lose it, so the merge is left for them to finish.
        """
        place = _run_git(repo, "rev-parse", "--git-path", "MERGE_MSG", check=False).stdout.strip()
        try:
            message = (repo / place).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if not message.startswith(f"AgentOS integrate proposal {proposal.id[:8]} "):
            return False
        made = _run_git(
            repo, "merge-tree", "--write-tree", "HEAD", proposal.head_commit, check=False
        )
        staged = _run_git(repo, "write-tree", check=False)
        edited = _run_git(repo, "diff", "--quiet", check=False)
        return (
            made.returncode == staged.returncode == edited.returncode == 0
            and made.stdout.strip() == staged.stdout.strip()
        )

    def undone_by(self, project: Project, target: str, merge_commits: list[str]) -> dict[str, str]:
        """Find merges that a later ``git revert`` took back, with the commit that did it."""
        repo = Path(project.root_path).resolve()
        log = _run_git(
            repo,
            "log",
            "-n",
            "1000",
            "--grep=This reverts commit",
            "--format=%H %b%x00",
            f"refs/heads/{target}",
            check=False,
        ).stdout.split("\0")
        undoing: dict[str, str] = {}
        for entry in reversed(log):  # Oldest first, because a revert can be reverted too.
            commit, _, body = entry.strip().partition(" ")
            for undone in re.findall(r"This reverts commit ([0-9a-f]{40})", body):
                first = next((key for key, by in undoing.items() if by == undone), None)
                if first is not None:
                    del undoing[first]
                else:
                    undoing[undone] = commit
        return {commit: undoing[commit] for commit in merge_commits if commit in undoing}

    def brings_nothing_new(self, project: Project, head_commit: str, target: str) -> bool:
        """Whether merging would leave ``target`` as it is, such as after a cherry-pick."""
        repo = Path(project.root_path).resolve()
        merged = _run_git(repo, "merge-tree", "--write-tree", target, head_commit, check=False)
        now = _run_git(repo, "rev-parse", f"{target}^{{tree}}", check=False).stdout.strip()
        return merged.returncode == 0 and bool(now) and merged.stdout.strip() == now

    def contains_change(self, project: Project, base: str, head: str, target: str) -> bool:
        """Whether every edit between ``base`` and ``head`` is really in the files of ``target``.

        History alone does not tell: a merge may have been undone since. The edits are there if
        they could be taken out again.
        """
        repo = Path(project.root_path).resolve()
        change = run_git_bytes(
            repo, "diff", "--binary", "--full-index", "--no-renames", f"{base}..{head}", check=False
        )
        if change.returncode != 0 or not change.stdout:
            return False
        # A file that is as it was before the change cannot contain it.
        before, now = (
            set(run_git(repo, "ls-tree", "-r", "-z", "--full-tree", tree).stdout.split("\0"))
            for tree in (base, target)
        )
        after = set(run_git(repo, "ls-tree", "-r", "-z", "--full-tree", head).stdout.split("\0"))
        if (before - after) & now:
            return False
        with tempfile.TemporaryDirectory(prefix="agentos-index-") as folder:
            index = Path(folder) / "index"
            loaded = run_git_bytes(repo, "read-tree", target, check=False, index=index)
            removable = run_git_bytes(
                repo,
                "apply",
                "--cached",
                "--check",
                "--reverse",
                "--whitespace=nowarn",
                "-C1",  # Lines right next to the change may have been edited since.
                "-",
                check=False,
                stdin=change.stdout,
                index=index,
            )
        return loaded.returncode == 0 and removable.returncode == 0

    @staticmethod
    def _same_content(repo: Path, path: Path, commit: str, name: str) -> bool:
        if path.is_symlink() or not path.is_file():
            return False
        mine = _run_git(repo, "hash-object", "--", str(path), check=False).stdout.strip()
        theirs = _run_git(repo, "rev-parse", f"{commit}:{name}", check=False).stdout.strip()
        return bool(mine) and mine == theirs

    def files_in_the_way(self, project: Project, head_commit: str) -> str | None:
        """Name files that Git does not know and that a merge would silently replace.

        Git protects untracked files, but not ignored ones, such as a private settings file that
        the change now adds under the same name.
        """
        repo = Path(project.root_path).resolve()
        added = _run_git(
            repo,
            "diff",
            "--name-only",
            "--no-renames",
            "--diff-filter=A",
            "-z",
            f"HEAD...{head_commit}",
        ).stdout.split("\0")
        tracked = set(_run_git(repo, "ls-files", "-z").stdout.split("\0"))
        found: list[str] = []
        for name in filter(None, added):
            if name in tracked:
                continue
            path = repo / name
            blocking = [
                parent
                for parent in path.parents
                if parent.is_relative_to(repo)
                and os.path.lexists(parent)
                and (parent.is_symlink() or not parent.is_dir())
                and parent != repo
            ]
            if path.is_dir() and not path.is_symlink():
                # A folder makes room for a file. Only what Git does not know in it is at risk.
                inside = _run_git(repo, "ls-files", "--others", "-z", "--", name).stdout
                found.extend(item for item in inside.split("\0") if item and item not in found)
                continue
            if os.path.lexists(path) and not self._same_content(repo, path, head_commit, name):
                blocking.append(path)
            for place in blocking:
                relative = place.relative_to(repo).as_posix()
                if relative not in tracked and relative not in found:
                    found.append(relative)
        if not found:
            return None
        shown = ", ".join(found[:5]) + (" ..." if len(found) > 5 else "")
        return (
            f"These are in your folder but not in Git, and the merge would replace them: {shown}. "
            "Move or rename them, then apply again."
        )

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
        problem = self.preflight_problem(
            project, proposal.target_branch
        ) or self.files_in_the_way(project, proposal.head_commit)
        if problem is not None:
            raise GitIntegrationError(problem)
        nothing_new = _run_git(
            repo, "merge-base", "--is-ancestor", proposal.head_commit, "HEAD", check=False
        )
        if nothing_new.returncode == 0:
            raise GitIntegrationError("There is nothing to merge: the branch already has this.")

        merge_proc = _run_git(
            repo,
            "merge",
            "--no-ff",
            "--no-edit",
            "-m",
            f"AgentOS integrate proposal {proposal.id[:8]} "
            f"({proposal.source_branch} -> {proposal.target_branch})",
            # The reviewed commit, not the branch: a branch can move after approval.
            proposal.head_commit,
            check=False,
        )
        if merge_proc.returncode != 0:
            detail = (merge_proc.stderr or merge_proc.stdout).strip()
            if self.open_merge(project) != proposal.head_commit:
                raise GitIntegrationError(f"Git did not start the merge: {detail}")
            _run_git(repo, "merge", "--abort", check=False)
            raise GitIntegrationError(f"Merge failed and was aborted cleanly: {detail}")

        merge_commit = _run_git(repo, "rev-parse", "HEAD").stdout.strip()
        return {"merge_commit": merge_commit, "output": merge_proc.stdout.strip()}

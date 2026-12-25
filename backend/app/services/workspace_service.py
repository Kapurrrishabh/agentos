import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.alone import one_at_a_time
from app.core.roles import READ_ONLY_ROLES, REVIEWER_ROLES
from app.database.models import (
    Project,
    Task,
    TaskDependency,
    TaskStatus,
    Workspace,
)
from app.paths import resolve_project_state_dir
from app.security.file_policy import FileOperation, FilePolicyConfig, SafeFilePolicy
from app.security.git import run_git, run_git_bytes, status_entries
from app.security.redaction import SecretRedactor
from app.services.project_service import repository_problem

_CHECKPOINT_POLICY = FilePolicyConfig(
    allowed_write_patterns=("**",),
    extra_sensitive_patterns=(
        "*.lbdb",
        "*.lbdb/**",
        "*.db-journal",
        "*.sqlite-wal",
        "*.sqlite-shm",
        "*.sqlite-journal",
        "*.sqlite3-wal",
        "*.sqlite3-shm",
        "*.sqlite3-journal",
    ),
    extra_artifact_patterns=(".DS_Store",),
)


def _resolve(base: Path, pointer: Path) -> str:
    """Follow one of Git's one-line files, which may hold a path relative to ``base``."""
    text = pointer.read_text(encoding="utf-8", errors="surrogateescape").strip()
    return os.path.realpath(base / text.removeprefix("gitdir: "))


class WorkspaceDependencyMergeError(RuntimeError):
    pass


class WorkspaceService:
    def __init__(
        self,
        db: Session,
        *,
        redactor: SecretRedactor | None = None,
        file_policy: SafeFilePolicy | None = None,
    ) -> None:
        self.db = db
        self.redactor = redactor or SecretRedactor()
        self.file_policy = file_policy or SafeFilePolicy()

    def _git(self, cwd: Path, *args: str) -> str:
        return run_git(cwd, *args).stdout.strip()

    def _git_bytes(self, cwd: Path, *args: str) -> bytes:
        return run_git_bytes(cwd, *args).stdout

    def _parse_porcelain_z(self, raw: bytes) -> list[tuple[str, str, str | None]]:
        """Parse ``git status --porcelain=v1 -z -uall`` into ``(xy, path, orig_path)`` entries."""
        entries: list[tuple[str, str, str | None]] = []
        tokens = raw.split(b"\x00")
        idx = 0
        while idx < len(tokens):
            token = tokens[idx]
            idx += 1
            if not token:
                continue
            text = token.decode("utf-8", errors="surrogateescape")
            if len(text) < 4:
                continue
            xy = text[:2]
            rel_path = text[3:]
            orig_path: str | None = None
            if ("R" in xy or "C" in xy) and idx < len(tokens):
                orig_path = tokens[idx].decode("utf-8", errors="surrogateescape")
                idx += 1
            entries.append((xy, rel_path, orig_path))
        return entries

    def _is_tracked_in_head(self, worktree_root: Path, rel_path: str) -> bool:
        proc = run_git(worktree_root, "cat-file", "-e", f"HEAD:{rel_path}", check=False)
        return proc.returncode == 0

    def _snapshot_index(self, worktree_root: Path) -> tuple[list[str], bytes]:
        """Snapshot exact staged path list and full Git index entries."""
        raw_names = self._git_bytes(worktree_root, "diff", "--cached", "--name-only", "-z")
        names = [
            tok.decode("utf-8", errors="surrogateescape")
            for tok in raw_names.split(b"\x00")
            if tok
        ]
        raw_stage = self._git_bytes(worktree_root, "ls-files", "--stage", "-z")
        return names, raw_stage

    def _has_head(self, worktree_root: Path) -> bool:
        proc = run_git(worktree_root, "rev-parse", "--verify", "HEAD", check=False)
        return proc.returncode == 0

    def _rollback_staged_paths(
        self,
        worktree_root: Path,
        tx_paths: list[str],
        pre_index_stage: bytes,
    ) -> tuple[bool, str | None]:
        """Rollback ONLY transaction-owned paths; never run unqualified ``git reset --``."""
        try:
            if tx_paths:
                unique_tx = list(dict.fromkeys(tx_paths))
                if self._has_head(worktree_root):
                    undo = ("reset", "-q", "HEAD", "--")
                else:
                    undo = ("rm", "--cached", "-f", "--ignore-unmatch", "--")
                proc = run_git(worktree_root, *undo, *unique_tx, check=False)
                if proc.returncode != 0:
                    return False, "INDEX_ROLLBACK_FAILED"
            _names, post_stage = self._snapshot_index(worktree_root)
            if post_stage != pre_index_stage:
                return False, "INDEX_ROLLBACK_FAILED"
            return True, None
        except (OSError, subprocess.CalledProcessError):
            return False, "INDEX_ROLLBACK_FAILED"

    def _stage_safe_changes(
        self,
        worktree_root: Path,
        *,
        workspace: Workspace | None = None,
    ) -> dict[str, object]:
        """Transactional selective staging preserving pre-existing index and ownership scope."""
        pre_staged, pre_index_stage = self._snapshot_index(worktree_root)
        if pre_staged:
            return {
                "staged": [],
                "deleted": [],
                "excluded": [
                    {"path": p, "reason_code": "PREEXISTING_INDEX_NOT_EMPTY"}
                    for p in pre_staged
                ],
                "blocked_secrets": [],
                "blocked_reason": "PREEXISTING_INDEX_NOT_EMPTY",
                "index_restored": True,
            }

        raw_status = self._git_bytes(worktree_root, "status", "--porcelain=v1", "-z", "-uall")
        entries = self._parse_porcelain_z(raw_status)
        if not entries:
            return {
                "staged": [],
                "deleted": [],
                "excluded": [],
                "blocked_secrets": [],
                "blocked_reason": None,
                "index_restored": True,
            }

        approved_add: list[str] = []
        approved_delete: list[str] = []
        excluded: list[dict[str, str]] = []
        blocked_secrets: list[str] = []
        if workspace is not None:
            from app.workspaces.ownership import FileOwnershipManager

            ownership_mgr = FileOwnershipManager(self.db)
        else:
            ownership_mgr = None

        for xy, rel_path, orig_path in entries:
            if "\x00" in rel_path or ".." in Path(rel_path).parts:
                excluded.append({"path": rel_path, "reason_code": "PATH_TRAVERSAL_DENIED"})
                continue

            is_delete = xy[1] == "D" or (xy[0] == "D" and xy[1] == " ")
            place = worktree_root / rel_path
            if is_delete and (not place.exists() or place.is_dir()):  # Gone, or a folder now.
                if self._is_tracked_in_head(worktree_root, rel_path):
                    if ownership_mgr is not None and workspace is not None:
                        check = ownership_mgr.validate_changed_files(
                            workspace=workspace,
                            changed_files=[rel_path],
                            require_declared=True,
                        )
                        if not check["valid"]:
                            excluded.append(
                                {"path": rel_path, "reason_code": "OUTSIDE_OWNED_SCOPE"}
                            )
                            continue
                    approved_delete.append(rel_path)
                else:
                    excluded.append({"path": rel_path, "reason_code": "UNTRACKED_DELETION"})
                continue

            decision = self.file_policy.evaluate(
                worktree_root,
                rel_path,
                FileOperation.STAGE,
                _CHECKPOINT_POLICY,
            )
            if not decision.allowed or not decision.resolved_path:
                excluded.append({"path": rel_path, "reason_code": decision.reason_code})
                continue

            canonical_rel = decision.relative_path or rel_path
            if ownership_mgr is not None and workspace is not None:
                check = ownership_mgr.validate_changed_files(
                    workspace=workspace,
                    changed_files=[canonical_rel],
                    require_declared=True,
                )
                if not check["valid"]:
                    excluded.append(
                        {"path": canonical_rel, "reason_code": "OUTSIDE_OWNED_SCOPE"}
                    )
                    continue

            try:
                content = Path(decision.resolved_path).read_bytes()
            except OSError:
                blocked_secrets.append(canonical_rel)
                continue

            if self.redactor.contains_secret(
                content, source_code=True, file_name=str(canonical_rel)
            ):
                blocked_secrets.append(canonical_rel)
                continue

            approved_add.append(canonical_rel)
            if orig_path and orig_path != rel_path and self._is_tracked_in_head(
                worktree_root, orig_path
            ):
                if ownership_mgr is not None and workspace is not None:
                    orig_check = ownership_mgr.validate_changed_files(
                        workspace=workspace,
                        changed_files=[orig_path],
                        require_declared=True,
                    )
                    if not orig_check["valid"]:
                        excluded.append(
                            {"path": orig_path, "reason_code": "OUTSIDE_OWNED_SCOPE"}
                        )
                        approved_add.pop()
                        continue
                approved_delete.append(orig_path)

        if blocked_secrets:
            return {
                "staged": [],
                "deleted": [],
                "excluded": excluded,
                "blocked_secrets": blocked_secrets,
                "blocked_reason": "SECRET_DETECTED",
                "index_restored": True,
            }

        if not approved_add and not approved_delete:
            reason = (
                "OUTSIDE_OWNED_SCOPE"
                if any(e["reason_code"] == "OUTSIDE_OWNED_SCOPE" for e in excluded)
                else "NO_SAFE_FILES"
            )
            return {
                "staged": [],
                "deleted": [],
                "excluded": excluded,
                "blocked_secrets": [],
                "blocked_reason": reason,
                "index_restored": True,
            }

        # Deduplicate while preserving deterministic order.
        unique_add = list(dict.fromkeys(approved_add))
        unique_delete = [p for p in dict.fromkeys(approved_delete) if p not in unique_add]
        tx_paths = list(dict.fromkeys([*unique_add, *unique_delete]))

        if unique_delete:  # First: a file may have to make room for a folder of the same name.
            self._git(worktree_root, "rm", "--cached", "--ignore-unmatch", "--", *unique_delete)
        if unique_add:
            # Forced: each path has been checked, and a tracked file may lie in an ignored folder.
            self._git(worktree_root, "add", "--force", "--", *unique_add)

        # Revalidate the COMPLETE resulting staged path set before allowing commit.
        actual_staged, _post_stage = self._snapshot_index(worktree_root)
        allowed_tx_set = set(tx_paths)
        unexpected = [p for p in actual_staged if p not in allowed_tx_set]
        if unexpected:
            restored, rb_err = self._rollback_staged_paths(worktree_root, tx_paths, pre_index_stage)
            return {
                "staged": [],
                "deleted": [],
                "excluded": [
                    *excluded,
                    *[{"path": p, "reason_code": "UNEXPECTED_STAGED_PATH"} for p in unexpected],
                ],
                "blocked_secrets": [],
                "blocked_reason": rb_err or "UNEXPECTED_STAGED_PATH",
                "index_restored": restored,
            }

        if ownership_mgr is not None and workspace is not None and actual_staged:
            final_own = ownership_mgr.validate_changed_files(
                workspace=workspace,
                changed_files=actual_staged,
                require_declared=True,
            )
            if not final_own["valid"]:
                restored, rb_err = self._rollback_staged_paths(
                    worktree_root, tx_paths, pre_index_stage
                )
                return {
                    "staged": [],
                    "deleted": [],
                    "excluded": excluded,
                    "blocked_secrets": [],
                    "blocked_reason": rb_err or "OUTSIDE_OWNED_SCOPE",
                    "index_restored": restored,
                }

        # Final staged-content secret scan before allowing commit.
        try:
            staged_diff = self._git_bytes(worktree_root, "diff", "--cached", "--binary")
            has_secret = bool(
                staged_diff and self.redactor.contains_secret(staged_diff, source_code=True)
            )
        except (OSError, subprocess.CalledProcessError):
            has_secret = True

        if has_secret:
            restored, rb_err = self._rollback_staged_paths(worktree_root, tx_paths, pre_index_stage)
            return {
                "staged": [],
                "deleted": [],
                "excluded": excluded,
                "blocked_secrets": list(unique_add),
                "blocked_reason": rb_err or "SECRET_DETECTED_IN_STAGED_DIFF",
                "index_restored": restored,
            }

        return {
            "staged": unique_add,
            "deleted": unique_delete,
            "excluded": excluded,
            "blocked_secrets": [],
            "blocked_reason": None,
            "index_restored": True,
        }

    def create_or_resume(self, project: Project, task: Task) -> Workspace:
        """The separate copy of a step. Two windows that begin it together get the same one."""
        state = resolve_project_state_dir(project.id, create=True)
        with one_at_a_time(state / ".making-a-copy.lock"):
            self.db.commit()  # What the other window made in the meantime has to be seen.
            return self._create_or_resume(project, task)

    def _create_or_resume(self, project: Project, task: Task) -> Workspace:
        existing = self.db.query(Workspace).filter(Workspace.task_id == task.id).first()
        if existing is not None and Path(existing.worktree_path).is_dir():
            # A run that was cut off may have left the workspace pointing somewhere else.
            keep = resolve_project_state_dir(project.id, create=True) / "set-aside" / task.id
            self.repair_git_state(existing, self.git_dir(existing), keep)
            self._merge_dependency_branches(task, existing)
            existing.status = "active"
            self.db.add(existing)
            task.workspace_id = existing.id
            self.db.commit()
            self.db.refresh(existing)
            return existing

        repository = Path(project.root_path).resolve()
        problem = repository_problem(repository)
        if problem is not None:
            raise RuntimeError(problem)

        branch = existing.branch_name if existing else f"agentos/task-{task.id[:8]}"
        root = self.managed_worktree_root(project.id, create=True)
        path = root / task.id
        dependency_branches = self._dependency_branches(task)
        base_ref = dependency_branches[0] if dependency_branches else "HEAD"
        if path.exists():
            self.safe_rmtree_worktree(path, worktree_root=root)
        run_git(repository, "worktree", "prune", check=False)

        reused = self._branch_exists(repository, branch)
        if reused:
            # The task ran before and its worktree was removed; its commits are still here.
            self._git(repository, "worktree", "add", str(path), branch)
        else:
            self._git(repository, "worktree", "add", "-b", branch, str(path), base_ref)
        path.chmod(0o700)
        created = run_git(path, "rev-parse", "--absolute-git-dir").stdout.strip()
        ownership = {
            "git_dir": os.path.realpath(created),
            "target_branch": self._target_for(existing, repository),
            "task_id": task.id,
            "base_commit": self._git(path, "merge-base", "HEAD", base_ref),
            "base_ref": base_ref,
            "parent_task_id": task.parent_task_id,
        }
        workspace = existing or Workspace(
            project_id=project.id, task_id=task.id, branch_name=branch, file_ownership_json={}
        )
        if reused and (workspace.file_ownership_json or {}).get("base_commit"):
            del ownership["base_commit"]  # The work on this branch began where it was noted then.
        workspace.worktree_path = str(path)
        workspace.status = "active"
        workspace.cleaned_at = None
        workspace.file_ownership_json = {**(workspace.file_ownership_json or {}), **ownership}
        self.db.add(workspace)
        self.db.flush()
        task.workspace_id = workspace.id
        self.db.add(task)
        self.db.commit()
        self.db.refresh(workspace)
        self._merge_dependency_branches(task, workspace)
        return workspace

    def adopt_agent_commits(self, workspace: Workspace, start: str) -> bool:
        """Turn whatever the agent did with Git back into plain uncommitted changes.

        An agent may commit, switch branches or detach. Its files stay as they are, but the task
        branch goes back to ``start``, so scope, secret and sensitive-file checks see every
        change. The agent's own commits stay reachable under ``refs/agentos/kept``.
        """
        path = Path(workspace.worktree_path)
        head = run_git(path, "rev-parse", "HEAD", check=False).stdout.strip()
        on = run_git(path, "symbolic-ref", "--quiet", "HEAD", check=False).stdout.strip()
        branch = f"refs/heads/{workspace.branch_name}"
        tip = run_git(path, "rev-parse", "--verify", branch, check=False).stdout.strip()
        if (head, on, tip) == (start, branch, start):
            staged = run_git(path, "diff", "--cached", "--quiet", check=False).returncode != 0
            if staged:
                run_git(path, "reset", "--mixed", "--quiet", start)
            return False
        for commit in {head, tip} - {start, ""}:
            self._keep(path, workspace, commit)
        for unfinished in ("merge", "rebase", "cherry-pick", "revert"):
            run_git(path, unfinished, "--quit", check=False)
        run_git(path, "update-ref", branch, start)
        run_git(path, "symbolic-ref", "HEAD", branch)
        run_git(path, "reset", "--mixed", "--quiet", start)
        return True

    def _target_for(self, existing: Workspace | None, repository: Path) -> str:
        noted = (existing.file_ownership_json or {}).get("target_branch") if existing else None
        if isinstance(noted, str) and noted and self._branch_exists(repository, noted):
            return noted
        return run_git(repository, "branch", "--show-current", check=False).stdout.strip()

    def target_branch(self, workspace: Workspace, project: Project) -> str:
        """The branch a change goes back to: the one the person was on when the work started.

        The work starts from there, so another target would also receive the person's own commits
        that are only on that branch.
        """
        repository = Path(project.root_path)
        noted = (workspace.file_ownership_json or {}).get("target_branch")
        current = run_git(repository, "branch", "--show-current", check=False).stdout.strip()
        for name in (noted, current, project.default_branch):
            if isinstance(name, str) and name and self._branch_exists(repository, name):
                return name
        raise RuntimeError("Your project is on no branch. Switch to one: git switch <branch>")

    def git_dir(self, workspace: Workspace) -> Path:
        """This worktree's own Git folder, as noted when AgentOS created it.

        Never trust the worktree or Git's records for this: an agent can point either of them at
        the user's own checkout, and AgentOS would then switch branches there.
        """
        project = self.db.get(Project, workspace.project_id)
        if project is None:
            raise RuntimeError("The project of this workspace no longer exists.")
        shown = run_git(
            project.root_path, "rev-parse", "--path-format=absolute", "--git-common-dir"
        )
        shared = Path(os.path.realpath(shown.stdout.strip()))
        noted = (workspace.file_ownership_json or {}).get("git_dir")
        if isinstance(noted, str):
            candidates = [Path(noted)]
        else:
            # Created by an earlier version. Take Git's record, if it is a plain one.
            link = os.path.realpath(workspace.worktree_path) + "/.git"
            candidates = [
                record.parent
                for record in (shared / "worktrees").glob("*/gitdir")
                if not record.is_symlink() and _resolve(record.parent, record) == link
            ]
        for found in candidates:
            if self._is_own_git_dir(found, shared):
                return found
        raise RuntimeError(f"Git has no usable record of the worktree {workspace.worktree_path}")

    @staticmethod
    def _is_own_git_dir(path: Path, shared: Path) -> bool:
        """A real folder directly below ``worktrees`` that belongs to this repository."""
        parent, common = shared / "worktrees", path / "commondir"
        return (
            path.parent == parent
            and not parent.is_symlink()
            and not path.is_symlink()
            and path.is_dir()
            and common.is_file()
            and not common.is_symlink()
            and _resolve(path, common) == str(shared)
        )

    def repair_git_state(self, workspace: Workspace, git_dir: Path, set_aside: Path) -> None:
        """Undo damage that would mislead Git in a worktree whose agent has ended.

        ``git_dir`` is what ``git_dir()`` returned before the agent started.
        """
        path = Path(workspace.worktree_path)
        if not path.is_dir() or path.is_symlink():
            raise RuntimeError(f"The workspace folder {path} is gone.")
        if not git_dir.is_dir() or git_dir.is_symlink():
            raise RuntimeError(f"The Git data of the workspace is gone: {git_dir}")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        link = path / ".git"
        expected = f"gitdir: {git_dir}"
        if (
            link.is_symlink()
            or not link.is_file()
            or _resolve(path, link) != str(git_dir)
        ):
            if link.exists() or link.is_symlink():
                self._move_aside(link, set_aside / stamp / "git-data")
            link.write_text(f"{expected}\n", encoding="utf-8")
        (git_dir / "index.lock").unlink(missing_ok=True)
        for code, name in status_entries(path):
            nested = path / name / ".git"
            if code == "??" and name.endswith("/") and nested.exists():
                # A repository inside the repository could never be merged. Keep its files.
                self._move_aside(nested, set_aside / stamp / name / "git-data")

    def start_of_change(self, workspace: Workspace, project: Project) -> str | None:
        """The commit where the agent's work began. Everything after it is the agent's."""
        noted = (workspace.file_ownership_json or {}).get("base_commit")
        if not isinstance(noted, str) or not noted:
            return None
        ours = self._is_merged(Path(project.root_path), noted, workspace.branch_name)
        return noted if ours else None

    def follow_target(
        self, project: Project, task: Task, workspace: Workspace, target: str
    ) -> list[str]:
        """Keep up with a target branch that was rebased, amended or replaced.

        The change was built on commits that are no longer part of it, and merging it as it is
        would bring them back. So only the agent's own part is put on the current version. Returns
        the files where that needs someone's decision; nothing has been moved then.
        """
        start = self.start_of_change(workspace, project)
        repo = Path(project.root_path)
        if start is None or self._is_merged(repo, start, target):
            return []
        head = run_git(repo, "rev-parse", f"refs/heads/{workspace.branch_name}").stdout.strip()
        if head == start:
            return []
        if not Path(workspace.worktree_path).is_dir():
            workspace = self.create_or_resume(project, task)
        return self.replay_on(workspace, start, head, target, only_if_clean=True)

    def replay_on(
        self,
        workspace: Workspace,
        base: str,
        head: str,
        target: str,
        *,
        only_if_clean: bool = False,
    ) -> list[str]:
        """Put a change on top of the current ``target``, because both changed the same places.

        Returns the files that now contain both versions, between Git's conflict marks. The old
        commits stay reachable under ``refs/agentos/kept``. With ``only_if_clean`` the result is
        committed, or, if there are conflicts, everything stays as it was.
        """
        path = Path(workspace.worktree_path)
        keep = resolve_project_state_dir(workspace.project_id, create=True) / "set-aside"
        self.repair_git_state(workspace, self.git_dir(workspace), keep / str(workspace.task_id))
        if self.inspect_changes(workspace)["modified"]:
            raise RuntimeError("The workspace holds changes that are not saved yet.")
        tip = run_git(path, "rev-parse", "--verify", f"refs/heads/{target}^{{commit}}")
        change = run_git_bytes(path, "diff", "--binary", "--full-index", f"{base}..{head}").stdout
        before = run_git(path, "rev-parse", "HEAD").stdout.strip()
        for commit in {head, before}:
            self._keep(path, workspace, commit)
        run_git(path, "reset", "--hard", "--quiet", tip.stdout.strip())
        applied = run_git_bytes(
            path, "apply", "--3way", "--whitespace=nowarn", check=False, stdin=change
        )
        marked = run_git(path, "diff", "--name-only", "--diff-filter=U", "-z").stdout.split("\0")
        marked = [name for name in marked if name]
        if applied.returncode != 0 and not marked:
            run_git(path, "reset", "--hard", "--quiet", before)
            raise RuntimeError("The change does not fit on the current branch any more.")
        if only_if_clean and marked:
            run_git(path, "reset", "--hard", "--quiet", before)
            return marked
        if only_if_clean:
            message = f"AgentOS moved task {workspace.task_id} to the current {target}"
            run_git(path, "commit", "--quiet", "--allow-empty", "-m", message)
        run_git(path, "reset", "--mixed", "--quiet")
        workspace.file_ownership_json = {
            **(workspace.file_ownership_json or {}),
            "base_commit": tip.stdout.strip(),
        }
        if only_if_clean:
            # Their content is all in the moved commit, so they can go once that is merged.
            moved = list(workspace.file_ownership_json.get("moved_commits") or [])
            workspace.file_ownership_json = {
                **workspace.file_ownership_json,
                "moved_commits": sorted({*moved, head[:12], before[:12]}),
            }
        self.db.commit()
        return marked

    @staticmethod
    def _move_aside(source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.move(source, target)

    @staticmethod
    def _keep(cwd: Path, workspace: Workspace, commit: str) -> None:
        run_git(cwd, "update-ref", f"refs/agentos/kept/{workspace.task_id}/{commit[:12]}", commit)

    def _branch_exists(self, repository: Path, branch: str) -> bool:
        ref = f"refs/heads/{branch}"
        return run_git(repository, "rev-parse", "--verify", ref, check=False).returncode == 0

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
            if parent is not None and parent.status != TaskStatus.COMPLETED.value:
                # Only a reviewer reads a change before it is merged.
                from app.services.companion_steps import change_under_review

                reviews = task.role_required in REVIEWER_ROLES
                parent = change_under_review(self.db, parent) if reviews else None
            if parent is None:
                raise WorkspaceDependencyMergeError(
                    f"Dependency {dependency.depends_on_task_id} is not complete"
                )
            if not parent.workspace_id or parent.role_required in READ_ONLY_ROLES:
                continue  # A text result, or a step done inside another one: no branch to merge.
            parent_workspace = self.db.get(Workspace, parent.workspace_id)
            if parent_workspace is None:
                raise WorkspaceDependencyMergeError(
                    f"Dependency {parent.id} workspace record is missing"
                )
            project = self.db.get(Project, parent_workspace.project_id)
            if project is not None and not self._branch_exists(
                Path(project.root_path), parent_workspace.branch_name
            ):
                if parent_workspace.status == "cleaned":
                    continue  # Merged and removed, so the default branch already has its work.
                raise WorkspaceDependencyMergeError(
                    f"Dependency {parent.id} branch {parent_workspace.branch_name} is missing"
                )
            if parent_workspace.branch_name not in branches:
                branches.append(parent_workspace.branch_name)
        return branches

    def _merge_dependency_branches(self, task: Task, workspace: Workspace) -> None:
        branches = self._dependency_branches(task)
        path = Path(workspace.worktree_path)
        for branch in branches:
            ancestor = run_git(path, "merge-base", "--is-ancestor", branch, "HEAD", check=False)
            if ancestor.returncode == 0:
                continue
            try:
                self._git(path, "merge", "--no-edit", "--no-ff", branch)
            except subprocess.CalledProcessError as exc:
                run_git(path, "merge", "--abort", check=False)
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
        raw = self._git_bytes(path, "status", "--porcelain=v1", "-z", "-uall")
        entries = self._parse_porcelain_z(raw)
        files = [rel_path for _xy, rel_path, _orig in entries]
        status_text = self._git(path, "status", "--porcelain")
        return {"modified": bool(files), "files": files, "status": status_text}

    def preserve_failed_changes(self, workspace: Workspace) -> dict[str, object]:
        state = self.inspect_changes(workspace)
        path = Path(workspace.worktree_path)
        pre_staged, _ = self._snapshot_index(path) if path.is_dir() else ([], b"")
        if state["modified"] or pre_staged:
            stage_result = self._stage_safe_changes(path, workspace=workspace)
            state["staged"] = stage_result["staged"]
            state["deleted"] = stage_result["deleted"]
            state["excluded"] = stage_result["excluded"]
            state["blocked_secrets"] = stage_result["blocked_secrets"]
            state["blocked_reason"] = stage_result["blocked_reason"]
            state["index_restored"] = stage_result.get("index_restored", True)
            if stage_result["blocked_reason"] is None and (
                stage_result["staged"] or stage_result["deleted"]
            ):
                self._git(
                    path,
                    "commit",
                    "-m",
                    f"AgentOS checkpoint for task {workspace.task_id}",
                )
                state["checkpointed"] = True
                state["commit"] = self._git(path, "rev-parse", "HEAD")
            else:
                state["checkpointed"] = False
        else:
            state["staged"] = []
            state["deleted"] = []
            state["excluded"] = []
            state["blocked_secrets"] = []
            state["blocked_reason"] = None
            state["index_restored"] = True
            state["checkpointed"] = False
        workspace.status = (
            "blocked"
            if state["blocked_reason"] in {
                "PREEXISTING_INDEX_NOT_EMPTY",
                "SECRET_DETECTED",
                "SECRET_DETECTED_IN_STAGED_DIFF",
                "INDEX_ROLLBACK_FAILED",
                "UNEXPECTED_STAGED_PATH",
                "OUTSIDE_OWNED_SCOPE",
            }
            else ("preserved" if state["checkpointed"] else workspace.status)
        )
        self.db.add(workspace)
        self.db.commit()
        return state

    def checkpoint_successful_changes(self, workspace: Workspace) -> dict[str, object]:
        state = self.inspect_changes(workspace)
        path = Path(workspace.worktree_path)
        pre_staged, _ = self._snapshot_index(path) if path.is_dir() else ([], b"")
        if state["modified"] or pre_staged:
            stage_result = self._stage_safe_changes(path, workspace=workspace)
            state["staged"] = stage_result["staged"]
            state["deleted"] = stage_result["deleted"]
            state["excluded"] = stage_result["excluded"]
            state["blocked_secrets"] = stage_result["blocked_secrets"]
            state["blocked_reason"] = stage_result["blocked_reason"]
            state["index_restored"] = stage_result.get("index_restored", True)
            if stage_result["blocked_reason"] is None and (
                stage_result["staged"] or stage_result["deleted"]
            ):
                self._git(
                    path,
                    "commit",
                    "-m",
                    f"AgentOS completed task {workspace.task_id}",
                )
                state["commit"] = self._git(path, "rev-parse", "HEAD")
                state["checkpointed"] = True
            else:
                state["checkpointed"] = False
        else:
            state["staged"] = []
            state["deleted"] = []
            state["excluded"] = []
            state["blocked_secrets"] = []
            state["blocked_reason"] = None
            state["index_restored"] = True
            state["checkpointed"] = False
        workspace.status = (
            "blocked"
            if state["blocked_reason"] is not None
            else "completed"
        )
        self.db.add(workspace)
        self.db.commit()
        return state

    @staticmethod
    def managed_worktree_root(project_id: str, *, create: bool = False) -> Path:
        """Worktrees live in AgentOS's own data folder, never beside the user's repository."""
        root = resolve_project_state_dir(project_id, create=create) / "worktrees"
        if create:
            root.mkdir(mode=0o700, exist_ok=True)
        return root.resolve()

    @staticmethod
    def legacy_worktree_root(repository: Path) -> Path:
        """Where earlier versions put worktrees. Used only to clean those up."""
        return (repository.resolve().parent / ".agentos-worktrees").resolve()

    def _root_for(self, project: Project, path: Path) -> Path:
        legacy = self.legacy_worktree_root(Path(project.root_path))
        resolved = path.resolve(strict=False)
        if resolved != legacy and resolved.is_relative_to(legacy):
            return legacy
        return self.managed_worktree_root(project.id)

    @staticmethod
    def safe_rmtree_worktree(path: Path, *, worktree_root: Path) -> None:
        """Remove a managed worktree directory strictly inside ``worktree_root``."""
        canonical_root = worktree_root.resolve()
        if path.is_symlink():
            raise PermissionError(
                f"WORKTREE_PATH_OUTSIDE_ROOT: refusing symlink worktree path {path}"
            )
        resolved = path.resolve(strict=False)
        if resolved == canonical_root or not resolved.is_relative_to(canonical_root):
            raise PermissionError(
                f"WORKTREE_PATH_OUTSIDE_ROOT: refusing deletion outside "
                f"{canonical_root}: {resolved}"
            )
        if resolved.exists():
            shutil.rmtree(resolved)

    def cleanup_worktree(
        self,
        workspace: Workspace,
        *,
        delete_branch: bool = False,
    ) -> dict[str, object]:
        """Remove a workspace worktree via Git and prune stale worktree metadata."""
        project = self.db.get(Project, workspace.project_id)
        if project is None:
            raise ValueError(f"Project not found: {workspace.project_id}")
        repo = Path(project.root_path).resolve()
        wt_path = Path(workspace.worktree_path)
        root = self._root_for(project, wt_path)
        removed = False
        branch_deleted = False

        if wt_path.is_symlink():
            raise PermissionError(
                f"WORKTREE_PATH_OUTSIDE_ROOT: refusing symlink worktree path {wt_path}"
            )
        resolved_wt = wt_path.resolve(strict=False)
        if resolved_wt == root or not resolved_wt.is_relative_to(root):
            raise PermissionError(
                f"WORKTREE_PATH_OUTSIDE_ROOT: refusing cleanup outside {root}: {resolved_wt}"
            )

        if wt_path.is_dir():
            # A detached commit would be lost for good once its worktree is gone.
            head = run_git(wt_path, "rev-parse", "HEAD", check=False).stdout.strip()
            if head and not run_git(
                repo, "for-each-ref", "--count=1", "--contains", head, check=False
            ).stdout.strip():
                self._keep(repo, workspace, head)
        if wt_path.exists():
            proc = run_git(repo, "worktree", "remove", "--force", str(wt_path), check=False)
            if proc.returncode == 0:
                removed = True
            elif wt_path.exists():
                self.safe_rmtree_worktree(wt_path, worktree_root=root)
                removed = True

        run_git(repo, "worktree", "prune", check=False)

        if delete_branch and workspace.branch_name:
            # What the merged branch contained at any point. Other kept commits hold work that
            # exists nowhere else, so they stay.
            moved = set((workspace.file_ownership_json or {}).get("moved_commits") or [])
            saved_trees = set(
                run_git(
                    repo, "log", "-n", "500", "--format=%T", workspace.branch_name, check=False
                ).stdout.split()
            )
            bproc = run_git(repo, "branch", "-D", workspace.branch_name, check=False)
            branch_deleted = bproc.returncode == 0
            kept = run_git(
                repo,
                "for-each-ref",
                "--format=%(refname)",
                f"refs/agentos/kept/{workspace.task_id}/",
                check=False,
            ).stdout.split()
            for ref in kept if branch_deleted else []:
                tree = run_git(repo, "rev-parse", f"{ref}^{{tree}}", check=False).stdout.strip()
                if tree in saved_trees or ref.rpartition("/")[2] in moved:
                    run_git(repo, "update-ref", "-d", ref, check=False)

        workspace.status = "cleaned"
        workspace.cleaned_at = datetime.now(UTC)
        self.db.add(workspace)
        self.db.commit()
        return {
            "workspace_id": workspace.id,
            "removed": removed,
            "branch_deleted": branch_deleted,
            "status": workspace.status,
        }

    def cleanup_after_merge(self, workspace: Workspace, target_branch: str) -> dict[str, object]:
        """Remove a merged task's worktree, and its branch once Git confirms it is merged."""
        project = self.db.get(Project, workspace.project_id)
        if project is None:
            raise ValueError(f"Project not found: {workspace.project_id}")
        if self.inspect_changes(workspace)["modified"]:
            raise ValueError("The workspace has unsaved edits, so it was kept")
        merged = self._is_merged(Path(project.root_path), workspace.branch_name, target_branch)
        return self.cleanup_worktree(workspace, delete_branch=merged)

    def discard_read_only(self, workspace: Workspace) -> None:
        """Remove the workspace of a finished step that only read. It is a copy of the project."""
        project = self.db.get(Project, workspace.project_id)
        if project is None or self.inspect_changes(workspace)["modified"]:
            return
        own = f"refs/heads/{workspace.branch_name}"
        holding = run_git(
            project.root_path, "for-each-ref", "--format=%(refname)", "--contains", own, check=False
        ).stdout.split()
        self.cleanup_worktree(workspace, delete_branch=any(ref != own for ref in holding))

    def _is_merged(self, repository: Path, branch: str, target: str) -> bool:
        proc = run_git(repository, "merge-base", "--is-ancestor", branch, target, check=False)
        return proc.returncode == 0

    def gc_worktrees(self, project: Project) -> dict[str, object]:
        """Remove worktrees of finished tasks without losing any work.

        A worktree with uncommitted changes is kept. A branch is deleted only when all of its
        commits are already in the default branch.
        """
        repo = Path(project.root_path).resolve()
        finished = {TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value}
        cleaned: list[str] = []
        skipped: list[str] = []
        kept_branches: list[str] = []
        workspaces = self.db.query(Workspace).filter(Workspace.project_id == project.id).all()
        for workspace in workspaces:
            if workspace.status == "cleaned":
                continue
            task = self.db.get(Task, workspace.task_id) if workspace.task_id else None
            if task is None or task.status not in finished:
                skipped.append(workspace.id)
                continue
            path = Path(workspace.worktree_path)
            if path.is_dir() and self.inspect_changes(workspace)["modified"]:
                skipped.append(workspace.id)
                continue
            try:
                target = self.target_branch(workspace, project)
            except RuntimeError:
                target = "HEAD"
            merged = self._is_merged(repo, workspace.branch_name, target)
            self.cleanup_worktree(workspace, delete_branch=merged)
            cleaned.append(workspace.id)
            if not merged and self._branch_exists(repo, workspace.branch_name):
                kept_branches.append(workspace.branch_name)
        run_git(repo, "worktree", "prune", check=False)
        return {"cleaned": cleaned, "skipped": skipped, "kept_branches": kept_branches}

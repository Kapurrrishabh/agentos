"""Projects as people really have them. Each one goes from a request to a merge."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, Task
from app.tests.fake_agent import install_fake_agent
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401


def change_and_merge(
    repo: Path, agents: Path, db: Session, turn: dict, *, branch: str = "main", scope: str = "src/"  # noqa: F811
) -> str:
    install_fake_agent(agents, "copilot", [turn])
    term = Terminal(db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    out = term.type(f"/run copilot --scope {scope}")
    proposal = db.query(IntegrationProposal).one_or_none()
    assert proposal is not None, out
    term.type(f"/approve {proposal.id[:8]} --accept-unverified --yes")
    merged = term.type(f"/apply {proposal.id[:8]} --allow-protected --yes")
    assert f"Merged into {branch}" in " ".join(merged.split()), out + merged
    assert git(repo, "status", "--porcelain") == ""
    assert git(repo, "branch", "--show-current") == branch
    return out


EDIT = {"write": {"src/calc.py": FIXED}}


def commit_all(repo: Path) -> None:  # noqa: F811
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "setup", "--allow-empty")


@pytest.mark.parametrize(
    "settings",
    [
        {"commit.gpgsign": "true", "gpg.program": "/usr/bin/false"},
        {"core.autocrlf": "true"},
        {"core.autocrlf": "input"},
        {"core.fileMode": "false"},
        {"core.ignoreCase": "false"},
        {"merge.ff": "only"},
        {"merge.conflictStyle": "zdiff3"},
        {"diff.noprefix": "true", "diff.renames": "copies"},
        {"color.ui": "always"},
        {"status.showUntrackedFiles": "no"},
        {"core.quotePath": "true"},
        {"push.default": "current", "pull.rebase": "true", "rebase.autoStash": "true"},
        {"core.untrackedCache": "true", "feature.manyFiles": "true"},
        {"commit.template": "/does/not/exist", "commit.verbose": "true"},
    ],
    ids=lambda value: ",".join(value),
)
def test_common_git_settings(
    settings: dict, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    for name, value in settings.items():
        git(repo, "config", name, value)
    turn = {"write": {"src/calc.py": FIXED, "src/new file.py": "x = 1\n"}}
    change_and_merge(repo, agents, production_db, turn)
    assert (repo / "src" / "new file.py").read_text() == "x = 1\n"


def test_no_git_identity_is_explained_before_any_credit_is_used(
    repo: Path, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    git(repo, "config", "--unset", "user.name")
    git(repo, "config", "--unset", "user.email")
    git(repo, "config", "user.useConfigOnly", "true")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("HOME", str(repo.parent / "empty home"))
    log = install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    out = term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    out += term.type("/run copilot --scope src/")
    assert "git config" in out and "user.email" in out, out
    assert not log.exists()


def test_unsigned_commits_are_mentioned(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "config", "commit.gpgsign", "true")
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    short = production_db.query(IntegrationProposal).one().id[:8]
    term.type(f"/approve {short} --accept-unverified --yes")
    out = " ".join(term.type(f"/apply {short} --allow-protected --yes").split())
    assert "Merged into main" in out and "these are unsigned" in out, out


@pytest.mark.parametrize("branch", ["master", "feature/new-login", "trunk"])
def test_other_branch_names(
    branch: str, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "branch", "-m", branch)
    change_and_merge(repo, agents, production_db, EDIT, branch=branch)


def test_a_project_with_a_submodule(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    lib = repo.parent / "lib"
    lib.mkdir()
    git(lib, "init", "-q", "-b", "main")
    git(lib, "config", "user.email", "t@example.com")
    git(lib, "config", "user.name", "T")
    (lib / "a.txt").write_text("a\n")
    commit_all(lib)
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "lib")
    commit_all(repo)
    change_and_merge(repo, agents, production_db, EDIT)
    assert (repo / "lib" / "a.txt").read_text() == "a\n"


def test_deleting_renaming_and_emptying_files(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    for name in ("old", "gone", "long"):
        (repo / "src" / f"{name}.py").write_text(f"# {name}\n" + "x = 1\n" * 50)
    commit_all(repo)
    turn = {"shell": ["mv src/old.py src/renamed.py; rm src/gone.py; : > src/long.py"]}
    change_and_merge(repo, agents, production_db, turn)
    assert sorted(path.name for path in (repo / "src").iterdir()) == [
        "calc.py",
        "long.py",
        "renamed.py",
    ]
    assert (repo / "src" / "long.py").read_text() == ""


def test_a_script_made_executable_and_a_tracked_link(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    (repo / "src" / "run.sh").write_text("#!/bin/sh\n")
    (repo / "src" / "link.py").symlink_to("calc.py")
    commit_all(repo)
    turn = {"write": {"src/calc.py": FIXED}, "shell": ["chmod +x src/run.sh"]}
    change_and_merge(repo, agents, production_db, turn)
    assert os.access(repo / "src" / "run.sh", os.X_OK)
    assert (repo / "src" / "link.py").is_symlink()


def test_a_large_file_and_many_files(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turn = {
        "write": {f"src/gen/m{n}.py": f"v = {n}\n" for n in range(300)},
        "shell": ["yes 'some text for a big file' | head -c 6000000 > src/big.txt"],
    }
    change_and_merge(repo, agents, production_db, turn)
    assert (repo / "src" / "big.txt").stat().st_size == 6_000_000


def test_names_in_other_scripts(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turn = {"write": {"src/übersicht.md": "x\n", "src/日本語.md": "x\n", "src/😀.md": "x\n"}}
    change_and_merge(repo, agents, production_db, turn)
    assert (repo / "src" / "日本語.md").exists()


def test_started_from_a_folder_inside_the_project(
    repo: Path, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.chdir(repo / "src")
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo / "src")
    assert term.shell.project_root == repo.resolve()


def test_a_project_with_ignored_folders_full_of_files(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    (repo / ".gitignore").write_text("node_modules/\n.venv/\n.env\n")
    commit_all(repo)
    (repo / "node_modules" / "x").mkdir(parents=True)
    (repo / "node_modules" / "x" / "index.js").write_text("1\n")
    (repo / ".env").write_text("SECRET=1\n")
    change_and_merge(repo, agents, production_db, EDIT)
    assert (repo / ".env").read_text() == "SECRET=1\n"


def test_a_project_that_was_never_pushed_or_has_a_remote_that_is_gone(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "remote", "add", "origin", "https://invalid.example/x.git")
    change_and_merge(repo, agents, production_db, EDIT)


def test_hooks_of_the_project_do_not_stop_agentos(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    subprocess.run(["git", "commit", "-m", "x", "--allow-empty"], cwd=repo, capture_output=True)
    change_and_merge(repo, agents, production_db, EDIT)


# -- branches ------------------------------------------------------------------------------------


@pytest.mark.parametrize("remote_head", [True, False])
def test_a_change_goes_back_to_the_branch_the_person_is_on(
    remote_head: bool, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    if remote_head:
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    Terminal(production_db, repo).type("How does calc.py add numbers?")  # First use, on main.
    git(repo, "switch", "-qc", "feature/login")
    (repo / "src" / "half.py").write_text("unfinished\n")
    (repo / "README.md").write_text("mine\n")
    commit_all(repo)
    before = git(repo, "rev-parse", "main")
    change_and_merge(repo, agents, production_db, EDIT, branch="feature/login")
    proposal = production_db.query(IntegrationProposal).one()
    assert proposal.changed_files_json == ["src/calc.py"]
    assert git(repo, "rev-parse", "main") == before, "unfinished work must not reach main"


def test_the_branch_of_the_first_use_may_be_gone(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "switch", "-qc", "feature/login")
    Terminal(production_db, repo).type("How does calc.py add numbers?")
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-D", "feature/login")
    change_and_merge(repo, agents, production_db, EDIT)


def test_the_branch_can_be_deleted_while_the_change_is_made(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "switch", "-qc", "feature/login")
    leave = f"git -C '{repo}' switch -q main; git -C '{repo}' branch -D feature/login"
    turn = {**EDIT, "shell": [leave]}
    change_and_merge(repo, agents, production_db, turn)


def test_switching_branches_meanwhile_does_not_change_the_target(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "branch", "other")
    install_fake_agent(
        agents, "copilot", [{**EDIT, "shell": [f"git -C '{repo}' switch -q other"]}]
    )
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    short = production_db.query(IntegrationProposal).one().id[:8]
    assert git(repo, "branch", "--show-current") == "other"
    term.type(f"/approve {short} --accept-unverified --yes")
    out = " ".join(term.type(f"/apply {short} --allow-protected --yes").split())
    assert "git switch main" in out, out
    git(repo, "switch", "-q", "main")
    assert "Merged into main" in term.type(f"/apply {short} --allow-protected --yes")


@pytest.mark.parametrize(
    "prepare, expected",
    [(["checkout", "-q", "--detach"], "git switch"), (["branch", "agentos"], "git branch -m")],
)
def test_what_would_fail_later_is_said_before_any_credit_is_used(
    prepare: list, expected: str, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, *prepare)
    log = install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    out = term.type("/run copilot --scope src/")
    assert "REPOSITORY_NOT_READY" in out and expected in out, out
    assert not log.exists()


# -- files that become folders, and the other way round ----------------------------------------


def test_a_folder_of_tracked_files_can_become_a_file(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    (repo / "src" / "data").mkdir()
    (repo / "src" / "data" / "a.txt").write_text("a\n")
    commit_all(repo)
    turn = {"shell": ["rm -r src/data; echo one > src/data"]}
    change_and_merge(repo, agents, production_db, turn)
    assert (repo / "src" / "data").read_text() == "one\n"


def test_a_file_can_become_a_folder(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    (repo / "src" / "api").write_text("x\n")
    commit_all(repo)
    turn = {"shell": ["rm src/api; mkdir src/api; echo 1 > src/api/i.py"]}
    change_and_merge(repo, agents, production_db, turn)
    assert (repo / "src" / "api" / "i.py").read_text() == "1\n"


def test_an_ignored_file_with_the_same_content_is_no_obstacle(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    (repo / ".gitignore").write_text("src/same.txt\n")
    commit_all(repo)
    (repo / "src" / "same.txt").write_text("same\n")
    turn = {"write": {"src/same.txt": "same\n", ".gitignore": "\n"}}
    change_and_merge(repo, agents, production_db, turn, scope="src/,.gitignore")


# -- more than one thing at a time ---------------------------------------------------------------


def last_proposal(db: Session) -> str:
    db.expire_all()
    rows = db.query(IntegrationProposal).order_by(IntegrationProposal.created_at).all()
    return rows[-1].id[:8]


def test_two_changes_waiting_at_once_can_both_be_merged(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(
        agents, "copilot", [{"write": {"src/one.py": "1\n"}}, {"write": {"src/two.py": "2\n"}}]
    )
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    waiting = []
    for name in ("one", "two"):
        term.type(f"Fix the crash in {name}.py of calc")
        term.type("/run copilot")
        term.type(f"/run copilot --scope src/{name}.py")
        waiting.append(last_proposal(production_db))
    assert len(set(waiting)) == 2
    for short in waiting:
        term.type(f"/approve {short} --accept-unverified --yes")
    for short in waiting:
        out = term.type(f"/apply {short} --allow-protected --yes")
        assert "Merged into main" in out, out
    assert (repo / "src" / "one.py").exists() and (repo / "src" / "two.py").exists()


def test_a_whole_feature_in_separate_steps_on_a_feature_branch(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "switch", "-qc", "feature/sub")
    (repo / "src" / "wip.py").write_text("mine\n")
    commit_all(repo)
    before = git(repo, "rev-parse", "main")
    install_fake_agent(
        agents,
        "copilot",
        [
            {"say": "Plan."},
            {"write": {"src/calc.py": FIXED}},
            {"write": {"tests/test_calc.py": "def test(): pass\n"}},
            {"write": {"docs/calc.md": "sub(a, b)\n"}},
            {"say": "Looks good."},
        ],
    )
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    for step, scope in (("impl", "src/"), ("tests", "tests/"), ("docs", "docs/")):
        task = term.task(step).id[:8]
        term.type(f"/run copilot {task} --scope {scope}")
        short = last_proposal(production_db)
        term.type(f"/approve {short} --accept-unverified --yes")
        out = term.type(f"/apply {short} --yes")
        assert "Merged into feature/sub" in out, out
    assert "Looks good." in term.type("/run copilot")
    production_db.expire_all()
    root = production_db.query(Task).filter_by(role_required="objective").one()
    assert root.status == "COMPLETED"
    assert git(repo, "rev-parse", "main") == before
    assert git(repo, "status", "--porcelain") == ""
    assert not [line for line in git(repo, "branch").splitlines() if "agentos/" in line]


def test_the_person_keeps_working_while_a_change_waits(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    short = last_proposal(production_db)
    (repo / "README.md").write_text("More\n")
    term.type(f"/approve {short} --accept-unverified --yes")
    out = " ".join(term.type(f"/apply {short} --allow-protected --yes").split())
    assert "uncommitted changes (README.md)" in out, out
    commit_all(repo)
    assert "Merged into main" in term.type(f"/apply {short} --allow-protected --yes")
    assert (repo / "README.md").read_text() == "More\n"


# -- a branch that is rewritten while a change waits -------------------------------------------


def waiting_change(repo: Path, agents: Path, db: Session, *turns: dict) -> Terminal:  # noqa: F811
    """One commit of the person that is not pushed, and a change that waits on top of it."""
    git(repo, "branch", "upstream")
    (repo / "README.md").write_text("mine\n")
    (repo / "src" / "oops.py").write_text("by mistake\n")
    commit_all(repo)
    install_fake_agent(agents, "copilot", [EDIT, *turns])
    term = Terminal(db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    return term


def rebase(repo: Path) -> None:  # noqa: F811
    """What ``git pull --rebase`` does when someone else has pushed."""
    git(repo, "switch", "-q", "upstream")
    (repo / "NEWS.md").write_text("theirs\n")
    commit_all(repo)
    git(repo, "switch", "-q", "main")
    git(repo, "rebase", "-q", "upstream")


def amend(repo: Path) -> None:  # noqa: F811
    git(repo, "rm", "-q", "src/oops.py")
    git(repo, "commit", "-q", "--amend", "-m", "setup")


@pytest.mark.parametrize("rewrite", [rebase, amend])
@pytest.mark.parametrize("when", ["before approval", "after approval", "before verify"])
def test_a_rewritten_branch_gets_only_the_agents_change(
    rewrite, when: str, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    approve, apply = (
        f"/approve {short} --accept-unverified --yes",
        f"/apply {short} --allow-protected --yes",
    )
    if when == "after approval":
        term.type(approve)
    rewrite(repo)
    verify = f"/verify {short}"
    first = {"before approval": approve, "after approval": apply, "before verify": verify}[when]
    out = " ".join(term.type(first).split())
    assert "READY_FOR_REVIEW" in out if when == "before verify" else "Look at it again" in out, out
    production_db.expire_all()
    proposal = production_db.query(IntegrationProposal).one()
    assert proposal.changed_files_json == ["src/calc.py"] and not proposal.approved_diff_hash
    assert "APPROVED" in term.type(approve)
    assert "Merged into main" in term.type(apply)
    assert (repo / "src" / "calc.py").read_text() == FIXED
    assert (repo / "src" / "oops.py").exists() is (rewrite is rebase)
    assert git(repo, "status", "--porcelain") == ""


def test_a_rewritten_branch_that_clashes_is_corrected(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    both = FIXED.replace("return a + b", "return b + a")
    term = waiting_change(repo, agents, production_db, {"write": {"src/calc.py": both}})
    short = last_proposal(production_db)
    git(repo, "rm", "-q", "src/oops.py")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n\n\nX = 1\n")
    git(repo, "commit", "-qa", "--amend", "-m", "setup")
    out = " ".join(term.type(f"/approve {short} --accept-unverified --yes").split())
    assert "merge conflicts" in out and "src/calc.py" in out and "README" not in out, out
    task = term.task("fix").id[:8]
    term.type(f"/resume {task}")
    term.type(f"/run copilot {task}")
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {short} --allow-protected --yes")
    assert (repo / "src" / "calc.py").read_text() == both
    assert not (repo / "src" / "oops.py").exists()


@pytest.mark.parametrize("merged_first", [True, False])
def test_a_target_that_is_deleted_while_a_change_waits(
    merged_first: bool, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "switch", "-qc", "feature/x")
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    git(repo, "switch", "-q", "main")
    if merged_first:
        git(repo, "merge", "-q", "--no-ff", "-m", "merge", "feature/x")
    git(repo, "branch", "-D", "feature/x")
    out = term.type(f"/verify {short}")
    assert "READY_FOR_REVIEW" in out, out
    term.type(f"/approve {short} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {short} --allow-protected --yes")
    assert (repo / "src" / "oops.py").exists() is merged_first
    assert (repo / "src" / "calc.py").read_text() == FIXED


@pytest.mark.parametrize("way", ["merge", "cherry-pick", "copy into a rewritten branch"])
@pytest.mark.parametrize("approved", [True, False])
def test_a_change_brought_over_by_hand_is_closed(
    approved: bool, way: str, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = waiting_change(repo, agents, production_db)
    short, proposal = last_proposal(production_db), production_db.query(IntegrationProposal).one()
    if approved:
        term.type(f"/approve {short} --accept-unverified --yes")
    if way == "copy into a rewritten branch":
        amend(repo)
    git(repo, *(["merge", "-q"] if way == "merge" else ["cherry-pick"]), proposal.head_commit)
    out = " ".join(term.type(f"/verify {short}").split())
    assert "already in 'main'" in out, out
    assert term.task("fix").status == "COMPLETED"
    root = production_db.query(Task).filter_by(role_required="objective").one()
    assert root.status in {"COMPLETED", "PLANNED"}
    assert (repo / "src" / "calc.py").read_text() == FIXED


def test_references_of_a_moved_change_are_removed_after_the_merge(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    amend(repo)
    term.type(f"/verify {short}")
    assert git(repo, "for-each-ref", "refs/agentos")
    term.type(f"/approve {short} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {short} --allow-protected --yes")
    assert git(repo, "for-each-ref", "refs/agentos") == ""


def test_a_correction_names_the_branch_if_the_old_one_was_renamed(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "switch", "-qc", "feature/x")
    again = {"write": {"src/calc.py": FIXED + "\n"}}
    term = waiting_change(repo, agents, production_db, again)
    git(repo, "branch", "-m", "feature/y")
    term.type(f"/deny {last_proposal(production_db)} more")
    task = term.task("fix").id[:8]
    term.type(f"/resume {task}")
    out = " ".join(term.type(f"/run copilot {task}").split())
    assert "'feature/x' no longer exists. The change now goes to 'feature/y'" in out, out


def test_a_step_does_not_start_on_a_branch_without_the_earlier_steps(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "switch", "-qc", "feature/x")
    log = install_fake_agent(
        agents, "copilot", [{"say": "Plan."}, EDIT, {"write": {"tests/test_a.py": "x = 1\n"}}]
    )
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    term.type(f"/apply {short} --allow-protected --yes")
    git(repo, "switch", "-q", "main")
    tests = term.task("tests").id[:8]
    out = " ".join(term.type(f"/run copilot {tests} --scope tests/").split())
    assert "OTHER_BRANCH" in out and "git switch feature/x" in out, out
    assert log.read_text().count('"prompt"') == 2
    git(repo, "switch", "-q", "feature/x")
    assert "Changed: tests/test_a.py" in term.type(f"/run copilot {tests} --scope tests/")


def test_cleaning_up_keeps_what_exists_nowhere_else(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    from app.database.models import Workspace
    from app.services.workspace_service import WorkspaceService

    install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("Review my last commit")
    service = WorkspaceService(production_db)
    task = term.task("review")
    space = service.create_or_resume(term.shell.project, task)
    (Path(space.worktree_path) / "notes.txt").write_text("only here\n")
    git(Path(space.worktree_path), "add", ".")
    git(Path(space.worktree_path), "commit", "-qm", "notes")
    service.discard_read_only(space)
    assert production_db.get(Workspace, space.id).status == "cleaned"
    assert space.branch_name in git(repo, "branch")


def test_cleaning_up_compares_with_the_branch_the_change_went_to(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    from app.services.workspace_service import WorkspaceService

    git(repo, "switch", "-qc", "feature/x")
    term = waiting_change(repo, agents, production_db)
    branch = production_db.query(IntegrationProposal).one().source_branch
    git(repo, "merge", "-q", branch)
    term.type(f"/cancel {term.task('fix').id[:8]}")
    result = WorkspaceService(production_db).gc_worktrees(term.shell.project)
    assert result["kept_branches"] == [] and branch not in git(repo, "branch")


@pytest.mark.parametrize("way", ["squash", "rebased copy"])
def test_a_later_step_starts_where_the_earlier_work_is(
    way: str, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "switch", "-qc", "feature/x")
    turns = [{"say": "Plan."}, EDIT, {"write": {"tests/test_a.py": "x = 1\n"}}]
    install_fake_agent(agents, "copilot", turns)
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    term.type(f"/apply {short} --allow-protected --yes")
    git(repo, "switch", "-q", "main")
    (repo / "NEWS.md").write_text("x\n")
    commit_all(repo)
    if way == "squash":
        git(repo, "merge", "-q", "--squash", "feature/x")
        git(repo, "commit", "-qm", "feature x")
    else:
        git(repo, "switch", "-qc", "copy", "feature/x")
        git(repo, "rebase", "-q", "main")
    tests = term.task("tests").id[:8]
    assert "Changed: tests/test_a.py" in term.type(f"/run copilot {tests} --scope tests/")


def test_verify_withdraws_an_approval_after_a_rewrite(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    amend(repo)
    term.type(f"/verify {short}")
    production_db.expire_all()
    proposal = production_db.query(IntegrationProposal).one()
    assert proposal.status == "READY_FOR_REVIEW" and proposal.approved_diff_hash is None
    assert "Merged" not in term.type(f"/apply {short} --allow-protected --yes")


def test_a_branch_rewritten_during_the_run(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    (repo / "src" / "oops.py").write_text("by mistake\n")
    commit_all(repo)
    fix = f"cd '{repo}' && git rm -q src/oops.py && git commit -q --amend -m setup --allow-empty"
    change_and_merge(repo, agents, production_db, {**EDIT, "shell": [fix]})
    assert production_db.query(IntegrationProposal).one().changed_files_json == ["src/calc.py"]
    assert not (repo / "src" / "oops.py").exists()


@pytest.mark.parametrize("setting", ["error", "fix"])
def test_moving_a_change_keeps_its_whitespace(
    setting: str, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    git(repo, "config", "apply.whitespace", setting)
    (repo / "README.md").write_text("mine\n")
    commit_all(repo)
    spaced = FIXED + "# two spaces  \n\n"
    install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": spaced}}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    short = last_proposal(production_db)
    git(repo, "commit", "-q", "--amend", "-m", "other")
    term.type(f"/verify {short}")
    term.type(f"/approve {short} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {short} --allow-protected --yes")
    assert (repo / "src" / "calc.py").read_text() == spaced


def test_a_workspace_made_again_remembers_where_the_work_began(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    import shutil

    from app.database.models import Workspace
    from app.services.workspace_service import WorkspaceService

    term = waiting_change(repo, agents, production_db)
    task = term.task("fix")
    space = production_db.get(Workspace, task.workspace_id)
    began = space.file_ownership_json["base_commit"]
    shutil.rmtree(space.worktree_path)
    amend(repo)
    WorkspaceService(production_db).create_or_resume(term.shell.project, task)
    assert space.file_ownership_json["base_commit"] == began


def test_checking_again_withdraws_an_approval(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    """New checks can end differently, so what was approved before them no longer holds."""
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    assert "READY_FOR_REVIEW" in term.type(f"/verify {short}")
    production_db.expire_all()
    assert production_db.query(IntegrationProposal).one().approved_diff_hash is None
    assert "Merged" not in term.type(f"/apply {short} --allow-protected --yes")


def test_a_change_that_does_not_fit_counts_as_a_conflict(production_db: Session) -> None:
    from app.workspaces.proposals import IntegrationProposalService

    service = IntegrationProposalService(production_db)
    found = service._conflicts(None, {}, "main", ["b.py", "a.py"])  # type: ignore[arg-type]
    assert found["has_conflicts"] is True and found["conflicting_files"] == ["a.py", "b.py"]

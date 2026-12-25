"""Whether a result is what was asked for: its programs are run, and its conditions measured.

A program runs only after a yes of the person, in a clone of the separate copy that is thrown away
afterwards. It gets copies of the files it needs, so neither the originals nor the change can be
harmed, also not by something that the program leaves running.
What it makes is kept outside Git, and is put into the project when the change is merged.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
import tomllib
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy.orm import Session

from app.core.media import MEDIA_SUFFIXES, READABLE, read_media
from app.database.models import (
    IntegrationCheck,
    IntegrationProposal,
    Project,
    ProposalStatus,
    Task,
)
from app.orchestration.outcome import (
    TWICE,
    Finding,
    Program,
    measure,
    said_twice,
    script_of,
)
from app.orchestration.tree import Tree, tree_of
from app.paths import resolve_project_state_dir
from app.security.display import visible
from app.security.file_policy import is_sensitive_name, steers
from app.security.git import run_git
from app.security.pages import (
    markdown_is_quiet,
    page_is_quiet,
    points_outside,
    style_is_quiet,
)
from app.security.sandbox import has_sandbox, missing_imports
from app.services.surroundings import python_of
from app.workspaces.verification import (
    MAX_PROGRAM_SECONDS,
    PROGRAM_SCOPE,
    SINCE_SCOPE,
    VERSION_SCOPE,
    VerificationCommand,
    VerificationRunner,
)
from app.workspaces.verification_approval import build_redacted_preview

MAX_RESULT_BYTES = 4_000_000_000
MAX_SAID = 2_500  # Characters of an error. The end of it names the cause.
MAX_SHOWN = 12_000  # A longer result is not read by a model.


def results_folder(project_id: str, task_id: str, *, create: bool = False) -> Path:
    folder = resolve_project_state_dir(project_id, create=create) / "results" / task_id
    if create:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def check_outcome(
    db: Session,
    runner: VerificationRunner,
    proposal: IntegrationProposal,
    working_dir: Path,
    verification: dict[str, object],
    *,
    human_actor: str | None,
) -> dict[str, object]:
    """Add to the result of the project's own checks what the tree of this task demands."""
    task, project = db.get(Task, proposal.task_id), db.get(Project, proposal.project_id)
    tree = tree_of(db, task) if task is not None else None
    if task is None or project is None or tree is None:
        return verification
    if not (tree.outcome.conditions or tree.outcome.programs):
        return verification
    ran: list[dict[str, Any]] = []
    folder = results_folder(project.id, task.id, create=bool(tree.outcome.programs))
    if tree.outcome.programs:
        root = Path(project.root_path)
        ran = _run_programs(runner, proposal, tree, root, working_dir, folder, human_actor)
    waits = any(check["status"] != "PASSED" for check in ran)
    findings: list[Finding] = []
    results: dict[str, str] = {}
    if not waits:
        made = {name for item in tree.outcome.programs for name in item.creates}

        def read(name: str) -> Path | None:
            return plain_file(folder if name in made else working_dir, name)

        findings = measure(tree.outcome.conditions, read)
        findings += _made_nothing(tree, read)
        results = {name: digest_of(path) for name in sorted(made) if (path := read(name))}
    changed = list(proposal.changed_files_json or [])
    rows = [_record(db, proposal, item, working_dir) for item in findings]
    settings = {".agentos.json", "pyproject.toml"}
    taken_away = (
        verification.get("status") == "NOT_CONFIGURED"
        and not settings.isdisjoint(changed)
        and bool(runner.discover_commands(project.root_path))
    )
    open_files = _not_covered(tree, ran, findings, changed, working_dir)
    verdict = _together(verification, ran, findings, rows, open_files, taken_away=taken_away)
    return {**verdict, "results": results}


def plain_file(root: Path, name: str) -> Path | None:
    """The file itself, not one that a link in its path leads to."""
    path = root
    for part in PurePosixPath(name).parts:
        path = path / part
        if path.is_symlink():
            return None
    return path if path.is_file() else None


# -- the first run -------------------------------------------------------------------------------


@dataclass
class Tried:
    """What the programs of a plan really did, before a senior spends credit on judging them."""

    allowed: bool = True
    ran: bool = True
    problems: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    texts: dict[str, str] = field(default_factory=dict)
    program: Program | None = None  # The one that has to be repaired.
    checks: bool = False  # These were the checks of the project, not a program of the plan.
    passed: bool = False  # Tests ran to their end and passed. No word about lint or a plan.


def try_programs(
    db: Session,
    runner: VerificationRunner,
    project: Project,
    task: Task,
    working_dir: Path,
    *,
    human_actor: str,
    by: str = "",
) -> Tried:
    """Run the programs on the change as free models left it. The person is asked as always."""
    tree = tree_of(db, task)
    assert tree is not None
    folder = results_folder(project.id, task.id, create=True)
    root = Path(project.root_path)
    for program in tree.outcome.programs:
        if lacking := _cannot_start(working_dir, program):
            # Known without running it, so nobody has to be asked.
            return Tried(ran=False, problems=[lacking], program=program)
    ran = _run_programs(runner, None, tree, root, working_dir, folder, human_actor, by)
    tried = Tried()
    programs = tree.outcome.programs
    for program, check in zip(programs, ran, strict=False):
        if check.get("status") == "PASSED":
            tried.facts.append(f"{program}: ran without an error")
            continue
        if not check.get("executed"):
            return Tried(allowed=False)
        said = str(check.get("said") or "").strip()[-MAX_SAID:]
        tried.program = program
        tried.problems.append(
            f"{program} ended with exit code {check.get('exit_code')} "
            f"({check.get('reason_code') or 'an error'}):\n{said}"
        )
        return tried
    makers = {name: program for program in programs for name in program.creates}

    def read(name: str) -> Path | None:
        return plain_file(folder, name)

    mine = [item for item in tree.outcome.conditions if item.file in makers]
    for finding in [*measure(mine, read), *_made_nothing(tree, read)]:
        tried.facts.append(str(finding))
        if finding.met is False:
            tried.problems.append(f"The program ran, but its result is wrong. {finding}")
            tried.program = tried.program or makers[finding.condition.file]
    for name in makers:
        path = read(name)
        if path is None:
            continue
        if path.suffix.lower() in MEDIA_SUFFIXES:
            tried.facts.append(about_result(folder, name))
        elif path.stat().st_size <= MAX_SHOWN:
            with suppress(OSError, UnicodeDecodeError):
                tried.texts[name] = path.read_text(encoding="utf-8")
                if line := said_twice(name, tried.texts[name]):
                    # A question and no fault: only a reader knows whether it is meant.
                    tried.facts.append(f'{name}: {TWICE}: "{line[:120]}". Is that meant?')
    return tried


# Such an error is about the closed copy and says nothing about the change.
_NOT_THE_CHANGE = re.compile(
    r"operation not permitted|permission denied|\b(?:EPERM|EACCES|ENOTFOUND|EAI_AGAIN)\b"
    r"|no such host|nodename nor servname|network is unreachable|could not resolve"
    r"|command not found|not a git repository|no tests ran",
    re.I,
)
_MODULE = re.compile(r"[A-Za-z_@][\w@-]{0,80}")
_MISSING = re.compile(r"no module named '?([\w.]+)|cannot find module '([^'\n]+)'", re.I)


def _asks_for_nothing_there(said: str, working_dir: Path, since: str) -> bool | None:
    """Whether a change imports what does not exist. ``None`` if no module is missing.

    The closed copy cannot reach every package that this Mac has. So a module only counts as a
    fault if the change itself names it first, and nothing in the project is called like that.
    """
    found = _MISSING.search(said)
    if found is None:
        return None
    module = (found[1] or found[2]).strip()
    changed = changed_since_commit(working_dir, since)
    texts = [(working_dir / item).read_text(encoding="utf-8", errors="replace") for item in changed]
    if module.startswith("."):  # A path inside the project. No package of this Mac is meant.
        return any(module in text for text in texts)
    name = PurePosixPath(module).stem if "/" in module else module.split(".")[0]
    if _MODULE.fullmatch(name) is None:
        return None  # A test printed this. Nothing of it may look like an option to Git.
    listed = run_git(working_dir, "ls-files", "--cached", "--others", "-z", check=False).stdout
    paths = [PurePosixPath(item) for item in listed.split("\0") if item]
    if any(name == path.stem or name in path.parts for path in paths):
        # A package that this change has put into src/, where its own tests do not look. That is a
        # fault of the change, and was taken for one of the closed copy.
        return any(path.parts[0] == "src" for path in _new_in_src(working_dir, since, name))
    if run_git(working_dir, "grep", "-qwF", "-e", name, since, "--", check=False).returncode == 0:
        return False
    return any(re.search(rf"\b{re.escape(name)}\b", text) for text in texts)


def _new_in_src(working_dir: Path, since: str, name: str) -> list[PurePosixPath]:
    """The files of the package ``name`` in src/, if it was not there at the commit ``since``."""
    changed = [PurePosixPath(item) for item in changed_since_commit(working_dir, since)]
    inside = [path for path in changed if len(path.parts) > 1 and path.parts[0] == "src"]
    mine = [path for path in inside if PurePosixPath(path.parts[1]).stem == name]
    before = run_git(working_dir, "ls-tree", "-r", "--name-only", since, "src", check=False).stdout
    there = {PurePosixPath(item).parts[1] for item in before.splitlines() if item.count("/")}
    return [] if any(path.parts[1] in there for path in mine) else mine


# All that Python's packaging takes (PEP 440), such as "1.0.0-beta.1" and "1.0+local".
_VERSION = re.compile(
    r"v?(?:\d+!)?\d+(?:\.\d+)*(?:[-_.]?(?:alpha|beta|preview|pre|rc|a|b|c)[-_.]?\d*)?"
    r"(?:-\d+|[-_.]?(?:post|rev|r)[-_.]?\d*)?(?:[-_.]?dev[-_.]?\d*)?"
    r"(?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?",
    re.I,
)
_BUILDS = {"setuptools": "setuptools.build_meta", "hatchling": "hatchling.build"}


def can_be_installed(working_dir: Path, since: str) -> tuple[str, str] | None:
    """A new ``pyproject.toml`` as it is, and so that the program can be installed with it.

    Five of eleven programs passed all tests and could not be installed, because nobody had given
    them a version. The words "what you do not know, leave out" were meant for posts. Others were
    installed without their web page.
    """
    name = "pyproject.toml"
    if run_git(working_dir, "cat-file", "-e", f"{since}:{name}", check=False).returncode == 0:
        return None  # It was there before. What stands in it is the person's own.
    if (path := plain_file(working_dir, name)) is None:
        return None
    try:
        text = after = path.read_text(encoding="utf-8")
        said = tomllib.loads(text)
        project, build = said.get("project"), said.get("build-system") or {}
        if not isinstance(project, dict) or not isinstance(project.get("name"), str):
            return None
        version, backend = project.get("version"), build.get("build-backend")
        if version is None and "version" not in (project.get("dynamic") or []):
            after = re.sub(r"(?m)^(name\s*=.*)$", r'\1\nversion = "0.1.0"', after, count=1)
        elif isinstance(version, str) and _VERSION.fullmatch(version) is None:
            old = rf"(?m)^version\s*=\s*([\"']){re.escape(version)}\1"
            after = re.sub(old, 'version = "0.1.0"', after, count=1)
        # Without the table, pip takes setuptools.
        needs = [str(need) for need in build.get("requires") or ["setuptools"]]
        tool = next((t for t in _BUILDS if any(need.startswith(t) for need in needs)), "")
        if build and tool and backend != _BUILDS[tool] and not build.get("backend-path"):
            right = f'build-backend = "{_BUILDS[tool]}"'
            after = re.sub(r"(?m)^build-backend\s*=.*$", right, after, count=1)
            if backend is None:
                after = after.replace("[build-system]", f"[build-system]\n{right}", 1)
        more = _files_beside_the_code(working_dir, since)
        known = (said.get("tool") or {}).get("setuptools") or {}
        if tool == "setuptools" and more and "package-data" not in known:
            table = "".join(f"{package} = {json.dumps(kinds)}\n" for package, kinds in more.items())
            after = f"{after.rstrip()}\n\n[tool.setuptools.package-data]\n{table}"
        tomllib.loads(after)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
        return None  # Not that simple. The checks and the senior say what is wrong.
    return None if after == text else (text, after)


def _files_beside_the_code(working_dir: Path, since: str) -> dict[str, list[str]]:
    """Pages, styles and data inside of a new package in src/, as patterns below that package."""
    found: dict[str, set[str]] = {}
    for item in changed_since_commit(working_dir, since):
        top, *rest = PurePosixPath(item).parts
        if top == "src" and len(rest) > 1 and re.fullmatch(r"\w+", rest[0]):
            if PurePosixPath(item).suffix not in {".py", ".pyc", ""}:
                found.setdefault(rest[0], set()).add("/".join([*rest[1:-1], "*"]))
    return {package: sorted(kinds) for package, kinds in sorted(found.items())}


_LOOKS_ELSEWHERE = re.compile(r"\bpythonpath\b|\bsys\.path\b", re.I)
_PYTEST_TABLE = re.compile(r"^\[tool\.pytest\.ini_options\][ \t]*(?:#.*)?$", re.M)


def lets_tests_find_src(working_dir: Path, since: str) -> tuple[str, str] | None:
    """``pyproject.toml`` as it is, and so that pytest looks for a new package in src/.

    Four of four new projects forgot it. Every test failed then, and a senior was paid for a line
    that is always the same. ``None`` if there is nothing to do, or if it is not that simple.
    """
    changed = changed_since_commit(working_dir, since)
    tests = [n for n in changed if n.endswith(".py") and "test" in PurePosixPath(n).name.lower()]
    texts = {n: (working_dir / n).read_text(encoding="utf-8", errors="replace") for n in tests}
    code = [PurePosixPath(name).parts for name in changed if name.endswith(".py")]
    packages = {PurePosixPath(p[1]).stem for p in code if len(p) > 1 and p[0] == "src"}
    new = [name for name in packages if _new_in_src(working_dir, since, name)]
    used = [
        name
        for name in new
        if any(re.search(rf"^\s*(?:from|import)\s+{re.escape(name)}\b", text, re.M)
               for text in texts.values())
    ]  # fmt: skip
    if not used:
        return None
    settings = ["pytest.ini", "tox.ini", "setup.cfg", "conftest.py", "tests/conftest.py"]
    for name in [*settings, "pyproject.toml"]:
        path = plain_file(working_dir, name)
        if path is None:
            continue
        if _LOOKS_ELSEWHERE.search(path.read_text(encoding="utf-8", errors="replace")):
            return None
        if name in {"pytest.ini", "tox.ini"}:
            return None  # Then pytest does not read pyproject.toml.
    path = plain_file(working_dir, "pyproject.toml")
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    line = 'pythonpath = ["src"]'
    if table := _PYTEST_TABLE.search(text):
        after = f"{text[: table.end()]}\n{line}{text[table.end() :]}"
    else:
        after = f"{text.rstrip()}\n\n[tool.pytest.ini_options]\n{line}\n"
    try:
        found = tomllib.loads(after)
        tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    at: Any = found
    for key in ("tool", "pytest", "ini_options"):  # The heading can stand in a text of the file.
        at = at.get(key) if isinstance(at, dict) else None
    if not isinstance(at, dict) or at.get("pythonpath") != ["src"]:
        return None
    return text, after


_HEAD = re.compile(r"^_{3,} (?:ERROR (?:collecting|at \w+ of) )?(.+?) _{3,}$", re.M)
_WHERE = re.compile(r"^(\S+?\.\w+):(\d+):", re.M)
MAX_FAILURES = 7_000
MAX_ONE_FAILURE = 900


def failures_in_short(output: str) -> str:
    """Every failed test of pytest with the line that failed and what was found instead.

    The end of the output showed the last of six failures. Whoever repaired it saw one at a time,
    and said that this was not enough to find the cause. Other tools: the end, as before.
    """
    heads = list(_HEAD.finditer(output))
    if not heads:
        return output[-MAX_SAID:]
    ends = [*(head.start() for head in heads[1:]), len(output)]
    told = []
    for head, end in zip(heads, ends, strict=True):
        body = re.split(r"^=+ .* =+$", output[head.end() : end], maxsplit=1, flags=re.M)[0]
        lines = body.splitlines()
        kept = [line.rstrip() for line in lines if line.startswith((">", "E "))]
        if (caught := body.partition("Captured stderr")[2]).strip():
            # Often the only traceback, if the test has started a program.
            kept += ["It said:", *caught.strip().splitlines()[1:][-4:]]
        places = [f"{name}:{number}" for name, number in _WHERE.findall(body)]
        where = " > ".join(dict.fromkeys(places[-3:]))
        text = "\n".join([f"{head[1]} ({where})" if where else head[1], *kept])
        told.append(text if len(text) <= MAX_ONE_FAILURE else f"{text[:MAX_ONE_FAILURE]} ...")
    last = output.rstrip().splitlines()[-1]
    room, shown = MAX_FAILURES, []
    for text in told:
        if len(text) > room:
            break
        shown.append(text)
        room -= len(text)
    more = f"\n\nand {len(told) - len(shown)} more" if len(shown) < len(told) else ""
    return "\n\n".join(shown) + f"{more}\n\n{last}"


_TESTS = ("unit_tests", "integration_tests")


def checks_for(
    runner: VerificationRunner, root: Path, working_dir: Path, since: str
) -> list[VerificationCommand]:
    """The checks of the project, or for a new one the tests that came with the change.

    Only for the closed copy. What a proposal is checked with, the person sets up. Without this, no
    test ran in an empty folder, although a dozen of them had just been written.
    """
    if found := runner.discover_commands(root):
        return [item for item in found if item.working_dir is None]
    tests = tests_in(working_dir, since)
    if not tests or (python := python_with_pytest(root)) is None:
        return []
    # Only its own. An old test that fails for another reason says nothing about this change.
    names = [f"./{name}" if name.startswith("-") else name for name in sorted(tests)]
    argv = [str(python), "-m", "pytest", "-q", *names]
    return [VerificationCommand(check_type="unit_tests", argv=argv)]


def tests_in(working_dir: Path, since: str) -> list[str]:
    changed = changed_since_commit(working_dir, since)
    return [name for name in changed if re.fullmatch(r"test_.*\.py", PurePosixPath(name).name)]


def python_with_pytest(root: Path) -> Path | None:
    """The Python of the project, else the one of this Mac, if it can run the tests."""
    for program in (str(root / ".venv/bin/python"), str(root / "venv/bin/python"), "python3"):
        python = python_of(program)
        if python is None:
            continue
        # Looked up on the disk. A Python that a project brought along is not started for that.
        # A virtual environment does not see what the Python behind it has.
        home = python.parent.parent
        homes = {home} if (home / "pyvenv.cfg").exists() else {home, python.resolve().parent.parent}
        if any(any(place.glob("lib/python3*/site-packages/pytest")) for place in homes):
            return python
    return None


def try_checks(
    runner: VerificationRunner,
    project: Project,
    working_dir: Path,
    *,
    since: str,
    human_actor: str,
    by: str,
) -> Tried | None:
    """Run the project's own checks on a change before a senior spends credit on it.

    No senior has read this code yet, so it runs like a program: after a yes for exactly this
    version, in the sandbox, in a clone that is thrown away. The checks after the review stay. This
    proves nothing for them. The change is everything after the commit ``since``. ``None`` if
    there is nothing to run.
    """
    root = Path(project.root_path)
    # From the project, not from the copy: a change must not choose what checks it.
    specs = checks_for(runner, root, working_dir, since)
    # One question before the review is enough. Tests find most, and all checks follow after it.
    specs = sorted(specs, key=lambda item: item.check_type not in _TESTS)[:1]
    if not specs or not has_sandbox() or working_dir.resolve() == root.resolve():
        return None
    tried = Tried(checks=True)
    version = version_of(working_dir)
    for spec in specs:
        argv = list(spec.argv or shlex.split(spec.command or ""))
        folder = results_folder(project.id, "checks", create=True)
        for old in folder.glob(".run-*"):  # Of a run that was killed, not of another window.
            with suppress(OSError):
                if time.time() - old.lstat().st_mtime > 3600:
                    _sweep(old)
        clone = folder / f".run-{uuid.uuid4().hex}"
        try:
            _clone(working_dir, clone)
            text = f"{by} The tests of the project can run now, so that no senior looks for faults"
            sys.stdout.write(f"\n{visible(text)} that they find.\n")
            outcome = runner.run_for_proposal(
                None,
                working_dir=working_dir,
                commands=[
                    VerificationCommand(
                        check_type="program",
                        argv=argv,
                        timeout_seconds=spec.timeout_seconds,
                        scopes=[
                            PROGRAM_SCOPE,
                            f"{VERSION_SCOPE}{version}",
                            f"{SINCE_SCOPE}{since}",
                        ],
                        runs_in=str(clone),
                    )
                ],
                interactive_tty=True,
                human_actor=human_actor,
            )
        except OSError:
            return None
        finally:
            _sweep(clone)
        checks = outcome.get("checks")
        check = checks[0] if isinstance(checks, list) and checks else {}
        if not check.get("executed"):
            return Tried(allowed=False, checks=True)
        shown = visible(" ".join(argv))
        if check.get("status") == "PASSED":
            tried.facts.append(f"{shown}: passed")
            tried.passed = tried.passed or "pytest" in shown
            continue
        said = failures_in_short(str(check.get("said") or "").strip())
        its_own = _asks_for_nothing_there(said, working_dir, since)
        closed = its_own is False or (its_own is None and _NOT_THE_CHANGE.search(said))
        tried.passed = False
        if closed or check.get("exit_code") is None:
            # Said, so that nobody takes the silence for a pass, and with the reason.
            tried.facts.append(
                f"{shown}: did not get to an end in the closed copy, which has no network and not "
                f"every package. So it says nothing yet. The end of its output:\n{said[-600:]}"
            )
            continue
        tried.problems.append(f"{shown} failed:\n{said}")
        return tried
    return tried if tried.facts else None


def _sweep(clone: Path) -> None:
    """Remove a clone, also if a program took away the rights to do so."""
    if clone.is_symlink() or not clone.is_dir():
        clone.unlink(missing_ok=True)
        return
    opened = ["/bin/chmod", "-RP", "u+rwx"]  # First, or nothing in a closed folder is reached.
    for fixed in (opened, ["/usr/bin/chflags", "-RP", "nouchg"], opened):
        subprocess.run(  # noqa: S603 - fixed programs, no shell, a folder of AgentOS
            [*fixed, str(clone)], capture_output=True, check=False
        )
    for path, folders, _files in os.walk(clone):
        for name in folders:
            place = Path(path) / name
            if not place.is_symlink():
                with suppress(OSError):
                    place.chmod(0o700)
    shutil.rmtree(clone, ignore_errors=True)


def _cannot_start(working_dir: Path, program: Program) -> str:
    script, python = script_of(program.argv), python_of(program.argv[0])
    path = plain_file(working_dir, script) if script else None
    if path is None or python is None or path.suffix != ".py":
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    own = {item.relative_to(working_dir).as_posix() for item in working_dir.rglob("*.py")}
    lacking = missing_imports(text, python, own)
    if not lacking:
        return ""
    return (
        f"{script} imports {', '.join(lacking)}, which the Python that runs it does not have. Do "
        "it with what is there."
    )


def version_of(working_dir: Path) -> str:
    """The files as they are, whoever saved them. A yes for a program counts for these only."""
    listed = run_git(working_dir, "ls-files", "--cached", "--others", "-z", check=False).stdout
    whole = hashlib.sha256()
    for name in sorted({item for item in listed.split("\0") if item}):
        path = working_dir / name
        if path.is_symlink():
            what = f"link {os.readlink(path)}"
        elif path.is_file():
            what = f"{path.stat().st_mode & 0o111:o} {digest_of(path)}"
        else:
            continue  # Taken away. Once that is saved, Git does not name it any more.
        whole.update(f"{name}\0{what}\0".encode())
    return whole.hexdigest()[:24]


# -- programs ------------------------------------------------------------------------------------


def _run_programs(
    runner: VerificationRunner,
    proposal: IntegrationProposal | None,
    tree: Tree,
    root: Path,
    working_dir: Path,
    folder: Path,
    human_actor: str | None,
    by: str = "",
) -> list[dict[str, Any]]:
    if working_dir.resolve() == root.resolve():
        # The separate copy is gone. In the project itself, a program could spoil the originals.
        return [_not_run(program, "WORKTREE_MISSING") for program in tree.outcome.programs]
    ran: list[dict[str, Any]] = []
    _empty(folder)  # What an older version made is no result of this one.
    version = version_of(working_dir)
    for program in tree.outcome.programs:
        clone = folder.parent / f".run-{folder.name}-{uuid.uuid4().hex}"
        try:
            _clone(working_dir, clone)
            for name in program.needs:
                _bring(root, folder, clone, name)
            for name in program.creates:  # So that its folder is there.
                with inside(clone, name, create=True):
                    pass
            if human_actor is not None:
                shown = build_redacted_preview(program.argv, runner.redactor)
                scope = f"{VERSION_SCOPE}{version}"
                again = runner.approval_service.allows(working_dir, scope, shown)
                _announce(program, by=by, again=again)
            outcome = runner.run_for_proposal(
                proposal,
                working_dir=working_dir,
                commands=[
                    VerificationCommand(
                        check_type="program",
                        argv=program.argv,
                        timeout_seconds=MAX_PROGRAM_SECONDS,
                        # A yes counts for this version of the files only.
                        scopes=[PROGRAM_SCOPE, f"{VERSION_SCOPE}{version}"],
                        runs_in=str(clone),
                    )
                ],
                interactive_tty=human_actor is not None,
                human_actor=human_actor,
            )
            checks = outcome.get("checks")
            ran += checks if isinstance(checks, list) else []
            if not outcome.get("all_passed"):
                break
            for name in program.creates:
                _keep(clone, folder, name)
        except OSError as exc:
            ran.append(_not_run(program, f"COPY_FAILED: {exc}"))
            break
        finally:
            for old in folder.parent.glob(f".run-{folder.name}-*"):
                _sweep(old)
    return ran


def _clone(source: Path, target: Path) -> None:
    """The same files again. On the disk of a Mac that takes no room and hardly any time."""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    done = subprocess.run(  # noqa: S603 - fixed program, no shell, both are folders of AgentOS
        ["/bin/cp", "-cR", str(source), str(target)], capture_output=True, check=False
    )
    if done.returncode != 0:
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target, symlinks=True)


def _not_run(program: Program, why: str) -> dict[str, Any]:
    return {
        "id": None,
        "check_type": "program",
        "command": visible(" ".join(program.argv)),
        "exit_code": None,
        "status": "BLOCKED",
        "executed": False,
        "reason_code": why,
        "duration_seconds": 0.0,
        "approval_id": None,
    }


# -- files in a folder where a foreign program worked ----------------------------------------------


class UnsafePathError(OSError):
    """A program put a link where a folder or file has to be."""


@contextmanager
def inside(root: Path, name: str, *, create: bool = False) -> Iterator[tuple[int, str]]:
    """The folder of ``name`` as an open folder, and the last part of the name.

    Each part is opened without following a link. What is done relative to the open folder then
    stays there, even if a program is still running and puts a link in the way.
    """
    *folders, leaf = PurePosixPath(name).parts or ("..",)
    if not leaf or leaf == ".." or ".." in folders or PurePosixPath(name).is_absolute():
        raise UnsafePathError(name)
    look = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    place = os.open(root.resolve(), look)
    try:
        for part in folders:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o755, dir_fd=place)
            try:
                deeper = os.open(part, look, dir_fd=place)
            except OSError as exc:
                raise UnsafePathError(f"{name}: {part} is no folder of this copy") from exc
            os.close(place)
            place = deeper
        yield place, leaf
    finally:
        os.close(place)


def _empty(folder: Path) -> None:
    for item in folder.iterdir() if folder.is_dir() else ():
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()


def _announce(program: Program, *, by: str, again: bool) -> None:
    made = f" It makes {', '.join(program.creates)}." if program.creates else ""
    reads = f" It reads copies of {', '.join(program.needs)}." if program.needs else ""
    why = f" {program.why.rstrip('.')}." if program.why else ""
    text = f"A program has to run to make the result.{why}{reads}{made}"
    if again:
        text = f"{program} runs again. It is exactly the version that you allowed."
    elif by:
        text += f" {by}"
    sys.stdout.write(f"\n{visible(text)}\n")
    sys.stdout.flush()


def _bring(root: Path, folder: Path, working_dir: Path, name: str) -> None:
    """Copy a file that a program needs, unless the separate copy has it already."""
    with inside(working_dir, name, create=True) as (place, leaf):
        try:
            os.stat(leaf, dir_fd=place, follow_symlinks=False)
            return
        except FileNotFoundError:
            pass
        # An earlier program of the same plan may have made it.
        source = folder / name if (folder / name).is_file() else root / name
        try:
            real = source.resolve(strict=True)
            own = real.is_relative_to(root.resolve()) or real.is_relative_to(folder.resolve())
        except OSError:
            return
        # A link with a harmless name can lead to a private file of the same project.
        base = root if real.is_relative_to(root.resolve()) else folder
        if not own or not real.is_file() or is_sensitive_name(name):
            return
        if is_sensitive_name(real.relative_to(base.resolve()).as_posix()):
            return
        # Copied beside the results first, which no program can reach, and then moved.
        waiting = folder / f".{uuid.uuid4().hex}"
        try:
            _copy(real, waiting)
            os.rename(waiting, leaf, dst_dir_fd=place)
        finally:
            waiting.unlink(missing_ok=True)


def _copy(source: Path, target: Path) -> None:
    """On the disk of a Mac, such a copy takes no time and no room, however large the clip is."""
    done = subprocess.run(  # noqa: S603 - fixed program, no shell, names from ``resolve``
        ["/bin/cp", "-c", str(source), str(target)], capture_output=True, check=False
    )
    if done.returncode != 0:
        shutil.copyfile(source, target)


def _keep(working_dir: Path, folder: Path, name: str) -> None:
    """Take a result out of the copy. A link or a folder with that name is no result."""
    kept = folder / name
    kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    kept.unlink(missing_ok=True)
    taken = folder / f".{uuid.uuid4().hex}"
    with inside(working_dir, name) as (place, leaf):
        try:
            os.rename(leaf, taken, src_dir_fd=place)
        except FileNotFoundError:
            return
    # Looked at where no program can change it any more.
    facts = taken.lstat()
    if stat.S_ISDIR(facts.st_mode):
        shutil.rmtree(taken)
        return
    if stat.S_ISREG(facts.st_mode) and facts.st_size <= MAX_RESULT_BYTES:
        # Hidden marks can choose the app that opens a file, or turn it into a pointer elsewhere.
        clean = subprocess.run(  # noqa: S603 - fixed program, no shell, a file of AgentOS
            ["/usr/bin/xattr", "-c", str(taken)], capture_output=True, check=False
        )
        if clean.returncode == 0:
            _copy(taken, kept)  # A program that still runs may have the taken one open.
            kept.chmod(0o644)
    taken.unlink()


# -- the result of it all ------------------------------------------------------------------------


def _made_nothing(tree: Tree, read: Any) -> list[Finding]:
    """What a program was to make has to be there and to open, also if no condition says so."""
    from app.orchestration.outcome import Condition

    made = dict.fromkeys(name for item in tree.outcome.programs for name in item.creates)
    rules = {
        name: "opens" if PurePosixPath(name).suffix.lower() in READABLE else "exists"
        for name in made
    }
    known = {(item.file, item.rule) for item in tree.outcome.conditions}
    return measure(
        [
            Condition(file=name, rule=rule)
            for name, rule in rules.items()
            if (name, rule) not in known
        ],
        read,
    )


def _record(
    db: Session, proposal: IntegrationProposal, finding: Finding, working_dir: Path
) -> dict[str, Any]:
    status = {True: "PASSED", False: "FAILED", None: "NOT_MEASURED"}[finding.met]
    row = IntegrationCheck(
        proposal_id=proposal.id,
        check_type="condition",
        command=str(finding.condition),
        working_dir=str(working_dir),
        exit_code=0 if finding.met else 1,
        status=status,
        duration_seconds=0.0,
        stdout=finding.found,
        stderr="",
        executed_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return {
        "id": row.id,
        "check_type": "condition",
        "command": row.command,
        "exit_code": row.exit_code,
        "status": status,
        "executed": finding.met is not None,
        "reason_code": None,
        "found": finding.found,
        "duration_seconds": 0.0,
        "approval_id": None,
    }


# Files that say something to a reader and do nothing by themselves.
_FOR_READERS = frozenset(".md .txt .rst .csv .tsv .srt .vtt .json".split()) | MEDIA_SUFFIXES


_PAGES = frozenset(".html .htm .svg .css".split())


def _only_says_something(root: Path, name: str) -> bool:
    """Whether a file only shows something: no program, and nothing it fetches from outside."""
    kind = PurePosixPath(name).suffix.lower()
    if steers(name):
        return False
    if kind not in _PAGES:
        return kind in _FOR_READERS
    path = plain_file(root, name)
    try:
        text = path.read_text(encoding="utf-8") if path is not None else None
    except (OSError, UnicodeDecodeError):
        return False
    if text is None:
        return False
    return style_is_quiet(text) if kind == ".css" else page_is_quiet(text)


def _not_covered(
    tree: Tree,
    ran: list[dict[str, Any]],
    findings: list[Finding],
    changed: list[str],
    working_dir: Path,
) -> list[str]:
    """Changed files about which nothing was found out, so that nobody calls them checked."""
    measured = {
        item.condition.file
        for item in findings
        if item.met is not None and item.condition.rule != "exists"
    }
    started: set[str] = set()
    if ran and all(check["status"] == "PASSED" for check in ran):
        # A program proves its own script, if it made something. It says nothing about others.
        for program in tree.outcome.programs:
            script = script_of(program.argv)
            if program.creates and script in changed:
                started.add(script)
    proven = _with_imports(started, set(changed), working_dir)
    open_files = []
    for name in changed:
        plain = _only_says_something(working_dir, name)
        if name not in proven and not (plain and name in measured):
            open_files.append(name)
    return open_files


_CACHES = frozenset("__pycache__ .pytest_cache .ruff_cache .mypy_cache node_modules .venv".split())


def changed_since_commit(folder: Path, commit: str) -> list[str]:
    """All files of a change, for someone who has to allow that the project's tests run with them.

    Also those that are saved already, that Git was told to ignore, and texts, because tests can
    run what stands in them.
    """
    saved = run_git(folder, "diff", "--name-only", "-z", commit, check=False).stdout
    new = run_git(folder, "ls-files", "--others", "-z", check=False).stdout
    names = sorted({name for name in f"{saved}\0{new}".split("\0") if name})
    return [
        name
        for name in names
        if _CACHES.isdisjoint(PurePosixPath(name).parts)
        and PurePosixPath(name).suffix.lower() not in MEDIA_SUFFIXES
        and plain_file(folder, name) is not None
    ]


def tracks_secrets(folder: Path) -> bool:
    """Whether a program in a clone of this folder could read a file that no model may see."""
    listed = run_git(folder, "ls-files", "-z", check=False).stdout.split("\0")
    return any(is_sensitive_name(name) for name in listed if name)


def shown_with(folder: Path, script: str) -> list[str]:
    """A script and the modules of the same folder that it imports, for someone who looks at it."""
    modules = {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*.py")
        if not any(part.startswith(".") for part in path.relative_to(folder).parts)
    }
    return [script, *sorted(_with_imports({script}, modules, folder) - {script})]


def _with_imports(scripts: set[str], changed: set[str], working_dir: Path) -> set[str]:
    """The scripts, and the changed modules that they import and so have used."""
    known, todo = set(scripts), list(scripts)
    while todo:
        name = todo.pop()
        path = plain_file(working_dir, name)
        if path is None or path.suffix != ".py":
            continue
        try:
            parsed = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, SyntaxError):
            continue
        for node in parsed.body:  # Only what surely runs, not what a function may import.
            names = [item.name for item in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            for module in names:
                file = PurePosixPath(name).parent / f"{module.replace('.', '/')}.py"
                if (found := file.as_posix()) in changed and found not in known:
                    known.add(found)
                    todo.append(found)
    return known


def _together(
    own: dict[str, object],
    ran: list[dict[str, Any]],
    findings: list[Finding],
    rows: list[dict[str, Any]],
    open_files: list[str],
    *,
    taken_away: bool = False,
) -> dict[str, object]:
    """One verdict. Nothing is called checked that nobody measured."""
    configured = own.get("status") != "NOT_CONFIGURED"
    ran_well = all(check["status"] == "PASSED" for check in ran)
    unmet = [str(item) for item in findings if item.met is False]
    if taken_away:
        unmet.append("The change takes away the checks that this project has set up")
    unknown = [str(item) for item in findings if item.met is None]
    if not configured:
        # The project's own checks speak for the whole change. Without them each file counts.
        unknown += [f"{name}: nothing was measured about it" for name in open_files]
    says_something = bool(ran) or any(item.condition.rule != "exists" for item in findings)
    own_ok = own.get("all_passed") is True or not configured
    passed = own_ok and ran_well and says_something and not unmet and not unknown
    failed = [*_texts(own, "failed_checks"), *unmet]
    failed += [str(check["command"]) for check in ran if check["status"] != "PASSED"]
    if passed:
        status = "PASSED"
    elif failed:
        waits = not unmet and not _texts(own, "failed_checks")
        status = "SKIPPED" if waits and not any(c.get("executed") for c in ran) else "FAILED"
    else:
        status = "NOT_CONFIGURED"  # Nothing is wrong, but it is not proven either.
    own_checks = own.get("checks")
    codes = [str(c["reason_code"]) for c in ran if c.get("reason_code")]
    if configured:
        codes = [*_texts(own, "reason_codes"), *codes]
    return {
        **own,
        "status": status,
        "all_passed": passed,
        "failed_checks": failed,
        "reason_codes": codes if failed else [],
        "checks": [*(own_checks if isinstance(own_checks, list) else []), *ran, *rows],
        "not_measured": unknown,
    }


def _texts(facts: dict[str, object], key: str) -> list[str]:
    value = facts.get(key)
    return [str(item) for item in value] if isinstance(value, list) else []


# -- after the merge -----------------------------------------------------------------------------


def earlier_results(db: Session, project: Project) -> set[str]:
    """The content, as hashes, of what programs made and AgentOS put into the project before."""
    rows = db.query(IntegrationProposal.verification_json).filter_by(
        project_id=project.id, status=ProposalStatus.MERGED.value
    )
    found: set[str] = set()
    for (facts,) in rows:
        results = (facts or {}).get("results")
        found |= {str(value) for value in results.values()} if isinstance(results, dict) else set()
    return found


def deliver(
    project: Project,
    task: Task,
    results: dict[str, str],
    left: list[str] | None = None,
    own: set[str] | None = None,
) -> list[str]:
    """Put what the programs made into the project. A file that is there is never replaced.

    ``results`` are the files that were measured, with their content as a hash. Nothing else goes.
    ``left`` gets the names of those that could not be put there. ``own`` is the content of results
    that AgentOS delivered before: a file that is still exactly that gives way to its new version.
    """
    folder = results_folder(project.id, task.id)
    root = Path(project.root_path).resolve()
    given = []
    for name, digest in sorted(results.items()):
        made = folder / name
        if not made.is_file() or made.is_symlink() or digest_of(made) != digest:
            continue
        path, number = PurePosixPath(name), 2
        try:
            with inside(root, name, create=True) as (place, leaf):
                there = root / name
                if there.is_file() and _alike(there, made):
                    continue
                aside = f".{uuid.uuid4().hex}"
                gives_way = bool(
                    own and plain_file(root, name) is not None and digest_of(there) in own
                )
                waiting = folder / f".{uuid.uuid4().hex}"
                _copy(made, waiting)
                try:
                    if gives_way:  # The old one still lies with its task.
                        os.rename(leaf, aside, src_dir_fd=place, dst_dir_fd=place)
                    while not _put(waiting, leaf, place):
                        leaf = f"{path.stem} ({number}){path.suffix}"
                        number += 1
                    if gives_way:
                        os.unlink(aside, dir_fd=place)
                except OSError:
                    if gives_way:
                        with suppress(OSError):
                            os.rename(aside, leaf, src_dir_fd=place, dst_dir_fd=place)
                    raise
                finally:
                    waiting.unlink(missing_ok=True)
        except OSError:
            # A folder of the project is a link, or the disk is full. The result stays here.
            if left is not None:
                left.append(name)
            continue
        given.append(path.with_name(leaf).as_posix())
    return given


def _put(source: Path, leaf: str, place: int) -> bool:
    """Give a file its place. ``False`` if the name is taken, however the disk compares names."""
    try:
        os.link(source, leaf, dst_dir_fd=place, follow_symlinks=False)
        return True
    except FileExistsError:
        return False
    except OSError:
        pass  # The project is on another disk, or on one without links.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        target = os.open(leaf, flags, 0o644, dir_fd=place)
    except FileExistsError:
        return False
    try:
        with source.open("rb") as stream, os.fdopen(target, "wb") as copy:
            shutil.copyfileobj(stream, copy)
    except OSError:
        os.unlink(leaf, dir_fd=place)  # Half a file would look like a whole one.
        raise
    return True


# These show what is in them. Everything else is shown in the Finder: pages, tables and documents
# can load something from outside, and what a browser makes of a page nobody here can say for sure.
_OPENED = frozenset(
    ".png .jpg .jpeg .gif .webp .mp4 .mov .m4v .m4a .mp3 .wav .pdf .txt .srt .vtt .md".split()
)
_CLIPS = frozenset(".mp4 .mov .m4v .m4a".split())
_ONLY_SHOWN = (_PAGES - {".css"}) | frozenset(".csv .tsv .xlsx .docx .pptx".split())


def to_look_at(db: Session, change: IntegrationProposal) -> tuple[Path | None, list[str]]:
    """What the programs of a change made and AgentOS measured, with the folder where it lies."""
    task, project = db.get(Task, change.task_id), db.get(Project, change.project_id)
    results = (change.verification_json or {}).get("results")
    if task is None or project is None or not isinstance(results, dict):
        return None, []
    folder = results_folder(project.id, task.id)
    names = []
    for name, digest in sorted(results.items()):
        path = plain_file(folder, str(name))
        if path is not None and digest_of(path) == digest:
            names.append(str(name))
    return folder, names


def pages_of(change: IntegrationProposal, copy: Path) -> list[str]:
    """Pages and tables of the change itself that a person would rather see than read."""
    kinds = (_PAGES - {".css"}) | {".csv", ".tsv"}
    names = [str(name) for name in change.changed_files_json or []]
    return [
        name
        for name in names
        if PurePosixPath(name).suffix.lower() in kinds and plain_file(copy, name) is not None
    ]


def open_for_person(folder: Path, name: str) -> bool:
    """Open a result with the app that this Mac uses for it, or show where it lies.

    Never something that runs, and nothing that could fetch or send something when it is opened.
    """
    path = plain_file(folder, name)
    kind = path.suffix.lower() if path is not None else ""
    if path is None or kind not in _OPENED | _ONLY_SHOWN:
        return False
    opens = kind in _OPENED and not path.stat().st_mode & 0o111
    if opens and kind == ".md":
        opens = markdown_is_quiet(path.read_text(encoding="utf-8", errors="replace"))
    elif opens and kind in _CLIPS:
        opens = not _leads_elsewhere(path)
    argv = ["/usr/bin/open", str(path)] if opens else ["/usr/bin/open", "-R", str(path)]
    done = subprocess.run(  # noqa: S603 - fixed program, no shell, a file that was just checked
        argv, capture_output=True, check=False
    )
    return done.returncode == 0


def _leads_elsewhere(path: Path) -> bool:
    before = b""
    with path.open("rb") as stream:
        while piece := stream.read(8_000_000):
            if points_outside(before + piece):
                return True
            before = piece[-8:]
    return False


def loads_something(folder: Path, names: list[str]) -> list[str]:
    """Pages for which a browser may fetch something. The person has to know that before."""
    return [
        name
        for name in names
        if PurePosixPath(name).suffix.lower() in _PAGES and not _only_says_something(folder, name)
    ]


def about_result(root: Path, name: str) -> str:
    """``cut.mp4 (12.0 seconds, 1280x720, video, sound)``."""
    path = root / name
    facts = read_media(path) if path.suffix.lower() in MEDIA_SUFFIXES else None
    return f"{name} ({facts})" if facts else name


def _alike(one: Path, other: Path) -> bool:
    if one.stat().st_size != other.stat().st_size:
        return False
    return digest_of(one) == digest_of(other)


def digest_of(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

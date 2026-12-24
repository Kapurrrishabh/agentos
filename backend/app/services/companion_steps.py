"""Let one senior turn cover a change together with its tests and docs.

Every separate turn makes a senior agent read the same code again, which is where most of its
limited credit goes. The steps stay separate in the plan, and one is only counted as done if the
turn really produced its files.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy.orm import Session

from app.core.dag_scheduler import oldest_first
from app.core.task_state import complete_through_all_states
from app.database.models import (
    IntegrationProposal,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
)
from app.orchestration.intent import security_signals
from app.orchestration.parts import Part, read_parts
from app.orchestration.tree import plan_before, read_tree, tree_of
from app.security.git import run_git

COVERED_CHECKPOINT = "covers_steps"
_COMPANION_ROLES = frozenset({"test_engineer", "documentation_writer"})
_CODE_SUFFIXES = frozenset(
    ".py .js .jsx .mjs .cjs .ts .tsx .go .rs .rb .java .kt .swift .c .h .cc .cpp .hpp .cs .php "
    ".scala .r .jl .pl .zig .hs .clj .proto .ipynb .tf .hcl .ex .exs "
    ".lua .sh .sql .css .scss .html .vue .svelte .dart .m .mm".split()
)
_DOC_SUFFIXES = frozenset({".md", ".rst", ".adoc"})
_DOC_FILES = re.compile(r"(readme|changelog|changes|news|install|usage|manual|guide)\b", re.I)
_TEST_FOLDERS = frozenset({"test", "tests", "spec", "specs", "__tests__"})
# test_x.py, x_test.go, x.spec.ts, tests.py, XTest.java, XTests.swift, but not latest.py.
_TEST_FILES = re.compile(
    r"(?:^|[._-])(?:[Tt]ests?|[Ss]pecs?)(?:[._-]|$)|[a-z0-9](?:Tests?|Spec)(?:\.|$)|^test[A-Z]"
)


def companion_steps(db: Session, task: Task) -> list[Task]:
    """Return the test and docs steps that wait only for ``task``.

    Security work is left out: its tests are a separate, independent check on purpose.
    """
    if task.role_required in _COMPANION_ROLES or security_signals(
        f"{task.name}\n{task.description}"
    ):
        return []
    rows = db.query(TaskDependency).filter(TaskDependency.depends_on_task_id == task.id).all()
    found: list[Task] = []
    for row in rows:
        step = db.get(Task, row.task_id)
        if step is None or step.role_required not in _COMPANION_ROLES:
            continue
        if step.status not in {TaskStatus.PLANNED.value, TaskStatus.READY.value}:
            continue
        needs = db.query(TaskDependency).filter(TaskDependency.task_id == step.id).all()
        others = [db.get(Task, need.depends_on_task_id) for need in needs]
        if all(
            other is not None
            and (other.id == task.id or other.status == TaskStatus.COMPLETED.value)
            for other in others
        ):
            found.append(step)
    return sorted(found, key=oldest_first)


def _kind(name: str) -> tuple[bool, bool]:
    """Whether a file is a test, and whether it is documentation."""
    path = PurePosixPath(name)
    folders = {part.lower() for part in path.parent.parts}
    is_test = bool(_TEST_FILES.search(path.name) or folders & _TEST_FOLDERS)
    is_doc = (
        path.suffix.lower() in _DOC_SUFFIXES
        or "docs" in folders
        or (path.suffix.lower() in {"", ".txt"} and bool(_DOC_FILES.match(path.name)))
    )
    return is_test, is_doc


def planned_parts(db: Session, task: Task) -> list[Part]:
    """How the senior who planned ``task`` divided it. Nobody else may hand out work."""
    plan = plan_before(db, task)
    if plan is None:
        return []
    tree = read_tree(plan)
    return tree.parts if tree is not None else read_parts(plan)


_UNWISHED = re.compile(
    r"\b(?:not|never|no|leave|without|except|avoid|ignore|keep|untouched|unchanged|cannot)\b|"
    r"n['\u2019]t\b",
    re.I,
)


def may_be_named(name: str) -> bool:
    """Whether a file may be suggested. A special one needs a decision of its own."""
    path = PurePosixPath(name)
    special = path.is_absolute() or any(part.startswith(".") for part in path.parts)
    special = special or name.endswith("/") or re.search(r"[*?\[\]]", name) is not None
    return not special and "," not in name and name.isprintable()


def _wished(text: str) -> str:
    """``text`` without the sentences and lists that say what should stay as it is."""
    sentences = re.split(r"(?<=[.!?;])\s+|\n\s*\n", text)
    return "\n".join(sentence for sentence in sentences if not _UNWISHED.search(sentence))


def _named_files(db: Session, task: Task, listed: list[str], places: list[str]) -> list[str]:
    """Files that the plan or the person names and that ``places`` do not cover yet."""
    if task.role_required in _COMPANION_ROLES:
        return []
    planned = [name for part in planned_parts(db, task) for name in part.files]
    short = {name: PurePosixPath(name).name for name in listed}
    often = Counter(short.values())
    said = _wished(task.description.rpartition("\nObjective:")[2])
    words = set(re.findall(r"[\w./-]*\w", said))
    asked = [n for n in listed if n in words or (short[n] in words and often[short[n]] == 1)]
    if re.search(r"\breadme\b", said, re.I):
        asked += [name for name in listed if re.fullmatch(r"readme(\.\w+)?", name, re.I)][:1] or [
            "README.md"
        ]
    found = []
    for name in [*planned, *asked]:
        if not may_be_named(name):
            continue
        if name in places or name.startswith(tuple(p for p in places if p.endswith("/"))):
            continue
        found.append(name)
    return found


def suggested_scope(db: Session, task: Task, root: Path) -> str:
    """Name the folders of this project that ``task`` and the steps it covers will need."""
    if task.role_required == "maker" and (tree := tree_of(db, task)) is not None:
        # The lead named every file, so nothing else has to be released.
        named = [n for part in tree.parts for n in part.files if may_be_named(n)]
        if named:
            text = ",".join(dict.fromkeys(named))
            return shlex.quote(text) if re.search(r"[^\w./,-]", text) else text
        if tree.parts:
            return ""  # Only special files. The person has to name them.
    try:
        listed = run_git(root, "ls-files", "-z", check=False).stdout.split("\0")
    except (OSError, subprocess.SubprocessError):
        listed = []
    code: Counter[str] = Counter()
    tests: Counter[str] = Counter()
    docs: list[str] = []
    for name in listed:
        # A comma would end the name, and nobody can type a control character.
        if not name or name.startswith(".") or "," in name or not name.isprintable():
            continue
        top = name.split("/", 1)[0] + ("/" if "/" in name else "")
        is_test, is_doc = _kind(name)
        if is_test:
            tests[top] += 1
        elif is_doc:
            if top in {"docs/", "doc/"} or top.lower().startswith("readme"):
                docs.append(top)
        elif PurePosixPath(name).suffix.lower() in _CODE_SUFFIXES:
            code[top] += 1
    wanted = {task.role_required, *(step.role_required for step in companion_steps(db, task))}
    # Tests next to the code need no folder of their own.
    test_places = [top for top, _count in tests.most_common(2)] or ["tests/"]
    places: list[str] = []
    if wanted - _COMPANION_ROLES:
        folders = [top for top, _count in code.most_common() if top.endswith("/")]
        files = [top for top, _count in code.most_common() if not top.endswith("/")]
        places += [*folders[:3], *files[: 3 if folders else 8]] or ["src/"]
    if "test_engineer" in wanted or wanted - _COMPANION_ROLES:
        places += test_places
    if "documentation_writer" in wanted:
        places += sorted(set(docs)) or ["README.md"]
    places += _named_files(db, task, [name for name in listed if name], places)
    text = ",".join(dict.fromkeys(places))
    return shlex.quote(text) if re.search(r"[^\w./,-]", text) else text


def produced(step: Task, changed_files: list[str]) -> bool:
    """Whether ``changed_files`` contain what ``step`` is about."""
    for name in changed_files:
        is_test, is_doc = _kind(name)
        if step.role_required == "test_engineer" and is_test:
            return True
        if step.role_required == "documentation_writer" and is_doc:
            return True
    return False


def record_covered(db: Session, task: Task, steps: list[Task]) -> None:
    if steps:
        payload = {"task_ids": [step.id for step in steps]}
        db.add(
            TaskCheckpoint(
                task_id=task.id, checkpoint_type=COVERED_CHECKPOINT, payload_json=payload
            )
        )
        db.commit()


_OPEN_PROPOSALS = ("READY_FOR_REVIEW", "APPROVED", "PREFLIGHT_FAILED")


def change_under_review(db: Session, step: Task) -> Task | None:
    """The change that waits for a decision and that ``step`` made, or was going to build on.

    A review can then start as soon as the code is there, even if tests or docs are still to come.
    """
    candidates = [step]
    if step.status in {TaskStatus.PLANNED.value, TaskStatus.READY.value}:
        needs = db.query(TaskDependency).filter(TaskDependency.task_id == step.id).all()
        found = [db.get(Task, need.depends_on_task_id) for need in needs]
        candidates = [task for task in found if task is not None]
    for task in candidates:
        if task.status != TaskStatus.VERIFYING.value:
            continue
        latest = (
            db.query(IntegrationProposal)
            .filter(IntegrationProposal.task_id == task.id)
            .order_by(IntegrationProposal.created_at.desc())
            .first()
        )
        if latest is not None and latest.status in _OPEN_PROPOSALS:
            return task
    return None


def covered_ids(db: Session, task: Task) -> list[str]:
    latest = (
        db.query(TaskCheckpoint)
        .filter(
            TaskCheckpoint.task_id == task.id,
            TaskCheckpoint.checkpoint_type == COVERED_CHECKPOINT,
        )
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
    )
    return list((latest.payload_json or {}).get("task_ids", [])) if latest is not None else []


def complete_covered(db: Session, task: Task) -> list[Task]:
    """Complete the steps that were done together with ``task``, once it has been merged."""
    done: list[Task] = []
    for step_id in covered_ids(db, task):
        step = db.get(Task, step_id)
        if step is None or step.status not in {TaskStatus.PLANNED.value, TaskStatus.READY.value}:
            continue
        step.status = complete_through_all_states(step.status)
        step.completed_at = datetime.now(UTC)
        done.append(step)
    if done:
        db.commit()
    return done

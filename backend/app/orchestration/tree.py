"""The plan of a lead for any task: who makes what, what "done" means, what has to run.

A senior writes it once as one JSON object. AgentOS reads it and does the rest: it hands each part
to a free worker, decides how many work at once, measures the conditions and runs the programs.
See ``docs/K_TREE_DESIGN.md``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import Artifact, Task, TaskDependency
from app.orchestration.outcome import (
    MAX_CONDITIONS,
    MAX_PROGRAMS,
    RULES,
    Outcome,
    Program,
    forgotten_times,
    is_code,
    is_media,
    script_of,
    sound_condition,
    sound_program,
    that_fit,
    with_room,
)
from app.orchestration.parts import Part, sound_parts
from app.orchestration.targets import wants_changes, written_files

OUTCOME = "outcome"  # The kind of artifact in which the conditions of a step are kept.
MAX_QUESTIONS = 12
MAX_STAGES = 8

_RULE_NAMES = ", ".join(
    f"{name} ({kind})" if kind != "none" else name for name, (kind, _words) in RULES.items()
)
TREE_REQUEST = (
    "You lead free workers. They are small models that cost nothing, write one text file or a few, "
    "and see nothing but what you give them. Your own words are limited, so decide and divide, and "
    "do not write the result yourself. Files that are there stay as they are unless the person "
    "wants them changed; new ones get new names. First say in a few sentences for the person what "
    "will come out and how. Then end with one JSON object after a line that says TREE:\n"
    'TREE:\n{"parts": [{"title": "", "files": [""], "job": "", "after": [], "drafts": 1}], '
    '"checks": [{"file": "posts/a.md", "rule": "max_words", "value": 120}], '
    '"questions": [{"file": "posts/a.md", "ask": ""}], '
    '"programs": [{"argv": ["<program as listed>", "make.py"], "needs": [], "creates": [], '
    '"why": ""}], '
    '"later": []}\n'
    "- parts: 1 to 6, each a separate job for one worker with files of its own, below about 150 "
    "lines or 900 words. A worker sees the whole request, but not your thoughts: name facts, "
    "names, order and tone that the parts share. after lists titles of parts whose files it must "
    "read first. If each step builds on the one before, make it one part. No part for checking "
    "or running: AgentOS does both. What a program creates is no file of a part. Set drafts to 2 "
    "or 3 "
    "only for one short text where taste matters; you then join the best of them.\n"
    f"- checks: everything the request says that a program can measure. Rules: {_RULE_NAMES}. "
    "Text that is spoken aloud goes outside [brackets], directions inside. A length without 'at "
    "most', such as a 60 second script, is a lower and an upper limit. Every text also needs one "
    "that shows something of its content, such as a name, price or date that it has to contain, "
    "in the spelling of its language. Do not check headings or your own wording: another good "
    "wording would then count as wrong. Do not invent wishes beyond that.\n"
    "- questions: at most 8 that can be answered with yes or no by reading the result, for what "
    "no program can measure. Yes has to be the good answer.\n"
    "- programs: only if something has to run to make the result, such as a table that is "
    "computed or a video that is cut. A worker writes the script, so its file is a file of a part. "
    "Never let a model "
    "calculate or guess what a program can work out, and let no script hold a finding as fixed "
    "text: what stands out has to be worked out from the data as well. Use the standard library "
    "where it is enough; a package that is listed can still fail to start. needs lists files of "
    "the project that it reads, creates the files it makes. At most 10 minutes for each. A program "
    "works on copies: it can make new files, but not move, rename or delete files of the person. "
    "If that is what they want, say so first, and give them a script to run themselves.\n"
    "- later: only if the task is too large for 6 parts. This plan is then the first stage that "
    "is useful by itself, and later names the next ones, each as a request of its own."
)


class Question(BaseModel):
    model_config = ConfigDict(extra="ignore")

    file: str = Field(min_length=1, max_length=300)
    ask: str = Field(min_length=5, max_length=400)


class Tree(BaseModel):
    parts: list[Part] = Field(default_factory=list)
    outcome: Outcome = Field(default_factory=Outcome)
    questions: list[Question] = Field(default_factory=list)
    later: list[str] = Field(default_factory=list)


_BEGIN = re.compile(r"^\W*TREE\W*:", re.M)


def _span(plan: str) -> tuple[dict[str, object], int, int] | None:
    marks = list(_BEGIN.finditer(plan))
    start = plan.find("{", marks[-1].start()) if marks else -1
    if start < 0:
        return None
    try:
        raw, end = json.JSONDecoder(strict=False).raw_decode(plan, start)
    except ValueError:
        return None
    return (raw, marks[-1].start(), end) if isinstance(raw, dict) else None


def _list(raw: dict[str, object], key: str) -> list[object]:
    value = raw.get(key)
    return value if isinstance(value, list) else []


def _workable(raw: list[object], made: set[str]) -> list[dict[str, object]]:
    """The first gate: what a worker can do of the parts, as a program can put it right.

    Leads like to plan a part for checking, which AgentOS does, to give a worker a file that only a
    program can make, or to name a file twice.
    """
    kept: list[dict[str, object]] = []
    owner: dict[str, dict[str, object]] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        files = item.get("files")
        names = [
            str(name).strip()
            for name in (files if isinstance(files, list) else [])
            if str(name).strip() and str(name) not in made and not is_media(str(name))
        ]
        names = list(dict.fromkeys(names))
        first = next((owner[name] for name in names if name in owner), None)
        if first is not None:
            # Two workers with one file would undo each other's work, so one does both.
            first["job"] = f"{first['job']}\n{item.get('job')}"
            first["files"] = list(dict.fromkeys([*first["files"], *names]))  # type: ignore[misc]
            owner |= dict.fromkeys(names, first)
        elif names:
            part = {**item, "files": names, "drafts": min(3, max(1, _whole(item.get("drafts"))))}
            kept.append(part)
            owner |= dict.fromkeys(names, part)
    titles = {str(part.get("title")) for part in kept}
    for part in kept:
        after = part.get("after")
        part["after"] = [
            name
            for name in (after if isinstance(after, list) else [])
            if name in titles and name != part.get("title")
        ]
    return kept


def _whole(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 1


def read_tree(plan: str) -> Tree | None:
    """The tree that a plan names. ``None`` if there is none that can be used.

    Parts are taken all or not at all, because a plan with a hole is no plan. A condition or a
    question that makes no sense is left out.
    """
    span = _span(plan)
    if span is None:
        return None
    raw = span[0]
    conditions = [sound_condition(item) for item in _list(raw, "checks")]
    programs = [sound_program(item) for item in _list(raw, "programs")]
    made = {name for item in programs if item is not None for name in item.creates}
    listed = _with_scripts(_list(raw, "parts"), [item for item in programs if item is not None])
    parts = sound_parts(_workable(listed, made))
    if not parts:
        return None
    questions = []
    for item in _list(raw, "questions"):
        try:
            questions.append(Question.model_validate(item))
        except ValueError:
            continue
    later = [str(item).strip() for item in _list(raw, "later") if isinstance(item, str)]
    return Tree(
        parts=parts,
        outcome=Outcome(
            conditions=with_room([item for item in conditions if item is not None])[
                :MAX_CONDITIONS
            ],
            programs=[item for item in programs if item is not None][:MAX_PROGRAMS],
        ),
        questions=questions[:MAX_QUESTIONS],
        later=[item[:600] for item in later if item][:MAX_STAGES],
    )


def with_free_names(plan: str, there: list[str], request: str) -> tuple[str, dict[str, str]]:
    """The plan with free names for new files, and which names were changed.

    Asked for new posts, a lead called one of them like a post that was there, which would have
    been overwritten. The name changes everywhere in the plan, so that its parts still fit.
    """
    span, tree = _span(plan), read_tree(plan)
    if span is None or tree is None or wants_changes(request):
        return plan, {}
    asked_for = set(written_files(request, there))
    taken = [
        name
        for part in tree.parts
        for name in part.files
        if name in there and name not in asked_for and name not in request
    ]
    used = {*there, *(name for part in tree.parts for name in part.files)}
    new: dict[str, str] = {}
    for name in dict.fromkeys(taken):
        path, number = PurePosixPath(name), 2
        while (free := path.with_name(f"{path.stem}-{number}{path.suffix}").as_posix()) in used:
            number += 1
        new[name] = free
        used.add(free)
    _raw, start, end = span
    text = plan[start:end]
    for name, free in new.items():
        text = re.sub(rf"(?<![\w./-]){re.escape(name)}(?![\w-])", free, text)
    return plan[:start] + text + plan[end:], new


def _with_scripts(parts: list[object], programs: list[Program]) -> list[object]:
    """A part for each script that a program starts and that no part writes.

    A lead sometimes makes the results the parts, and forgets who writes the script for them. What
    it says about those parts is what the script has to do.
    """
    whole = list(parts)
    files_of = [
        [str(name) for name in item.get("files") or []] if isinstance(item, dict) else []
        for item in parts
    ]
    named = {name for files in files_of for name in files}
    for program in programs:
        script = script_of(program.argv)
        if script is None or script in named or not is_code(script):
            continue
        jobs = [
            str(item.get("job") or "")
            for item, files in zip(parts, files_of, strict=True)
            if isinstance(item, dict) and files and set(files) <= set(program.creates)
        ]
        if not jobs:
            continue  # The script may be in the project already.
        about = f"Write the script {script}. {program.why}\nIt makes {', '.join(program.creates)}:"
        whole.append(
            {
                "title": f"Script {script}",
                "files": [script],
                "job": "\n".join([about, *(f"- {job}" for job in jobs)])[:4000],
                "after": [],
                "drafts": 1,
            }
        )
    return whole


def readable_plan(plan: str, wish: str = "") -> str:
    """The plan as a person reads it: no job descriptions and no JSON.

    With ``wish`` it also names what AgentOS measures because the person said it and the plan did
    not. Else a length would be checked that nobody has seen on the screen.
    """
    span, tree = _span(plan), read_tree(plan)
    if tree is not None and wish:
        _add_forgotten(tree, wish)
    if span is None:
        return plan
    _raw, start, end = span
    if tree is None:
        return plan[:start].rstrip() or plan  # It is of no use to anyone.
    before = re.sub(r"\n\W*```\w*\s*$", "", plan[:start].rstrip())
    after = plan[end:].lstrip().removeprefix("```").strip()
    said = [before, "Free models make:\n\n" + "\n".join(_part_line(part) for part in tree.parts)]
    if tree.outcome.conditions:
        lines = "\n".join(f"- {item}" for item in tree.outcome.conditions)
        said.append(f"AgentOS will measure:\n\n{lines}")
    if tree.outcome.programs:
        lines = "\n".join(f"- {item}" for item in tree.outcome.programs)
        said.append(f"These programs have to run. You are asked before each:\n\n{lines}")
    if tree.later:
        lines = "\n".join(f"- {item}" for item in tree.later)
        said.append(f"Later stages:\n\n{lines}")
    return "\n\n".join(text for text in [*said, after] if text)


def _part_line(part: Part) -> str:
    several = f" ({part.drafts} drafts)" if part.drafts > 1 else ""
    return f"- {part.title}: {', '.join(part.files)}{several}"


# -- where the plan of a step is found -----------------------------------------------------------


def plan_before(db: Session, task: Task) -> str | None:
    """What the senior who planned ``task`` wrote. A free model hands out no work."""
    for row in db.query(TaskDependency).filter(TaskDependency.task_id == task.id):
        step = db.get(Task, row.depends_on_task_id)
        if step is None or step.role_required != "senior_architect":
            continue
        plan = (
            db.query(Artifact)
            .filter(Artifact.task_id == step.id, Artifact.artifact_type == "worker_result")
            .order_by(Artifact.created_at.desc())
            .first()
        )
        if plan is None or (plan.metadata_json or {}).get("source") == "free_model_layer":
            continue
        try:
            return Path(plan.file_path or "").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return None


def _add_forgotten(tree: Tree, wish: str) -> None:
    files = [name for part in tree.parts for name in part.files]
    more = forgotten_times(wish, files, tree.outcome.conditions)
    tree.outcome.conditions = [*tree.outcome.conditions, *more]
    settle_lengths(tree)


NOT_MEASURED = "Not measured: "


def settle_lengths(tree: Tree, left: list[tuple[str, str]] | None = None) -> None:
    """Say which lengths are not measured, instead of measuring them at the wrong text.

    It stands in front, for the senior and in the record. No free model is asked about it: it would
    say no to a text of 100 words because of the 40 for a post.
    """
    tree.outcome.conditions, odd = that_fit(tree.outcome.conditions)
    notes = [
        (item.file, f"'{(item.because or str(item))[:200]}' does not fit the other lengths")
        for item in odd
    ]
    notes += [(file, f"'{said[:200]}' is about something else") for file, said in left or []]
    known = {item.ask for item in tree.questions}
    asks = [(file, f"{NOT_MEASURED}{said} in the request") for file, said in dict.fromkeys(notes)]
    fresh = [Question(file=file, ask=ask) for file, ask in asks if ask not in known]
    notes_there = [item for item in tree.questions if item.ask.startswith(NOT_MEASURED)]
    others = [item for item in tree.questions if item not in notes_there]
    tree.questions = [*notes_there, *fresh, *others[:MAX_QUESTIONS]]


def tree_of(db: Session, task: Task) -> Tree | None:
    """The tree for ``task``: from its lead, or what a free model read out of the request."""
    plan = plan_before(db, task)
    if plan is not None and (tree := read_tree(plan)) is not None:
        from app.orchestration.rule_tests import add_rule_tests  # It builds on this module.

        wish = task.description.rpartition("\nObjective:")[2]
        _add_forgotten(tree, wish)
        add_rule_tests(tree, wish)
        return tree
    row = (
        db.query(Artifact)
        .filter(Artifact.task_id == task.id, Artifact.artifact_type == OUTCOME)
        .order_by(Artifact.created_at.desc())
        .first()
    )
    try:
        return Tree.model_validate((row.metadata_json or {}).get("tree")) if row else None
    except ValueError:
        return None

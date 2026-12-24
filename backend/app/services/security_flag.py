"""Let the senior agent that reads the code say when a change turns out to concern security.

Rules on the wording of a request cannot recognise every security problem. The agent that does the
work has read the code anyway, so asking it costs nothing. It can only add a check, never remove
one: a request that is already treated as security work stays that way.
"""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.core.roles import READ_ONLY_ROLES
from app.database.models import Task, TaskDependency, TaskStatus
from app.memory.issues import FINDING_FORMAT
from app.orchestration.intent import names_security, security_signals

QUESTION = (
    "End your answer with exactly one line about security. Write SECURITY: none if this work does "
    "not affect who may see or do something, signing in, secrets, personal data, or input from "
    "outside. If it only takes in data from outside, such as arguments, files or pages, write "
    "SECURITY: INPUT and the reason in a few words. For anything else write SECURITY: ACCESS and "
    "the reason."
)
REVIEW_QUESTION = (
    "End your answer with exactly one line about security. Write SECURITY: none if you found no "
    "security problem. Otherwise write SECURITY: followed by the most serious one."
)
CHECKLIST = (
    f"{FINDING_FORMAT} "
    "Look for security problems too: who may do this, secrets in code or logs, input from outside "
    "that reaches a shell, a query, a file path or a page. Put the most serious finding first."
)
# Agents format this line in many ways: bold, as a heading, in a list, with a dash.
_NAME = r"security(?: (?:note|impact|relevance|considerations?|implications?|concerns?))?"
_FLAG = re.compile(
    rf"^[\s*_`#>.)\d-]*{_NAME}[*_`]*"
    r"(?: ?\([^)\n]{1,30}\))?[*_`]*\s*(?::|-|\u2013|\u2014)[*_`\s]*(?P<why>\S.*)$",
    re.M | re.I,
)
_TELLS_MORE = re.compile(
    r"\b(?:check|admin|login|password|token|permission|key|secret|user|input|access|limit)\w*\b.*"
    r"\b(?:remov|disabl|skip|bypass|expos|dropp|loosen|relax|public|logged|printed)\w*",
    re.I,
)
_HEADING = re.compile(
    rf"^\s*(?:#+\s*|\*\*){_NAME}\s*:?\s*(?:\*\*)?:?\s*\n+\s*"
    r"(?P<why>\S.*)$",
    re.M | re.I,
)
# The whole reason has to say so. "No check stops visitors" is a warning.
_NOTHING = re.compile(
    r"^\W*(?:(?:none|no|n/?a|nothing|not applicable|not relevant|not affected|unaffected)"
    r"(?:\s*[.,;:(\u2013\u2014-](?!.*\b(?:but|except|however|although)\b).*)?|"
    r"(?:no|not any|nothing) (?:(?:security|new|known|relevant|direct|further) ){0,2}"
    r"(?:impact|effects?|relevance|relevant|implications?|concerns?|issues?|risks?)"
    r"(?: (?:on|for|to|about) security)?"
    r"(?:\s*[.,;:(\u2013\u2014-](?!.*\b(?:but|except|however|although)\b).*)?|"
    r"(?:this|the|my|it)?\s*(?:change|work|step|fix|plan|answer)?\s*(?:does not|doesn['\u2019]t|"
    r"has no) (?:affect|touch|concern|change|impact|effect on|impact on)\W*"
    r"(?:\w+\W+){0,2}security\b(?!.*\b(?:but|except|however)\b).*|"
    r"<?(?:why|reason)>?)\W*$",
    re.I,
)


def _reasons(output: str) -> list[str]:
    output = re.sub(r"^([ \t]*)(```|~~~).*?^\1\2", "", output, flags=re.M | re.S)  # quoted code
    found = [*_HEADING.finditer(output), *_FLAG.finditer(output)]
    return [match.group("why").strip() for match in sorted(found, key=lambda m: m.start())]


def answered(output: str) -> bool:
    """Whether the agent said anything about security in the way it was asked to."""
    return bool(_reasons(output))


def without_all_clear(output: str) -> str:
    """Leave out a closing "SECURITY: none". It answers AgentOS, not the person."""
    lines = output.rstrip().split("\n")
    last = _FLAG.match(lines[-1])
    # Only a bare "none". Whatever else the line says is for the person to read.
    bare = last is not None and re.fullmatch(r"\W*(?:none|no|n/?a)\W*", last.group("why"), re.I)
    if not bare or len(lines) == 1:
        return output
    return "\n".join(lines[:-1]).rstrip()


def _real_reasons(output: str) -> list[str]:
    return [
        reason
        for reason in _reasons(output)
        # "None. The admin check was removed" is no all-clear.
        if not _NOTHING.match(reason) or _TELLS_MORE.search(reason.partition(".")[2])
        or security_signals(reason.partition(".")[2])
    ]


def flagged(output: str) -> str | None:
    """Return the reason if the agent says that its work affects security."""
    real = _real_reasons(output)
    if not real:
        return None
    # The more serious one, if there are several.
    why = next((reason for reason in reversed(real) if not _is_input(reason)), real[-1])
    return " ".join(why.split())[:300]


# What a reason that calls itself INPUT must not be about.
_ACCESS = re.compile(
    r"\b(?:who (?:may|can)|access|permissions?|roles?|admin|"
    r"sign(?:s|ing|ed)?[- ]?in|log(?:s|ging)?[- ]?in|"
    r"auth\w*|sessions?|passwords?|passwd|tokens?|secrets?|credentials?|keys?|personal|private|"
    r"privacy|encrypt\w*|decrypt\w*|shell|execut\w*|bypass\w*|disabl\w*|"
    r"pickle\w*|deseriali[sz]\w*|eval|exec)\b",
    re.I,
)


def _is_input(why: str) -> bool:
    # "Untrusted" and "validated" only say again that it is input. A named attack is more.
    return (
        re.match(r"^\W*input\b", why, re.I) is not None
        and _ACCESS.search(why) is None
        and not names_security(why)
    )


def only_input(output: str) -> bool:
    """Whether the agent named nothing but input from outside. Then a review is enough.

    Every program that reads a file does that. What decides about access, sign-in, secrets or
    personal data is different: only a senior writes it. A reason without a kind counts as that.
    """
    return all(_is_input(why) for why in _real_reasons(output))


def keep_for_seniors(db: Session, task: Task) -> None:
    """After a senior named a matter of access, no free model writes in this objective any more."""
    from app.orchestration.contract import contract_of, store_contract
    from app.orchestration.roles import allocate_plane

    steps = [task]
    if task.parent_task_id is not None:
        steps += db.query(Task).filter(
            Task.parent_task_id == task.parent_task_id, Task.id != task.id
        ).all()
    for step in steps:
        # Also a finished step: it is worked on again if its change is sent back.
        if step.role_required in READ_ONLY_ROLES or step.status == TaskStatus.CANCELLED.value:
            continue
        higher = {"risk": "high", "senior_oversight": True, "draft_allowed": False}
        store_contract(db, step, allocate_plane(contract_of(step).model_copy(update=higher)))
    db.commit()


def require_security_review(db: Session, task: Task, why: str) -> Task | None:
    """Make sure an independent security review follows ``task``. Returns the step, if new.

    A code review that has not started becomes the security review, so this costs no extra turn.
    """
    if task.parent_task_id is None:
        return None
    steps = db.query(Task).filter(Task.parent_task_id == task.parent_task_id).all()
    if any(step.role_required == "security_reviewer" for step in steps):
        return None
    if all(step.role_required in READ_ONLY_ROLES for step in steps):
        return None  # Nothing changes, so there is nothing to review.
    waiting = {TaskStatus.PLANNED.value, TaskStatus.READY.value}
    root = db.get(Task, task.parent_task_id)
    objective = root.description if root is not None else task.description
    review = next(
        (s for s in steps if s.role_required == "code_reviewer" and s.status in waiting), None
    )
    if review is None:
        review = Task(
            project_id=task.project_id,
            parent_task_id=task.parent_task_id,
            status=TaskStatus.PLANNED.value,
            acceptance_criteria=[],
            name="",
            description="",
            role_required="",
        )
        db.add(review)
        db.flush()
        changing = [s for s in steps if s.role_required not in READ_ONLY_ROLES and s.id != task.id]
        follows = [task] if task.role_required not in READ_ONLY_ROLES else changing or [task]
        for step in follows:
            db.add(
                TaskDependency(
                    task_id=review.id, depends_on_task_id=step.id, dependency_type="workflow_step"
                )
            )
    prefix = re.match(r"\[([^:\]]+)", task.name)
    review.name = f"[{prefix.group(1) if prefix else 'work'}:security] Independent Security Review"
    review.role_required = "security_reviewer"
    review.description = (
        f"Review the whole change, and above all its security. The agent that did the work said: "
        f"{why}\nObjective: {objective}"
    )
    db.commit()
    return review


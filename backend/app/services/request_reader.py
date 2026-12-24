"""Read out of a small request what its result has to be, without a senior.

A free model names the file and the conditions, each with the words of the person that ask for it.
AgentOS keeps only those whose words are really there and that it can measure.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from sqlalchemy.orm import Session

from app.core.media import MEDIA_SUFFIXES
from app.database.models import Artifact, Project, Task
from app.delegation.quality import extract_json_object
from app.inference.base import InferenceError
from app.inference.router import RoutingMode
from app.inference.schemas.capability import BudgetPolicy, PrivacyPolicy
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.observability.logger import log_event
from app.orchestration.outcome import (
    RULES,
    Outcome,
    asked_for,
    both_sides,
    is_code,
    plain_limits,
    sound_condition,
    word_for_word,
)
from app.orchestration.parts import sound_parts
from app.orchestration.targets import target_file
from app.orchestration.tree import OUTCOME, Question, Tree
from app.security.redaction import SecretRedactor
from app.services.surroundings import project_files

MAX_QUESTIONS = 5
DRAFTS = 2
_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "file": {"type": "string"},
        "checks": {"type": "array", "items": {"type": "object"}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["file", "checks", "questions"],
}
_TASK = (
    "Do not do the request. Say how its result can be judged. file: where the result belongs. If "
    "the request wants a file changed, that file; if it names a new one, that one; otherwise a new "
    "name in the folder where such files lie, that says what it is and is not in files. checks: "
    "only what the request itself demands, each with rule, value, and because: the exact words of "
    "the request that demand it, at least three. Leave checks empty if it demands nothing "
    "measurable. questions: up to 5 yes-or-no questions about what makes this result good, where "
    "yes is good."
)


class RequestReader:
    def __init__(self, db: Session, pool: InferenceWorkerPool, mode: RoutingMode) -> None:
        self.db, self.pool, self.mode = db, pool, mode

    async def read(self, project: Project, look: Task) -> Tree | None:
        """Write the tree of the step that makes the result. It always gets one."""
        make = (
            self.db.query(Task)
            .filter(Task.parent_task_id == look.parent_task_id, Task.role_required == "maker")
            .first()
        )
        if make is None:
            return None
        root, request = Path(project.root_path), look.description.rpartition("\nObjective:")[2]
        said = await self._ask(root, request.strip(), look)
        tree = self._tree(root, request.strip(), said)
        self.db.add(
            Artifact(
                project_id=project.id,
                task_id=make.id,
                artifact_type=OUTCOME,
                file_path="",
                metadata_json={"tree": tree.model_dump(mode="json")},
            )
        )
        self.db.commit()
        return tree

    async def _ask(self, root: Path, request: str, look: Task) -> dict[str, object]:
        packet = {
            "request": SecretRedactor().redact_text(request)[:6000],
            "files": project_files(root)[:60],
            "rules": {name: f"value: {kind}" for name, (kind, _words) in RULES.items()},
            "task": _TASK,
            "reply_with_json_like": {
                "file": "posts/name.md",
                "checks": [{"rule": "max_words", "value": 120, "because": "at most 120 words"}],
                "questions": ["Does the first line make a reader curious?"],
            },
        }
        try:
            reply, _plan = await self.pool.execute_routed(
                requirement=RoutingRequirement(
                    task_id=look.id,
                    task_type="general_reasoning",
                    max_output_tokens=900,
                    think_little=True,
                    privacy=PrivacyPolicy.LOCAL_PREFERRED,
                    budget_policy=BudgetPolicy.FREE_ONLY,
                    mode=self.mode,
                ),
                messages=[
                    ChatMessage(role="system", content="You read requests. Reply with JSON only."),
                    ChatMessage(role="user", content=json.dumps(packet, ensure_ascii=False)),
                ],
                response_format=_SCHEMA,
                request_id=f"read-{look.id[:12]}",
            )
        except (NoEligibleModelError, InferenceError) as exc:
            log_event("request_not_read", component="delegation", fields={"error": str(exc)[:300]})
            return {}
        return extract_json_object(reply.content, existing=reply.structured_output) or {}

    def _tree(self, root: Path, request: str, said: dict[str, object]) -> Tree:
        name = _file_of(root, request, str(said.get("file") or ""))
        checks = said.get("checks")
        found = [
            sound_condition({**item, "file": name})
            for item in (checks if isinstance(checks, list) else [])
            if isinstance(item, dict)
        ]
        demanded = asked_for([item for item in found if item is not None], request)
        known = {item.rule for item in demanded}
        # Read by AgentOS itself, so they count also if no free model is there.
        demanded += [item for item in plain_limits(request, name) if item.rule not in known]
        literal, meant = word_for_word(demanded, request)
        conditions = both_sides(literal)
        questions = said.get("questions")
        asked = [
            Question(file=name, ask=f"Does it say this, in whatever words or language: {value}?")
            for _file, value in meant
        ] + [
            Question(file=name, ask=" ".join(item.split())[:300])
            for item in (questions if isinstance(questions, list) else [])
            if isinstance(item, str) and len(item.strip()) >= 10
        ]
        new = not (root / name).exists()
        part = {"title": "Result", "files": [name], "job": request, "drafts": DRAFTS if new else 1}
        if len(request) < 10:
            part["job"] = f"Do this: {request}"
        return Tree(
            parts=sound_parts([part]),
            outcome=Outcome(conditions=conditions),
            questions=asked[:MAX_QUESTIONS],
        )


def _file_of(root: Path, request: str, proposed: str) -> str:
    """Where the result goes: where the person says, or into a file of its own.

    A file that is there is only written if the person asks to change that one. Otherwise it is
    something to read, and overwriting it would destroy what the result is made from.
    """
    there = project_files(root)
    proposed = proposed.strip()
    if written := target_file(request, there, proposed):
        return written
    path = PurePosixPath(proposed.strip())
    fits = (
        proposed.isprintable()
        and path.suffix.lower() in {".md", ".txt", ".csv", ".json", ".html", ".srt"}
        and not path.is_absolute()
        and not any(part.startswith(".") or part == ".." for part in path.parts)
        and path.suffix.lower() not in MEDIA_SUFFIXES
        and not is_code(proposed)
        and len(proposed) <= 120
    )
    name = path.as_posix() if fits else "result.md"
    number = 2
    while name in there or (root / name).exists():
        # The person did not ask to change that file, so nothing of it is overwritten.
        base = path if fits else PurePosixPath("result.md")
        name = base.with_name(f"{base.stem}-{number}{base.suffix}").as_posix()
        number += 1
    return name

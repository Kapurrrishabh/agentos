"""How the plan of a senior becomes separate jobs for free models.

The architect decides once what the parts are, which files belong to each, and which names they
share. AgentOS then gives every part to a free model of its own, several at the same time, and a
senior reviews what comes together. Planning costs a senior a few hundred tokens for each part;
writing the code itself would cost thousands.
"""

from __future__ import annotations

import json
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MAX_PARTS = 6
PARTS_REQUEST = (
    "Then divide the work among free models. They write the code at the same time, and a senior "
    f"agent reviews it. End the plan with the word PARTS: and a JSON list of 1 to {MAX_PARTS} "
    "parts, like this:\n"
    'PARTS:\n[{"title": "Storage", "files": ["src/app/db.py"], "after": [], "job": "..."}]\n'
    "Name every file that a part writes. No file may belong to two parts, and each part stays "
    "below about 150 lines. The worker sees only its own job, the list of all parts and the files "
    "that exist, so job has to say everything: names and signatures, rules, texts and edge cases, "
    "also of the functions it calls from other parts. after lists the titles of parts whose files "
    "it must read first, as tests do. Tests and docs are parts of their own. A small change is "
    "one part."
)
_BEGIN = re.compile(r"^\W*PARTS\W*:\W*$|^\W*PARTS\s*:", re.M)


class Part(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(min_length=1, max_length=120)
    files: list[str] = Field(min_length=1, max_length=8)
    job: str = Field(min_length=10, max_length=8000)
    after: list[str] = Field(default_factory=list)
    # More than one: several workers write the same short text, and the lead joins the best.
    drafts: int = Field(default=1, ge=1, le=3)


def read_parts(plan: str) -> list[Part]:
    """The parts a plan names, or nothing if they cannot be used as they are."""
    marks = list(_BEGIN.finditer(plan))
    start = plan.find("[", marks[-1].start()) if marks else -1
    if start < 0:
        return []
    try:
        raw, _end = json.JSONDecoder(strict=False).raw_decode(plan, start)
    except ValueError:
        return []
    return sound_parts(raw)


def sound_parts(raw: object) -> list[Part]:
    """All parts, or none: a plan with a hole is no plan."""
    try:
        parts = [Part.model_validate(item) for item in raw]  # type: ignore[attr-defined]
    except (TypeError, ValidationError):
        return []
    files = [name for part in parts for name in part.files]
    titles = [part.title for part in parts]
    if not 1 <= len(parts) <= MAX_PARTS or len(set(titles)) != len(titles):
        return []
    # Two workers that write the same file would undo each other's work.
    return parts if len(set(files)) == len(files) else []


def without_parts(plan: str) -> str:
    """The plan for a person or a reviewer, who needs no job descriptions."""
    marks = list(_BEGIN.finditer(plan))
    return plan[: marks[-1].start()].rstrip() if marks and read_parts(plan) else plan


def with_readable_parts(plan: str) -> str:
    """The whole plan, with the job descriptions for the workers as a short list."""
    parts = read_parts(plan)
    if not parts:
        return plan
    start = list(_BEGIN.finditer(plan))[-1].start()
    _raw, end = json.JSONDecoder(strict=False).raw_decode(plan, plan.find("[", start))
    listed = "\n".join(f"- {part.title}: {', '.join(part.files)}" for part in parts)
    rest = plan[end:].lstrip().removeprefix("```").strip()
    return f"{plan[:start].rstrip()}\n\nParts for free models:\n\n{listed}\n\n{rest}".rstrip()


def in_waves(parts: list[Part]) -> list[list[Part]]:
    """Groups that can be done at the same time. Later ones need the files of earlier ones."""
    known = {part.title for part in parts}
    waves: list[list[Part]] = []
    done: set[str] = set()
    left = list(parts)
    while left:
        ready = [part for part in left if set(part.after) & known <= done]
        ready = ready or left  # They wait for each other, so nobody can wait.
        waves.append(ready)
        done |= {part.title for part in ready}
        left = [part for part in left if part.title not in done]
    return waves

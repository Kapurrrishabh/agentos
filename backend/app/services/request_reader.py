"""Read out of a small request what its result has to be, without a senior.

A free model names the file and the conditions, each with the words of the person that ask for it.
AgentOS keeps only those whose words are really there and that it can measure.
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from sqlalchemy.orm import Session

from app.config import get_settings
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
    Condition,
    Outcome,
    asked_for,
    both_sides,
    is_a_part,
    is_code,
    is_for_each,
    not_about,
    plain_limits,
    sound_condition,
    word_for_word,
)
from app.orchestration.parts import sound_parts
from app.orchestration.targets import listed_texts, target_file
from app.orchestration.tree import OUTCOME, Question, Tree, settle_lengths
from app.security.redaction import SecretRedactor
from app.services.surroundings import may_be_shown, project_files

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
_SCHEMA_WITH_RESULTS: dict[str, object] = {
    "type": "object",
    "properties": {
        **_SCHEMA["properties"],  # type: ignore[dict-item]
        "results": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["file", "checks", "questions", "results"],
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
_RESULTS = (
    " results: name every separate thing that the person gets in the end, in a few words each. "
    "Separate is what is handed over, printed, sent or posted by itself, and also the same text in "
    'another language, for another place or for another time: "a post and a poster", "in English '
    'and in Spanish", "a long and a short version" are two results each. Sections, lists, '
    "questions and details inside one text are one result."
)
# The words of a request count beside what a model reads out of it. One plan too many is cheap.
_JOIN = (
    r"(?:\b(?:and|und|as well as|along with|plus|sowie|then|dann|dazu|also|auch|"
    r"au(?:\u00df|ss)erdem)\b|[&,;])\s*(?:(?:also|auch|and|und)\s+)?"
)
# "And a reply to the complaint": whatever it is, it is something else. A list of all kinds of
# texts never ends.
_ONE_MORE = re.compile(
    rf"{_JOIN}(?:an?|another|two|three|four|five|\d+|eine?n?|zwei|drei|vier|f\u00fcnf)\s+[^\W\d_]",
    re.I,
)
_KIND = (
    r"(?:posts?|articles?|letters?|e-?mails?|invitations?|reminders?|cards?|signs?|labels?|"
    r"captions?|posters?|flyers?|cv|resumes?|bios?|ads?|adverts?|menus?|plans?|speech(?:es)?|"
    r"toasts?|poems?|summar(?:y|ies)|lists?|quiz(?:zes)?|versions?|translations?|scripts?|notes|"
    r"newsletters?|brochures?|programmes?|schedules?|reports?|offers?|invoices?|contracts?|"
    r"forms?|guides?|instructions|rules|recipes?|stor(?:y|ies)|briefe?n?|einladung\w*|absage\w*|"
    r"aush\w+|zettel|schild\w*|karten?|speisekarten?|reden?|gedicht\w*|anzeigen?|listen?|"
    r"pl(?:an|\u00e4ne)|fassung\w*|\u00fcbersetzung\w*|beitr(?:ag|\u00e4ge)|rechnung\w*|anleitung\w*|"
    r"dank|lebenslauf|erinnerung\w*|zusammenfassung\w*)\b"
)
# "And the seating plan". Without an article that says "one more", the kind has to be known.
_THE_OTHER = re.compile(
    rf"{_JOIN}(?:the|our|my|die|der|das|den|unsere?n?|meine?n?)\s+(?:[^\W\d_][\w-]*\s+){{0,2}}?"
    rf"{_KIND}",
    re.I,
)
_LANGUAGE = (
    r"(?:english|german|french|spanish|italian|hindi|portuguese|dutch|polish|turkish|englisch|"
    r"(?:deutsch|franz\u00f6sisch|spanisch|italienisch|polnisch|t\u00fcrkisch)e?)"
)
# "Another to Ben", "one friendly, one strict", "in English and in German", "do the same for".
_TWICE = re.compile(
    rf"{_JOIN}(?:(?:another(?: one)?|one|einen?|eine)\s+(?:to|for|an|f\u00fcr)\b|"
    r"do the same\b|once\b|einmal\b)|"
    rf"\b(?:one|eine[rn]?)\s+\w+,\s*(?:one|eine[rn]?)\s+\w+|"
    rf"\b{_LANGUAGE}\b\s*(?:,|\band\b|\bund\b|&)\s*(?:(?:in|auf|ins)\s+)?{_LANGUAGE}\b|"
    r"\b(?:letters|e-?mails|cards|briefe|karten)\s+(?:to|an)\s+\w+(?:\s*,|\s+and\b|\s+und\b)|"
    r"\b(?:and|und)\s+(?:for|to|f\u00fcr|an)\s+(?:the|our|my|die|den|das|unser\w*|mein\w*)\b|"
    r"\b(?:separately|je(?:weils)?\s+eine?n?|one each)\b|"
    r"\b(?:two|three|four|\d+|zwei|drei|vier)\s+(?:\w+\s+)?"
    r"(?:versions|variants|fassungen|varianten)\b",
    re.I,
)
# What stands behind these belongs to one text: "a post with a title and a list of dates", "a poem
# about the wind and a letter".
_INSIDE = re.compile(
    r"\b(?:with|including|containing|that (?:has|contains)|mit|samt|inklusive|about|\u00fcber|"
    r"between|zwischen)\b[^.!?;:]*$|:[^.!?]*$",
    re.I,
)
# "A post for our menu and our plans" is one post.
_ABOUT = re.compile(r"\b(?:about|on|for|from|\u00fcber|zu|f\u00fcr|aus|von)\b[^.!?;:]*$", re.I)


def _by_words(request: str) -> list[str]:
    """A second result, as far as the words show it."""
    plain = re.sub(r"\([^()]*\)", " ", request)
    for form, one_thing in ((_TWICE, None), (_ONE_MORE, _INSIDE), (_THE_OTHER, _ABOUT)):
        for found in form.finditer(plain):
            before = plain[: found.start()]
            if one_thing is None or one_thing.search(before) is None:
                return [before.strip()[-60:] or plain[:60], found[0].strip(" ,;")[:60]]
    return []


class RequestReader:
    def __init__(self, db: Session, pool: InferenceWorkerPool, mode: RoutingMode) -> None:
        self.db, self.pool, self.mode = db, pool, mode

    async def read(self, project: Project, look: Task) -> list[str]:
        """Write the tree of the step that makes the result. It always gets one.

        Returns what the request wants besides, if the short way cannot make it.
        """
        make = (
            self.db.query(Task)
            .filter(Task.parent_task_id == look.parent_task_id, Task.role_required == "maker")
            .first()
        )
        if make is None:
            return []
        root, request = Path(project.root_path), look.description.rpartition("\nObjective:")[2]
        request = request.strip()
        said = await self._ask(root, request, look)
        listed = _listed(root, request)
        tree = self._tree(root, request, said, listed)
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
        return _more(request, said, listed) if get_settings().several_results else []

    async def _ask(self, root: Path, request: str, look: Task) -> dict[str, object]:
        several = get_settings().several_results
        packet = {
            "request": SecretRedactor().redact_text(request)[:6000],
            "files": [n for n in project_files(root) if may_be_shown(n, request)][:60],
            "rules": {name: f"value: {kind}" for name, (kind, _words) in RULES.items()},
            "task": _TASK + (_RESULTS if several else ""),
            "reply_with_json_like": {
                "file": "posts/name.md",
                "checks": [{"rule": "max_words", "value": 120, "because": "at most 120 words"}],
                "questions": ["Does the first line make a reader curious?"],
                **({"results": ["a post for the launch", "a poster for the door"]} if several
                   else {}),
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
                response_format=_SCHEMA_WITH_RESULTS if several else _SCHEMA,
                request_id=f"read-{look.id[:12]}",
            )
        except (NoEligibleModelError, InferenceError) as exc:
            log_event("request_not_read", component="delegation", fields={"error": str(exc)[:300]})
            return {}
        return extract_json_object(reply.content, existing=reply.structured_output) or {}

    def _tree(
        self, root: Path, request: str, said: dict[str, object], listed: dict[str, str]
    ) -> Tree:
        """One part for the result, or one for each text that the person has listed by name."""
        about = listed or {_file_of(root, request, str(said.get("file") or "")): request}
        conditions: list[Condition] = []
        asked: list[Question] = []
        for name, words in about.items():
            mine, meant = _conditions(name, words, said)
            conditions += mine
            asked += [
                Question(file=name, ask=f"Does it say this, in whatever words or language: {v}?")
                for v in meant
            ]
        for item in _strings(said.get("questions")):
            if len(item.strip()) >= 10 and (which := _which(item, [*about])) is not None:
                asked.append(Question(file=which, ask=" ".join(item.split())[:300]))
        parts: list[dict[str, object]] = [
            {"title": name, "files": [name],
             "job": f"{request}\n\nOthers write the other files. Write only {name} {words}".strip()}
            for name, words in listed.items()
        ]  # fmt: skip
        if not parts:
            [name] = about
            drafts = 1 if (root / name).exists() else DRAFTS
            job = request if len(request) >= 10 else f"Do this: {request}"
            parts = [{"title": "Result", "files": [name], "job": job, "drafts": drafts}]
        tree = Tree(
            parts=sound_parts(parts),
            outcome=Outcome(conditions=conditions),
            questions=asked[:MAX_QUESTIONS],
        )
        left = [(name, said) for name, words in about.items() for said in not_about(words, name)]
        settle_lengths(tree, left)
        return tree


def _conditions(
    name: str, words: str, said: dict[str, object]
) -> tuple[list[Condition], list[str]]:
    """What ``words`` demand of this file, and what only has to be said in some way."""
    checks = said.get("checks")
    found = [
        sound_condition({**item, "file": name})
        for item in (checks if isinstance(checks, list) else [])
        if isinstance(item, dict)
    ]
    demanded = [
        item for item in asked_for([item for item in found if item is not None], words)
        if "_" not in item.rule or item.rule.split("_")[0] not in {"min", "max"}
        or _is_about(words, item)
    ]  # fmt: skip
    known = {item.rule for item in demanded}
    # Read by AgentOS itself, so they count also if no free model is there.
    demanded += [item for item in plain_limits(words, name) if item.rule not in known]
    literal, meant = word_for_word(demanded, words)
    return both_sides(literal), [value for _file, value in meant]


def _is_about(words: str, item: Condition) -> bool:
    """A model reads "each at most 40 words" as a limit of the one file, too.

    Only that is taken from it. Else it has read the whole sentence, and knows better than a rule.
    """
    plain, because = " ".join(words.split()), " ".join(item.because.split())
    at = plain.casefold().find(because.casefold())
    number = re.search(r"\d[^.,;]*$", because)
    begins = re.match(r"\W*(?:each|apiece|je|jeweils)\b", because, re.I)
    return at < 0 or number is None or not (
        begins or is_for_each(plain, at, at + len(because))
        or is_a_part(plain, at + len(because) - len(number[0]))
    )  # fmt: skip


def _listed(root: Path, request: str) -> dict[str, str]:
    """The texts that a request lists by name, as long as none of them is there already."""
    listed = listed_texts(request) if get_settings().several_results else {}
    return {} if any((root / name).exists() for name in listed) else listed


def _more(request: str, said: dict[str, object], listed: dict[str, str]) -> list[str]:
    """The results that a request wants, if they are more than the short way makes.

    A model or the words: either is enough. A model that overlooked the letter made a request for
    two texts a request for one, and nobody noticed.
    """
    results = [" ".join(item.split())[:60] for item in _strings(said.get("results"))]
    results = list(dict.fromkeys(item for item in results if item))
    if listed:
        # The person has named them. Only what fits none of the names is something else.
        stems = [_stem(name) for name in listed]
        others = [r for r in results if not any(stem in _stem(r) for stem in stems)]
        return [*listed, *others] if len(results) > len(listed) and others else []
    return results if len(results) > 1 else _by_words(request)


def _which(question: str, names: list[str]) -> str | None:
    """The one file that a question is about. Asked about the wrong one, the answer is no."""
    if len(names) == 1:
        return names[0]
    about = [n for n in names if re.search(rf"\b{re.escape(_stem(n))}\b", _stem(question))]
    return about[0] if len(about) == 1 else None


def _stem(text: str) -> str:
    """``posts/door-sign.md`` as "door sign"."""
    plain = re.sub(r"\.(?:md|txt|csv)\b", "", text.casefold())
    return re.sub(r"[-_./\s]+", " ", plain.rsplit("/", 1)[-1] if " " not in text else plain).strip()


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _file_of(root: Path, request: str, proposed: str) -> str:
    """Where the result goes: where the person says, or into a file of its own.

    A file that is there is only written if the person asks to change that one. Otherwise it is
    something to read, and overwriting it would destroy what the result is made from.
    """
    there = project_files(root)
    proposed = proposed.strip()
    written = target_file(request, there, proposed)
    # A file that Git leaves out is there all the same, and is something to read.
    if written and (written in there or not (root / written).exists()):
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

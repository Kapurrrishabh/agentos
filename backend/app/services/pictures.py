"""Pictures that the programs of a task made: who may see them, and what is asked about them.

Only free models for which ``may_see`` says yes, never one that shows something of a private file,
and in ASK mode only after a yes. What can show a photo of the person needs a yes in every mode.
What nobody has looked at is said for each file: a record that stays silent about a chart would look
as if somebody had checked it.
"""

from __future__ import annotations

import hashlib
import re
import sys
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy.orm import Session

from app.core.media import MEDIA_SUFFIXES, PHOTO_SUFFIXES
from app.core.pictures import (
    PICTURE_SUFFIXES,
    Picture,
    PictureError,
    own_temporary_folder,
    picture_of,
)
from app.core.switched_off import is_off
from app.database.models import Approval, AuditLog, Task
from app.inference.free_models import may_see
from app.inference.registry import InferenceModelRegistry
from app.inference.router import can_work_now
from app.orchestration.outcome import script_of
from app.orchestration.tree import Tree
from app.security.display import visible
from app.services.outcomes import plain_file, shown_with
from app.services.surroundings import project_files, text_of

SHOW = "show_pictures"  # The kind of approval.
MAX_LOOKED_AT = 3
MAX_FILE_BYTES = 20_000_000  # Before it is cleaned. A larger one is not even read.
_ONLY_HEARD = frozenset(".m4a .mp3 .wav .aac .flac .ogg".split())


def can_be_seen(name: str) -> bool:
    """Whether somebody has to look at this file to know whether it is right."""
    suffix = PurePosixPath(name).suffix.lower()
    return suffix in MEDIA_SUFFIXES - _ONLY_HEARD or suffix in {".svg", ".html", ".htm"}


def read_pictures(folder: Path, names: list[str]) -> tuple[dict[str, Picture], dict[str, str]]:
    """The pictures as a model gets them, and why the others cannot be shown to one."""
    found: dict[str, Picture] = {}
    left: dict[str, str] = {}
    for name in names:
        if PurePosixPath(name).suffix.lower() not in PICTURE_SUFFIXES:
            left[name] = "a free model can only look at PNG and JPEG pictures"
        elif len(found) == MAX_LOOKED_AT:
            left[name] = f"a free model looks at {MAX_LOOKED_AT} pictures of a task"
        else:
            try:
                path = plain_file(folder, name)
                if path is None:
                    left[name] = "it is not there"
                elif path.stat().st_size > MAX_FILE_BYTES:
                    left[name] = "it is too large"
                else:
                    found[name] = picture_of(path.read_bytes())
            except (OSError, PictureError) as exc:
                left[name] = str(exc) if isinstance(exc, PictureError) else "it cannot be read"
    return found, left


# A program that opens pictures or goes through a folder can come across any of them. It can put
# the name together, or read it in a table, so the name alone says too little.
_OPENS = re.compile(
    r"\b(?:r?glob|iglob|listdir|scandir|iterdir|walk|readdir\w*|find|imread|imageio|cv2|PIL|Image|"
    r"ImageOps|skimage|ffmpeg|magick|convert|montage|composite|sips|sharp|jimp|pdf2image|fitz|"
    r"VideoFileClip|ImageClip|moviepy|shutil|copyfile\w*|copy2|copytree|cp|ditto)\b"
)
_ENDING = re.compile(
    rf"[^\s'\"`/=(),]*(?:{'|'.join(map(re.escape, sorted(PHOTO_SUFFIXES)))})\b", re.I
)


def own_pictures(root: Path, tree: Tree) -> list[str]:
    """Pictures of the person that a program of this plan can have used: photos and scans.

    A copy of a photo would else count as something that AgentOS has made. One question too many
    is cheap here.
    """
    made: set[str] = set()
    needed: list[str] = []
    text, unsure = "", False
    for program in tree.outcome.programs:
        # Also if it writes the photo again under the same name.
        needed += [name for name in program.needs if _is_picture(name) and name not in made]
        made |= set(program.creates)
        script = script_of(program.argv)
        unsure = unsure or script is None  # Nobody can read here what it does.
        text += "\n" + " ".join(program.argv)
        for name in shown_with(root, script) if script else []:
            text += "\n" + (text_of(root, name) or "")
    ours = {PurePosixPath(name).name for name in made}
    unsure = unsure or _OPENS.search(text) is not None
    unsure = unsure or any(name not in ours for name in _ENDING.findall(text))
    there = [name for name in project_files(root) if _is_picture(name)] if unsure else []
    return list(dict.fromkeys([*needed, *there]))


def _is_picture(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in PHOTO_SUFFIXES


def who_sees(db: Session) -> list[str]:
    """The providers with an allowed model that has shown that it sees pictures."""
    return sorted(
        {
            model.provider_type
            for model in InferenceModelRegistry(db).list_models()
            if may_see(model.provider_type, model.model_id)
            and model.capabilities.vision is True
            and can_work_now(model)
            and not is_off(db, model.provider_type)
        }
    )


# Names that say it. A hint for the person and no proof: a model has to name the colours itself.
_SOUNDS_SEEING = (
    r"qwen3\.\d+-\d+b",
    r"vision|-vl\b",
    r"pixtral|scout|maverick|mistral-small-3|gemma-[34]",
)


def who_hears(db: Session) -> list[str]:
    """The providers with any allowed model that may be told what stands in a photo."""
    return sorted(
        {
            model.provider_type
            for model in InferenceModelRegistry(db).list_models()
            if may_see(model.provider_type, model.model_id)
            and can_work_now(model)
            and not is_off(db, model.provider_type)
        }
    )


def how_to_see(db: Session) -> str:
    """The command that brings a model which can see, if the list of models holds one."""
    known = [
        model for model in InferenceModelRegistry(db).list_models()
        if may_see(model.provider_type, model.model_id) and model.capabilities.vision is None
        and not is_off(db, model.provider_type)
    ]  # fmt: skip
    # The ones that a person has allowed already go first, then what most likely sees.
    ways = [(ready, name) for ready in (True, False) for name in _SOUNDS_SEEING]
    found = (
        model for ready, name in ways for model in known
        if can_work_now(model) is ready and re.search(name, model.model_id, re.I)
    )  # fmt: skip
    for model in found:
        if can_work_now(model):  # Allowed before AgentOS could ask it.
            return f"agentos models probe {model.model_id} --capability vision"
        return f"agentos models allow {model.provider_type} {model.model_id}"
    return "agentos models allow cloudflare"


def decided(db: Session, task: Task, who: list[str], own: bool) -> bool | None:
    """What the person has said about the pictures of this task. ``None``: they have to be asked.

    A no holds for the task. A yes only for the providers that were named, and for pictures from
    the person's own photos only if the question said that it is about them.
    """
    rows = (
        db.query(Approval)
        .filter(Approval.task_id == task.id, Approval.action_type.startswith(SHOW))
        .all()
    )
    if any(row.approval_status != "approved" for row in rows):
        return False
    for row in rows:
        _kind, providers, about = (row.action_type.split(":") + ["", ""])[:3]
        if set(who) <= set(providers.split("+")) and (not own or about == "own"):
            return True
    return None


def keep_decision(
    db: Session, task: Task, names: list[str], who: list[str], *, own: bool, yes: bool, human: str
) -> None:
    """Written after the answer. An open request could be answered unseen, by a script too."""
    now = datetime.now(UTC)
    db.add(
        Approval(
            task_id=task.id,
            action_type=f"{SHOW}:{'+'.join(who)}:{'own' if own else 'made'}",
            action_description=f"Show {', '.join(names)} to a free model at {' or '.join(who)}",
            approval_status="approved" if yes else "denied",
            risk_classification="high" if own else "medium",
            resolved_by=human,
            requested_at=now,
            resolved_at=now,
        )
    )
    note(db, task, "pictures_may_be_shown" if yes else "pictures_stay_here",
         {"pictures": len(names), "providers": who}, human=human)  # fmt: skip


def note(
    db: Session, task: Task, action: str, facts: dict[str, object], *, human: str | None = None
) -> None:
    db.add(
        AuditLog(
            actor_type="human_cli" if human else "system",
            actor_id=human,
            action=action,
            resource_type="task",
            resource_id=task.id,
            result="success",
            metadata_json=facts,
        )
    )
    db.commit()


def note_sent(db: Session, task: Task, pictures: dict[str, Picture], who: list[str]) -> None:
    """Which picture may have gone where, by its hash. In AUTO_EDIT nobody was asked."""
    hashes = [hashlib.sha256(item.data).hexdigest() for item in pictures.values()]
    note(db, task, "pictures_shown", {"sha256": hashes, "providers": who})


def ask_to_show(shown: dict[str, Picture], who: list[str], own: list[str]) -> bool | None:
    """Ask the person, who can look at the pictures first. ``None`` if nothing was decided."""
    from app.services.outcomes import open_for_person
    from app.tui.menu import Choice, choose, print_question
    from app.tui.prompt import TerminalPromptDriver
    from app.tui.stopping import stop_the_run

    driver = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout)
    if not driver.is_interactive():
        return None
    listed = "\n".join(
        f"  {visible(name)}  ({item.width}x{item.height})" for name, item in shown.items()
    )
    question = (
        f"A free model at {' or '.join(who)} can look at {_these(len(shown))} and say whether "
        f"something is cut off, empty or cannot be read:\n{listed}\n{_about_own(own)}"
        "Free plans may keep what they get. Your answer holds for this task."
    )
    if not driver.can_show_menu():
        return driver.confirm_ask(f"{question}\nShow {'it' if len(shown) == 1 else 'them'}?")
    print_question(question)
    choices = [
        Choice("no", "No, keep them here", key="n"),
        Choice("yes", "Yes, for this task", key="y"),
        Choice("look", "Let me look first", key="l"),
    ]
    with own_temporary_folder("agentos-look-") as place:
        while (answer := choose("May it see them?", choices, on_stop=stop_the_run)) == "look":
            closed = [
                name for number, (name, item) in enumerate(shown.items(), 1)
                if not open_for_person(place, _as_file(place, number, name, item))
            ]  # fmt: skip
            if closed:
                sys.stdout.write(f"  Could not be opened: {visible(', '.join(closed))}\n")
                sys.stdout.flush()
    return None if answer is None else answer == "yes"


def _as_file(folder: Path, number: int, name: str, picture: Picture) -> str:
    """Exactly what would be sent, also for a page, which is a picture only for the model."""
    kind = ".png" if picture.media_type == "image/png" else ".jpg"
    file = f"{number} {PurePosixPath(name).stem[:60]}{kind}"
    with suppress(OSError):  # Then it cannot be opened, and that is said.
        (folder / file).write_bytes(picture.data)
    return file


def _about_own(own: list[str]) -> str:
    if not own:
        return ""
    more = f" and {len(own) - 5} more" if len(own) > 5 else ""
    return (
        f"The program could use pictures of yours: {visible(', '.join(own[:5]))}{more}. So these "
        "can show your own photos or scans.\n"
    )


def _these(count: int) -> str:
    return "this picture" if count == 1 else f"these {count} pictures"

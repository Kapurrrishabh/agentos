"""Sorting a folder at the terminal: show the list, ask, move, and say how to bring it back."""

from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.alone import BusyError
from app.security.display import visible
from app.security.env_policy import INSIDE_AN_AGENT
from app.services import file_moves
from app.services.file_moves import Done, FileMoveError, Plan
from app.tui.commands import UsageError
from app.tui.menu import Choice, choose
from app.tui.prompt import TerminalPromptDriver
from app.workforce.permissions import PermissionGuard

Say = Callable[[str], None]


def _shown(name: str) -> str:
    """One line for one name, whatever stands in it."""
    return visible(name).replace("\n", "\u23ce")


SHOWN_AT_ONCE = 60  # Lines. More only on request, or the question stands far below the list.
USAGE = (
    "sort <folder> [--by kind|month|year] [--only '*.pdf'] [--other], "
    "rename <folder> --to 'Trip {n}' [--only '*.jpg'], "
    "aside <folder> --only '*.dmg' [--days 90], undo [folder]"
)

# "Sort my downloads by month", "can you please tidy up ~/Desktop?", "räum bitte den Schreibtisch
# auf". Nothing else may stand there: "sort the downloads table" is about something in a project.
_KNOWN = {
    "downloads": "Downloads", "download": "Downloads", "desktop": "Desktop",
    "schreibtisch": "Desktop", "documents": "Documents", "dokumente": "Documents",
    "pictures": "Pictures", "bilder": "Pictures",
}  # fmt: skip
_POLITE = re.compile(
    r"\b(?:please|bitte|can you|could you|would you|kannst du|k\u00f6nntest du|for me|"
    r"f\u00fcr mich|mal)\b",
    re.I,
)
_SORTS = (
    r"(?:sort|tidy(?:\s+up)?|clean(?:\s+up)?|organi[sz]e|sortiere?n?|ordne|r\u00e4ume?|"
    r"aufr\u00e4umen)"
)
_WISH = re.compile(
    rf"{_SORTS}\s+(?:up\s+)?(?:the\s+files\s+in\s+)?(?:(?:my|the|meinen?|den|die)\s+)?"
    rf"(?:(?P<known>{'|'.join(_KNOWN)})(?:[ -]?(?:folder|ordner))?|(?P<path>~/\S.*?|/\S.*?))"
    r"(?:\s+(?:auf|up))?(?:\s+(?:by|nach)\s+(?P<by>kind|type|month|year|date|art|monat|jahr))?"
    r"(?:\s+(?:auf|up))?",
    re.I,
)
_BY = {"type": "kind", "art": "kind", "monat": "month", "date": "month", "jahr": "year"}
_SPEAKS_OF_IT = re.compile(rf"\b{_SORTS}\b", re.I)
_A_FOLDER = re.compile(rf"\b(?:my|the|meinen?|den|die)\s+({'|'.join(_KNOWN)})\b", re.I)
_OF_A_PROJECT = re.compile(
    r"\b(?:table|page|column|code|scripts?|function|button|endpoint|program|app|website|test|api|"
    r"tabelle|seite|spalte|programm|funktion|write|build|create|schreib(?:e|en)?|bau(?:e|en)?)\b|\w\.\w",
    re.I,
)
_BACK = re.compile(
    r"undo(?:\s+(?:it|that|this|the (?:sorting|moving|renaming)))?|"
    r"(?:bring|put|get|move)\s+(?:(?:all|my|the|all my|all the)\s+)?"
    r"(?:files|them|everything)\s+back|"
    r"(?:mach\w*\s+(?:das|es)\s+r\u00fcckg\u00e4ngig)|"
    r"(?:hol\w*|bring\w*)\s+(?:meine|die|alle)\s+dateien\s+zur\u00fcck",
    re.I,
)
A_DAY = timedelta(hours=24)


def _plain_wish(line: str) -> str:
    return " ".join(_POLITE.sub(" ", line).split()).strip(" .!?,")


def wants_sorting(line: str, project: Path) -> tuple[str, str, bool] | None:
    """The folder, the order, and whether that is sure, if a line asks to sort a folder.

    If it only speaks of both, the person is asked whether that folder is meant.
    """
    wish = _plain_wish(line)
    found = _WISH.fullmatch(wish)
    if found is None:
        spoken = _A_FOLDER.search(wish)
        if (
            spoken is None or _SPEAKS_OF_IT.search(wish) is None or _OF_A_PROJECT.search(wish)
            or len(wish.split()) > 14 or (project / spoken[1]).exists()
        ):  # fmt: skip
            return None
        return f"~/{_KNOWN[spoken[1].lower()]}", "kind", False
    if found["path"]:
        folder = Path(found["path"]).expanduser()
        # An address in a program, or a folder of a project, where the work is another one.
        if not folder.is_dir() or any((p / ".git").exists() for p in (folder, *folder.parents)):
            return None
    elif (project / found["known"]).exists():
        return None  # The project has a folder with this name, so that one is meant.
    by = (found["by"] or "kind").lower()
    folder_name = f"~/{_KNOWN[found['known'].lower()]}" if found["known"] else found["path"]
    return folder_name, _BY.get(by, by), True


def wants_them_back(db: Session, line: str) -> bool:
    """"Undo", "bring my files back": only shortly after something was moved."""
    if _BACK.fullmatch(_plain_wish(line)) is None:
        return False
    row = file_moves.last_run(db)
    return row is not None and datetime.now(UTC) - row.created_at.replace(tzinfo=UTC) < A_DAY


def run_words(db: Session, words: str, guard: PermissionGuard, say: Say) -> None:
    """What stands behind ``/files``."""
    try:
        parts = shlex.split(words)
    except ValueError:
        parts = words.split()
    what, *rest = parts or [""]
    options = {"--by": "", "--only": "", "--to": "", "--days": ""}
    other = "--other" in rest
    rest = [word for word in rest if word != "--other"]
    place: list[str] = []
    tokens = iter(rest)
    for token in tokens:
        if token in options:
            options[token] = next(tokens, "")
            if not options[token]:
                raise UsageError(f"{token} needs a value.")
        elif token.startswith("--"):
            raise UsageError(f"Unknown option {token}.")
        else:
            place.append(token)
    folder = " ".join(place)
    if what == "undo":
        undo(db, folder, guard, say)
        return
    if what not in {"sort", "rename", "aside"} or not folder:
        raise UsageError(f"Type /files {USAGE}")
    if not options["--days"].isdecimal() and options["--days"]:
        raise UsageError("--days needs a number.")
    move_files(
        db, what, folder, guard, say, by=options["--by"] or "kind", only=options["--only"],
        to=options["--to"], days=int(options["--days"] or 0), other=other,
    )  # fmt: skip


def move_files(
    db: Session, what: str, name: str, guard: PermissionGuard, say: Say, *, by: str = "kind",
    only: str = "", to: str = "", days: int = 0, other: bool = False,
) -> bool:  # fmt: skip
    """Show what would move, ask, and move. Returns whether something was moved."""
    if not file_moves.can_move_here():
        raise FileMoveError("Only macOS can move a file without the risk of replacing one.")
    if os.environ.get(INSIDE_AN_AGENT):  # A hurdle and no wall: an agent with a shell has ``mv``.
        raise FileMoveError("Only a person can move files, not an agent.")
    folder = file_moves.folder_of(name)
    if file_moves.was_stopped(stopped := file_moves.last_run(db, folder)) and stopped is not None:
        say(_about_stopped(stopped))
        return False
    if by not in {"kind", "month", "year"}:
        raise UsageError("--by takes kind, month or year.")
    if what == "rename":
        plan = file_moves.rename_plan(folder, to=to, only=only)
    elif what == "aside":
        plan = file_moves.set_aside_plan(folder, only=only, older_than_days=days)
    else:
        plan = file_moves.sort_plan(folder, by=by, only=only, other=other)  # type: ignore[arg-type]
    if not plan.moves:
        say(f"Nothing to move in {_shown(str(folder))}.")
        _say_left(plan, say)
        return False
    if not _yes_to(plan, guard, say):
        return False
    try:
        done = file_moves.carry_out(db, plan)
    except BusyError:
        raise FileMoveError(_BUSY) from None
    _report(done, "moved", say)
    if done.moved:
        say("To bring all of it back: agentos files undo   (in AgentOS: /files undo)")
    if what == "aside" and done.moved:
        say(f'They lie in "{file_moves.TO_DELETE}". AgentOS deletes nothing: empty it yourself.')
    return done.moved > 0


_BUSY = "Another window is moving files right now. Try again when it is done."


def _yes_to(plan: Plan, guard: PermissionGuard, say: Say) -> bool:
    lines = _lines(plan)
    count = len(plan.moves)
    files = "1 file" if count == 1 else f"{count:,} files"
    say(f"{plan.what} in {_shown(str(plan.folder))}: {files}. Nothing has moved yet.")
    if plan.note:
        say(plan.note)
    driver = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout)
    menu = driver.can_show_menu()
    long = menu and len(lines) > SHOWN_AT_ONCE
    for line in _in_short(plan) if long else lines:
        say(line)
    _say_left(plan, say)
    if not guard.check("file_move", actor_kind="cli", explicit_approval=True).allowed:
        say(f"In {guard.mode.value} mode AgentOS moves nothing. To change that: /permission ASK")
        return False
    if not driver.is_interactive():
        say("Nothing was moved: only a person at a terminal can say yes to this list.")
        return False
    verb = "Rename" if all("/" not in move.target for move in plan.moves) else "Move"
    move = f"{verb} {'it' if count == 1 else f'these {files}'}"
    if not menu:
        yes = driver.confirm_ask(f"{move}?")
    else:
        yes = _choose(
            "Should AgentOS do that?", [Choice("yes", move, weighty=True)], lines if long else [],
            say,
        ) == "yes"  # fmt: skip
    if not yes:
        say("Nothing was moved.")
    return yes


def _choose(question: str, more: list[Choice], unseen: list[str], say: Say) -> str:
    """"no" is always the first choice. With lines that were not shown yet, there is no yes."""
    no = Choice("no", "Not now", key="n")
    if unseen:
        first = [no, Choice("all", f"Show the whole list ({len(unseen):,} lines)", key="l")]
        if choose(question, first) != "all":
            return "no"
        for line in unseen:
            say(line)
    return choose(question, [no, *more]) or "no"


def _lines(plan: Plan) -> list[str]:
    found = []
    for place, names in file_moves.as_list(plan):
        if place:
            found.append(f"  {_shown(place)}/  ({len(names)})")
        found += [f"    {_shown(name)}" for name in names]
    return found


def _in_short(plan: Plan) -> list[str]:
    found = []
    for place, names in file_moves.as_list(plan):
        if place:
            found.append(f"  {_shown(place)}/  ({len(names)})")
        found += [f"    {_shown(name)}" for name in names[:5]]
        if len(names) > 5:
            found.append(f"    … and {len(names) - 5:,} more")
    return found


def _say_left(plan: Plan, say: Say) -> None:
    if plan.folders:
        one = plan.folders == 1
        say("1 folder stays as it is." if one else f"{plan.folders:,} folders stay as they are.")
    if not plan.left:
        return
    say("These stay where they are:")
    for why, count in file_moves.left_out(plan):
        names = [_shown(name) for name, reason in plan.left.items() if reason == why]
        more = f" and {count - 5} more" if count > 5 else ""
        say(f"  {', '.join(names[:5])}{more}: {why}")
    if file_moves.UNKNOWN in plan.left.values():
        say(f'  Unknown kinds go into a folder "{file_moves.OTHER}" if you add --other')


def _report(done: Done, word: str, say: Say) -> None:
    say(f"{done.moved:,} {'file' if done.moved == 1 else 'files'} {word}.")
    for name, why in list(done.skipped.items())[:20]:
        say(f"  Not {word}: {_shown(name)}: {why}")
    if len(done.skipped) > 20:
        say(f"  and {len(done.skipped) - 20} more")
    for name, why in done.kept.items():
        say(f"  The folder {_shown(name)} stays, because {why}.")


def _about_stopped(row: file_moves.Artifact) -> str:
    folder = _shown(str((row.metadata_json or {}).get("folder")))
    return (
        f"Sorting {folder} was stopped in the middle. First decide about that: agentos files undo "
        "brings all of it back, or lets you finish it."
    )


def undo(db: Session, name: str, guard: PermissionGuard, say: Say) -> bool:
    """Bring back what the newest run moved, after a yes. A run that was stopped can be finished."""
    if os.environ.get(INSIDE_AN_AGENT):  # A hurdle and no wall: an agent with a shell has ``mv``.
        raise FileMoveError("Only a person can move files, not an agent.")
    row = file_moves.last_run(db, name.strip())
    if row is None:
        say("There is nothing to bring back.")
        return False
    facts = row.metadata_json or {}
    day = row.created_at.replace(tzinfo=UTC).astimezone()
    what = _shown(f"{facts.get('what')} in {facts.get('folder')}, {day:%d %b %Y %H:%M}")
    driver = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout)
    menu = driver.can_show_menu()
    leave = Choice("leave", "Leave everything where it is now, and forget this run", weighty=True)
    try:
        way = file_moves.way_back(row)
    except FileMoveError as exc:
        say(f"{what}: {exc}")
        if menu and _choose("What should happen?", [leave], [], say) == "leave":
            file_moves.leave_as_it_is(db, row)
            say("Forgotten. Nothing was moved.")
        return False
    say(f"{what}: {len(way.back):,} files can go back to where they were.")
    stopped = file_moves.was_stopped(row)
    if stopped:
        say(f"It was stopped in the middle. {way.not_moved:,} files had not been moved yet.")
    lines = [f"    {_shown(move['target'])} → {_shown(move['source'])}" for move in way.back]
    lines += [f"  Saved anew since then: {_shown(move['target'])}" for move in way.saved_anew]
    lines += [f"  Cannot go back: {_shown(target)}: {why}" for target, why in way.left.items()]
    long = menu and len(lines) > SHOWN_AT_ONCE
    for line in lines[: 10 if long else len(lines)]:
        say(line)
    if long:
        say(f"    … and {len(lines) - 10:,} more")
    if not guard.check("file_move", actor_kind="cli", explicit_approval=True).allowed:
        say(f"In {guard.mode.value} mode AgentOS moves nothing. To change that: /permission ASK")
        return False
    if not driver.is_interactive():
        say("Nothing was moved: only a person at a terminal can say yes.")
        return False
    if menu:
        choices = [Choice("back", "Bring them back", weighty=True)] if way.back else []
        if anew := len(way.saved_anew):
            label = f"Bring them back, with the {anew} that were saved anew"
            choices.append(Choice("all", label, weighty=True))
        if stopped and way.not_moved:
            choices.append(Choice("finish", "Finish the sorting instead", weighty=True))
        answer = _choose("What should happen?", [*choices, leave], lines if long else [], say)
    else:
        answer = "back" if driver.confirm_ask("Bring them back?") else "no"
    try:
        if answer == "finish":
            _report(file_moves.go_on(db, way), "moved", say)
        elif answer in {"back", "all"}:
            _report(file_moves.bring_back(db, way, also_saved_anew=answer == "all"),
                    "brought back", say)  # fmt: skip
            if (row.metadata_json or {}).get("state") == "moved":
                say("The rest can still go back later: agentos files undo")
        elif answer == "leave":
            file_moves.leave_as_it_is(db, row)
            say("Forgotten. Nothing was moved.")
            return False
        else:
            say("Nothing was moved.")
            return False
    except BusyError:
        raise FileMoveError(_BUSY) from None
    return True

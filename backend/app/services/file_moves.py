"""Moving and renaming files in a folder that a person names, and bringing them back.

The rules, in this order: the whole list is shown before anything happens, nothing moves without a
yes for exactly this list, no file is ever replaced, and none is deleted. What is to go lands in a
folder "To delete" that the person empties. Nothing here opens a file: names, dates and sizes are
enough, and a file that lies only in iCloud would be fetched by reading it.

No model takes part, and no name of a file leaves the database of AgentOS.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import re
import stat
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.alone import one_at_a_time
from app.database.models import Artifact, AuditLog
from app.paths import resolve_app_paths
from app.security.display import visible
from app.services.project_service import ensure_project

MOVES = "file_moves"  # The kind of record.
_OPEN = frozenset({"moving", "moved"})  # A run in this state can still be brought back.
TO_DELETE = "To delete"
MAX_FILES = 5_000
MAX_NAME_BYTES = 240  # The system takes 255. A number may have to be added.

KINDS: dict[str, frozenset[str]] = {
    name: frozenset(suffixes.split())
    for name, suffixes in {
        "Pictures": ".png .jpg .jpeg .heic .gif .webp .tiff .tif .bmp .svg .psd .raw .cr2 .cr3 .nef"
        " .arw .dng .avif",
        "Videos": ".mp4 .mov .m4v .mkv .avi .webm .mpg .mpeg",
        "Music and sound": ".mp3 .wav .m4a .aac .flac .ogg .aiff .aif .opus",
        "Documents": ".pdf .doc .docx .odt .pages .txt .md .rtf .epub .ics .vcf",
        "Tables": ".xls .xlsx .csv .tsv .numbers .ods",
        "Slides": ".ppt .pptx .key .odp",
        "Archives": ".zip .tar .gz .tgz .bz2 .xz .7z .rar",
        "Installers": ".dmg .pkg .iso .exe .msi",
        "Web pages and code": ".html .htm .css .js .ts .json .xml .yaml .yml .py .sh .sql .ipynb",
        "Fonts": ".ttf .otf .woff .woff2",
    }.items()
}
OTHER, UNKNOWN = "Other", "AgentOS does not know this kind"
# Slides of Keynote are large. A small one with this ending is a key that opens something.
_UNCLEAR = frozenset({".key"})
_UNFINISHED = frozenset(".crdownload .download .part .partial .opdownload .tmp .aria2".split())
# These say something about another file with the same name, so they go where it goes.
_LIVE = frozenset(".heic .heif .jpg .jpeg".split())
_BESIDE = frozenset(".srt .vtt .sub .lrc .xmp .aae .cue".split())
_LOCKED = stat.UF_IMMUTABLE | stat.UF_APPEND | stat.SF_IMMUTABLE | stat.SF_APPEND
_SYSTEM_FOLDERS = frozenset(
    "System Applications Library bin sbin usr etc opt private cores dev".split()
)


class FileMoveError(RuntimeError):
    """Why nothing was moved, in words for a person. A name in it cannot begin a new line."""

    def __init__(self, message: str) -> None:
        super().__init__(visible(message).replace("\n", "\u23ce"))


@dataclass(frozen=True)
class Move:
    """One file. What it was when the list was made is how it is known again."""

    source: str
    target: str  # Below the same folder: "Pictures/a.png", or "Holiday 01.jpg".
    inode: int
    size: int
    changed: int  # In billionths of a second, as the system gives it.


@dataclass
class Plan:
    folder: Path
    what: str
    moves: list[Move] = field(default_factory=list)
    left: dict[str, str] = field(default_factory=dict)  # Not moved, and why.
    device: int = 0
    inode: int = 0
    folders: int = 0  # Folders in it. They stay as they are.
    note: str = ""


@dataclass
class Done:
    moved: int = 0
    kept: dict[str, str] = field(default_factory=dict)  # Folders of ours that stay, and why.
    skipped: dict[str, str] = field(default_factory=dict)
    run: str = ""


# -- which folder ---------------------------------------------------------------------------------


def folder_of(name: str) -> Path:
    """The folder that a person means, if AgentOS may sort it at all."""
    try:
        path = Path(name.strip()).expanduser()
        path = path if path.is_absolute() else Path.cwd() / path
        folder, home = path.resolve(strict=True), Path.home().resolve()
    except (OSError, RuntimeError):
        raise FileMoveError(f"There is no folder {name.strip()}.") from None
    if not folder.is_dir():
        raise FileMoveError(f"{folder} is not a folder.")
    # As the disk writes it. "~/library" is the same folder as "~/Library", and no rule knew it.
    with _opened(folder) as handle:
        folder = _real_path(handle)
    home = _as_on_disk(home)
    if reason := _why_not(folder, home):
        raise FileMoveError(f"AgentOS does not sort {folder}: {reason}.")
    return folder


def _real_path(handle: int) -> Path:
    said = fcntl.fcntl(handle, fcntl.F_GETPATH, bytes(1024))
    return Path(os.fsdecode(said.split(b"\0", 1)[0]))


def _as_on_disk(folder: Path) -> Path:
    try:
        with _opened(folder) as handle:
            return _real_path(handle)
    except FileMoveError:
        return folder.resolve()


def _why_not(folder: Path, home: Path) -> str:
    if folder == home or home.is_relative_to(folder):
        return "it holds everything that belongs to you. Name a folder in it"
    if folder.is_relative_to(home / "Library"):
        return "programs keep their data there"
    if len(folder.parts) > 1 and folder.parts[1] in _SYSTEM_FOLDERS and (
        not folder.is_relative_to(home) and not _is_temporary(folder)
    ):
        return "it belongs to macOS or to programs"
    if os.path.ismount(folder):
        return "it is a whole disk. Name a folder on it"
    own = _as_on_disk(resolve_app_paths().data_dir.expanduser())
    if folder.is_relative_to(own) or own.is_relative_to(folder):
        return "AgentOS keeps its own data there"
    for item in (folder, *folder.parents):
        if item == home:  # Some people keep their settings in Git, there. That is no project.
            break
        if (item / ".git").exists():
            return "it belongs to a Git project, and moving files there can break it"
    inside = folder.relative_to(home).parts if folder.is_relative_to(home) else folder.parts[1:]
    if any(part.startswith(".") for part in inside):
        return "it is hidden, so a program keeps its data there"
    if any(_is_package(part) for part in inside):
        return "it is a file of a program that only looks like a folder"
    if folder.lstat().st_uid != os.getuid():
        return "it belongs to somebody else"
    return ""


def _is_temporary(folder: Path) -> bool:
    return any(folder.is_relative_to(place) for place in ("/private/var/folders", "/private/tmp"))


def _is_package(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in {
        ".app", ".photoslibrary", ".musiclibrary", ".tvlibrary", ".imovielibrary", ".bundle",
        ".fcpbundle", ".logicx", ".band", ".xcodeproj", ".framework", ".rtfd", ".pages", ".key",
        ".numbers", ".sparsebundle", ".lrlibrary", ".lrdata",
    }  # fmt: skip


# -- making the list ------------------------------------------------------------------------------


@contextmanager
def _opened(folder: Path) -> Iterator[int]:
    try:
        handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except PermissionError:
        raise FileMoveError(
            f"macOS does not let this terminal see {folder}. Allow it in System Settings > Privacy "
            "& Security > Files and Folders."
        ) from None
    except OSError as exc:
        raise FileMoveError(f"{folder} cannot be opened: {exc.strerror}.") from None
    try:
        yield handle
    finally:
        os.close(handle)


def _plain(name: str) -> str:
    """How this Mac compares names: without capitals, and with one way to write an accent."""
    return unicodedata.normalize("NFD", name).casefold()


def _files_in(plan: Plan) -> tuple[dict[str, os.stat_result], set[str]]:
    """The files directly in the folder that may be moved, and all names that are taken."""
    found: dict[str, os.stat_result] = {}
    with _opened(plan.folder) as handle:
        if _real_path(handle) != plan.folder:
            raise FileMoveError(f"{plan.folder} is another folder now, so nothing was moved.")
        place = os.fstat(handle)
        plan.device, plan.inode = place.st_dev, place.st_ino
        names = sorted(os.listdir(handle))
        for name in names:
            try:
                facts = os.stat(name, dir_fd=handle, follow_symlinks=False)
            except OSError:
                continue  # It went away a moment ago.
            if name.startswith("."):
                continue
            if stat.S_ISDIR(facts.st_mode):
                plan.folders += 1
                continue
            if why := _stays(name, facts, set(names), place.st_dev):
                plan.left[name] = why
            else:
                found[name] = facts
    if len(found) > MAX_FILES:
        raise FileMoveError(
            f"There are {len(found):,} files in {plan.folder}. AgentOS moves up to {MAX_FILES:,} "
            "at once, because you have to be able to read the list. Choose some with --only."
        )
    return found, {_plain(name) for name in names}


def _stays(name: str, facts: os.stat_result, names: set[str], device: int) -> str:
    """Why this file is left alone, or nothing."""
    path = PurePosixPath(name)
    if stat.S_ISLNK(facts.st_mode):
        return "it is a link"
    if not stat.S_ISREG(facts.st_mode):
        return "it is no ordinary file"
    if facts.st_dev != device:
        return "it lies on another disk"
    if facts.st_flags & _LOCKED:
        return "it is locked"
    if facts.st_uid != os.getuid():
        return "it belongs to somebody else"
    if path.suffix.lower() in _UNFINISHED:
        return "its download is not finished"
    if name.startswith("~$") or f"~${name}" in names or f"~${name[2:]}" in names:
        return "it is open in another program"
    if path.suffix.lower() in {".html", ".htm"} and any(
        f"{path.stem}{end}" in names for end in ("_files", "-Dateien", ".fld")
    ):
        return "the folder beside it belongs to it"
    return ""


def sort_plan(
    folder: Path, *, by: Literal["kind", "month", "year"] = "kind", only: str = "",
    other: bool = False,
) -> Plan:  # fmt: skip
    """Where each file directly in ``folder`` would go. Nothing happens yet."""
    plan = Plan(folder, f"Sort by {by}")
    if by != "kind":
        plan.note = f"The {by} is that of the day when a file was changed last."
    found, _taken = _files_in(plan)
    mine = _only(found, only)
    places = {name: _place(name, found[name], by) for name in mine}
    for name in mine:
        path = PurePosixPath(name)
        ending = path.suffix.lower()
        if ending in _BESIDE or (ending == ".mov" and by == "kind"):
            others = [n for n in mine if PurePosixPath(n).stem == path.stem and n != name]
            if ending == ".mov":  # The moving part of a Live Photo stays with the photo.
                others = [n for n in others if PurePosixPath(n).suffix.lower() in _LIVE]
            with_it = next((n for n in others if places[n]), None)
            places[name] = places[with_it] if with_it else places[name]
    for name in [name for name, place in places.items() if not place]:
        if PurePosixPath(name).suffix.lower() in _UNCLEAR:
            plan.left[name] = "it can be a secret key"
        elif other:
            places[name] = OTHER
        else:
            plan.left[name] = UNKNOWN
    wanted = [(name, place) for name, place in places.items() if place]
    _into_folders(plan, found, wanted)
    return plan


def _place(name: str, facts: os.stat_result, by: str) -> str:
    if by == "kind":
        suffix = PurePosixPath(name).suffix.lower()
        if suffix in _UNCLEAR and facts.st_size < 100_000:
            return ""
        if suffix == ".ts" and facts.st_size > 5_000_000:
            return "Videos"  # A recording. Nobody writes a program that long.
        return next((kind for kind, suffixes in KINDS.items() if suffix in suffixes), "")
    day = datetime.fromtimestamp(facts.st_mtime)
    return f"{day:%Y-%m}" if by == "month" else f"{day:%Y}"


def set_aside_plan(folder: Path, *, only: str, older_than_days: int = 0) -> Plan:
    """What would go into "To delete". The person empties that folder, AgentOS never does."""
    if not only.strip():
        raise FileMoveError('Say which files, for example --only "*.dmg".')
    plan = Plan(folder, f'Put into "{TO_DELETE}"')
    found, _taken = _files_in(plan)
    before = datetime.now().timestamp() - older_than_days * 86_400
    names = [n for n in _only(found, only) if not older_than_days or found[n].st_mtime < before]
    _into_folders(plan, found, [(name, TO_DELETE) for name in names])
    return plan


def _only(found: dict[str, os.stat_result], pattern: str) -> list[str]:
    patterns = [part.strip().casefold() for part in pattern.split(",") if part.strip()]
    return [
        name for name in found
        if not patterns or any(fnmatch(name.casefold(), part) for part in patterns)
    ]  # fmt: skip


def _into_folders(
    plan: Plan, found: dict[str, os.stat_result], wanted: list[tuple[str, str]]
) -> None:
    """Fill in the moves. A name that is taken there gets a number, so that nothing is replaced."""
    taken: dict[str, set[str]] = {}
    for name, place in wanted:
        if place not in taken:
            why, there = _look_into(plan.folder / place, plan.device)
            if why:
                raise FileMoveError(f"{plan.folder / place} {why}, so nothing can go there.")
            taken[place] = there
        target = _free_name(name, taken[place])
        taken[place].add(_plain(target))
        plan.moves.append(_move(name, f"{place}/{target}", found[name]))


def _look_into(place: Path, device: int) -> tuple[str, set[str]]:
    try:
        facts = place.lstat()
    except FileNotFoundError:
        return "", set()
    if not stat.S_ISDIR(facts.st_mode):
        return "is a file or a link", set()
    if facts.st_dev != device:
        return "lies on another disk", set()
    try:
        return "", {_plain(name) for name in os.listdir(place)}
    except OSError:
        return "cannot be read", set()


def _free_name(name: str, taken: set[str]) -> str:
    if _plain(name) not in taken:
        return name
    path = PurePosixPath(name)
    for number in range(2, MAX_FILES + 2):
        if _plain(other := f"{path.stem} {number}{path.suffix}") not in taken:
            return other
    raise FileMoveError(f"There are too many files called {name}.")


def _move(name: str, target: str, facts: os.stat_result) -> Move:
    return Move(name, target, facts.st_ino, facts.st_size, facts.st_mtime_ns)


def rename_plan(folder: Path, *, to: str, only: str = "") -> Plan:
    """New names in the same folder. The ending of a file never changes.

    ``to`` can hold {n} for a number, {date} for the day of the file and {name} for the old name.
    """
    plan = Plan(folder, f'Rename to "{to}"')
    if set(re.findall(r"\{(\w*)\}", to)) - {"n", "date", "name"} or not to.strip():
        raise FileMoveError("The new name can hold {n}, {date} and {name}, and nothing else in {}.")
    if any(ord(sign) < 32 or sign in "/:" for sign in to) or to.lstrip().startswith("."):
        raise FileMoveError("A new name cannot hold / or :, or begin with a dot.")
    found, taken = _files_in(plan)
    mine = sorted(_only(found, only), key=lambda name: (found[name].st_mtime_ns, name))
    if len(mine) > 1 and "{n}" not in to and "{name}" not in to:
        raise FileMoveError("Several files need different names. Put {n} into the new name.")
    # What belongs together keeps the same number: a film and its words, a photo and its clip.
    numbers: dict[str, int] = {}
    for name in mine:
        numbers.setdefault(PurePosixPath(name).stem.casefold(), len(numbers) + 1)
    width = max(2, len(str(len(numbers))))
    wanted: dict[str, str] = {}
    for name in mine:
        path, facts = PurePosixPath(name), found[name]
        number = f"{numbers[path.stem.casefold()]:0{width}}"
        stem = to.strip().replace("{n}", number).replace("{name}", path.stem)
        stem = stem.replace("{date}", f"{datetime.fromtimestamp(facts.st_mtime):%Y-%m-%d}")
        wanted[name] = f"{stem}{path.suffix}"
        if len(os.fsencode(wanted[name])) > MAX_NAME_BYTES:
            raise FileMoveError(f"The new name for {name} is too long.")
        if wanted[name] == name:
            plan.left[name] = "it is called that already"
            del wanted[name]
    _one_after_the_other(plan, found, taken, wanted)
    return plan


def _one_after_the_other(
    plan: Plan, found: dict[str, os.stat_result], taken: set[str], wanted: dict[str, str]
) -> None:
    """In an order in which each new name is free: "Trip 02" gets away before "Trip 01" comes."""
    while wanted:
        free = [
            name for name, target in wanted.items()
            if _plain(target) not in taken or _plain(target) == _plain(name)
        ]  # fmt: skip
        if not free:  # They want each other's names, or somebody else has the name.
            name = next(iter(wanted))
            wanted[name], free = _free_name(wanted[name], taken), [name]
        for name in free:
            target = wanted[name]
            if _plain(target) in taken and _plain(target) != _plain(name):
                continue  # One of these has just taken it.
            taken.discard(_plain(name))
            taken.add(_plain(target))
            plan.moves.append(_move(name, target, found[name]))
            del wanted[name]


# -- moving ---------------------------------------------------------------------------------------

_NOT_REPLACING = 4  # RENAME_EXCL: the system refuses if something is there.


def _rename(from_: int, name: str, to: int, target: str) -> None:
    """Move without ever replacing. ``os.rename`` would do that without a word."""
    system = ctypes.CDLL(None, use_errno=True)
    done = system.renameatx_np(
        ctypes.c_int(from_), ctypes.c_char_p(os.fsencode(name)),
        ctypes.c_int(to), ctypes.c_char_p(os.fsencode(target)), ctypes.c_uint(_NOT_REPLACING),
    )  # fmt: skip
    if done != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), name)


def _said(exc: OSError) -> str:
    return {
        errno.EEXIST: "something with the new name is there",
        errno.ENOENT: "it is not there any more",
        errno.EACCES: "macOS does not allow it",
        errno.EPERM: "macOS does not allow it",
        errno.ENOTSUP: "this disk cannot move a file without the risk of replacing one",
        errno.EINVAL: "this disk cannot move a file without the risk of replacing one",
        errno.EXDEV: "it lies on another disk",
    }.get(exc.errno or 0, (exc.strerror or "an error").lower())


@contextmanager
def _place_for(handle: int, target: str, device: int, *, make: bool) -> Iterator[tuple[int, str]]:
    """The folder that ``target`` lies in, opened, and the last part of its name."""
    parts = PurePosixPath(target).parts
    if len(parts) == 1:
        yield handle, parts[0]
        return
    place, leaf = parts
    if make:
        try:
            os.mkdir(place, 0o755, dir_fd=handle)
        except FileExistsError:
            pass
    inner = os.open(place, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle)
    try:
        if os.fstat(inner).st_dev != device:
            raise OSError(errno.EXDEV, "another disk", target)
        yield inner, leaf
    finally:
        os.close(inner)


def _is(facts: os.stat_result, move: dict[str, Any]) -> bool:
    return bool(facts.st_ino == move["inode"] and stat.S_ISREG(facts.st_mode))


def _facts(handle: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=handle, follow_symlinks=False)
    except OSError:
        return None


@contextmanager
def _alone() -> Iterator[None]:
    """One run of moving on this Mac at a time, whichever window it is in."""
    folder = resolve_app_paths().data_dir
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with one_at_a_time(folder / "file-moves.lock", seconds=2.0):
        yield


def _same_folder(handle: int, folder: str, inode: int) -> int:
    """The disk that it lies on now. Plugged in again, a disk can have another number."""
    facts = os.fstat(handle)
    if facts.st_ino != inode:
        raise FileMoveError(f"{folder} is another folder now, so nothing was moved.")
    return facts.st_dev


def carry_out(db: Session, plan: Plan) -> Done:
    """Move exactly what is in the list. The caller has asked the person about this list."""
    if not plan.moves:
        return Done()
    with _alone(), _opened(plan.folder) as handle:
        device = _same_folder(handle, str(plan.folder), plan.inode)
        new = sorted({
            place for move in plan.moves
            if len(parts := PurePosixPath(move.target).parts) > 1
            and _facts(handle, place := parts[0]) is None
        })  # fmt: skip
        # Written before the first file moves: whatever happens now can be brought back.
        row = Artifact(
            project_id=ensure_project(db, plan.folder).id,
            artifact_type=MOVES,
            metadata_json={
                "folder": str(plan.folder), "inode": plan.inode,
                "what": plan.what, "new_folders": new, "state": "moving",
                "moves": [asdict(move) for move in plan.moves],
            },
        )  # fmt: skip
        db.add(row)
        db.commit()
        done = _move_all(handle, dict(row.metadata_json), device)
        done.run = row.id
        _keep(db, row, "moved", done, "files_moved")
    return done


def _move_all(handle: int, run: dict[str, Any], device: int) -> Done:
    done = Done()
    for move in run["moves"]:
        name = move["source"]
        facts = _facts(handle, name)
        if facts is None or not _is(facts, move):
            with _maybe_there(handle, move, device) as there:
                if there:
                    done.moved += 1  # An earlier try that was stopped has done this one.
                    continue
        if facts is None:
            done.skipped[name] = "it is not there any more"
            continue
        if not _is(facts, move) or (facts.st_size, facts.st_mtime_ns) != (
            move["size"], move["changed"]
        ):  # fmt: skip
            done.skipped[name] = "it has changed since you saw the list"
            continue
        try:
            with _place_for(handle, move["target"], device, make=True) as (place, leaf):
                _rename(handle, name, place, leaf)
            done.moved += 1
        except OSError as exc:
            done.skipped[name] = _said(exc)
    return done


@contextmanager
def _maybe_there(handle: int, move: dict[str, Any], device: int) -> Iterator[bool]:
    try:
        with _place_for(handle, move["target"], device, make=False) as (place, leaf):
            facts = _facts(place, leaf)
            yield facts is not None and _is(facts, move)
    except OSError:
        yield False


def _keep(db: Session, row: Artifact, state: str, done: Done, action: str) -> None:
    row.metadata_json = {**row.metadata_json, "state": state}
    db.add(
        AuditLog(
            actor_type="human_cli",
            action=action,
            resource_type="folder",
            resource_id=row.id,
            result="success" if not done.skipped else "partial",
            # Only how many. A name such as "Sick note May.pdf" says something about a person.
            metadata_json={"moved": done.moved, "skipped": len(done.skipped)},
        )
    )
    db.commit()


# -- bringing back --------------------------------------------------------------------------------


def last_run(db: Session, folder: Path | str = "") -> Artifact | None:
    """The newest run that was not brought back. A later one has to be undone first.

    ``folder`` can be gone by now, so it is only compared with what was written down.
    """
    wanted = str(folder)
    if wanted:
        with suppress(OSError, RuntimeError):
            wanted = str(Path(wanted).expanduser().resolve())
    rows = db.query(Artifact).filter(Artifact.artifact_type == MOVES).populate_existing()
    for row in rows.order_by(Artifact.created_at.desc(), Artifact.id.desc()):
        facts = row.metadata_json or {}
        if facts.get("state") not in _OPEN:
            continue
        if not wanted or _plain(str(facts.get("folder"))) == _plain(wanted):
            return row
    return None


@dataclass
class WayBack:
    """What would happen to each file, seen without moving anything."""

    row: Artifact
    folder: Path
    back: list[dict[str, Any]] = field(default_factory=list)
    saved_anew: list[dict[str, Any]] = field(default_factory=list)  # Another file, the same name.
    left: dict[str, str] = field(default_factory=dict)
    not_moved: int = 0  # Never got away from its place.
    state: str = ""

    def shown(self) -> tuple[object, ...]:
        """What the person has seen, to be compared once more before anything moves."""
        names = [[move["target"] for move in moves] for moves in (self.back, self.saved_anew)]
        return self.state, names, self.not_moved


def way_back(row: Artifact) -> WayBack:
    run = dict(row.metadata_json or {})
    way = WayBack(row, Path(str(run["folder"])), state=str(run.get("state")))
    ours = {move["inode"] for move in run["moves"]}
    with _opened(way.folder) as handle:
        device = _same_folder(handle, str(way.folder), int(run["inode"]))
        now = set(os.listdir(handle))
        for move in reversed(run["moves"]):
            target, old = move["target"], _facts(handle, move["source"])
            only_capitals = _plain(target) == _plain(move["source"])
            if old is not None and _is(old, move) and not (
                only_capitals and move["source"] not in now
            ):
                way.not_moved += 1
                continue
            try:
                with _place_for(handle, target, device, make=False) as (place, leaf):
                    facts = _facts(place, leaf)
            except OSError:
                facts = None
            if facts is None:
                way.left[target] = "it is not there any more"
            # A file of this run goes away from there first, because the last one is first here.
            elif old is not None and not only_capitals and old.st_ino not in ours:
                way.left[target] = f"there is another file called {move['source']} now"
            elif _is(facts, move):
                way.back.append(move)
            elif stat.S_ISREG(facts.st_mode):
                way.saved_anew.append(move)  # Many programs write a new file when they save.
            else:
                way.left[target] = "something else is there now"
    return way


def bring_back(db: Session, way: WayBack, *, also_saved_anew: bool = False) -> Done:
    """Undo a run. Nothing is replaced here either, and what was edited keeps its edits."""
    with _alone(), _opened(way.folder) as handle:
        run = _as_it_was_shown(db, way)
        device = _same_folder(handle, str(way.folder), int(run["inode"]))
        done = Done(run=way.row.id, skipped=dict(way.left))
        for move in [*way.back, *(way.saved_anew if also_saved_anew else [])]:
            target = move["target"]
            try:
                with _place_for(handle, target, device, make=False) as (place, leaf):
                    _rename(place, leaf, handle, move["source"])
                done.moved += 1
            except OSError as exc:
                done.skipped[target] = _said(exc)
        if not also_saved_anew:
            done.skipped |= {
                move["target"]: "it was saved anew, and you left it" for move in way.saved_anew
            }
        for name in run.get("new_folders", []):
            try:
                os.rmdir(name, dir_fd=handle)  # Only an empty one, and only one that is ours.
            except FileNotFoundError:
                continue
            except OSError:
                done.kept[name] = _what_is_in(way.folder / name)
        # What can still go back later, for example when its old name is free, is not given up.
        rest = way_back(way.row)
        waits = bool(rest.back or rest.saved_anew)
        waits = waits or any(why.startswith("there is another file") for why in rest.left.values())
        _keep(db, way.row, "moved" if waits else "back", done, "files_brought_back")
    return done


def _what_is_in(folder: Path) -> str:
    try:
        names = os.listdir(folder)
    except OSError:
        return "it cannot be read"
    hidden = all(name.startswith(".") for name in names)
    return "a hidden file lies in it" if hidden else "something lies in it"


def _as_it_was_shown(db: Session, way: WayBack) -> dict[str, Any]:
    """Another window can have gone on while the question stood there."""
    db.commit()
    db.refresh(way.row)
    if way_back(way.row).shown() != way.shown():
        raise FileMoveError("Something has changed since you saw the list. Look at it once more.")
    return dict(way.row.metadata_json or {})


def go_on(db: Session, way: WayBack) -> Done:
    """Finish a run that was stopped in the middle, with the list that the person has seen."""
    with _alone(), _opened(way.folder) as handle:
        run = _as_it_was_shown(db, way)
        done = _move_all(handle, run, _same_folder(handle, str(way.folder), int(run["inode"])))
        done.run = way.row.id
        _keep(db, way.row, "moved", done, "files_moved")
    return done


def leave_as_it_is(db: Session, row: Artifact) -> None:
    """The person gives up the way back. Nothing moves."""
    _keep(db, row, "left", Done(run=row.id), "files_left")


def was_stopped(row: Artifact | None) -> bool:
    return row is not None and (row.metadata_json or {}).get("state") == "moving"


# -- showing it -----------------------------------------------------------------------------------


def as_list(plan: Plan) -> list[tuple[str, list[str]]]:
    """The whole list, by the folder that the files go to, or by the old name."""
    groups: dict[str, list[str]] = {}
    for move in plan.moves:
        path = PurePosixPath(move.target)
        if len(path.parts) == 1:
            groups.setdefault("", []).append(f"{move.source} → {move.target}")
        else:
            new = f" → {path.name}" if path.name != move.source else ""
            groups.setdefault(path.parts[0], []).append(f"{move.source}{new}")
    return sorted(groups.items())


def left_out(plan: Plan) -> list[tuple[str, int]]:
    return Counter(plan.left.values()).most_common()


def can_move_here() -> bool:
    """Only macOS has the call that never replaces a file."""
    return sys.platform == "darwin"

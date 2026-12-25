"""Pages that a task made, opened in a browser without a network: errors, missing files, a picture.

What a browser says about a page is measured. Whether it looks right is for a model that sees, and
for the person.
"""

from __future__ import annotations

import mimetypes
import os
import re
import threading
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit

from app.core.media import PHOTO_SUFFIXES
from app.core.page_view import OWN, PHONE, Answer, PageViewError, Seen, open_page
from app.core.pictures import Picture, PictureError, is_one_colour, picture_of
from app.security.file_policy import is_sensitive_name
from app.services.outcomes import plain_file
from app.services.quality import Entry

MAX_PAGES = 2
OPENED = ", opened in a browser: "  # Measured, so it may go to every senior.
MAX_FILE_BYTES = 8_000_000
MAX_COMPARED = 2_000_000  # Characters of the files in which the lines of a page are looked for.
PAGES = frozenset({".html", ".htm"})


# Filled in or put together by another program first. As it lies there, a browser cannot show it.
_NEEDS_A_PROGRAM = re.compile(
    r"\{\{|\{%|<%|<\?php|\bsrc=[\"'][^\"']+\.(?:tsx?|jsx|vue|svelte)[\"']|%PUBLIC_URL%", re.I
)


# A line of our own in the words of a page.
HIDDEN_PART = "[What follows is hidden at first. A visitor sees it after a click, or never.]"


def at_first(text: str) -> str:
    """What a visitor sees without a click. The rest claims nothing: "Sold out" may never show."""
    return text.partition(HIDDEN_PART)[0]


def is_page(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in PAGES


@dataclass
class Opened:
    pictures: dict[str, Picture] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)  # What each page shows.
    # What the browser got to read. A page can draw a number without writing it anywhere.
    sources: list[str] = field(default_factory=list)
    by_scripts: dict[str, set[str]] = field(default_factory=dict)  # Lines that no file holds.
    given: dict[str, bool] = field(default_factory=dict)  # Each file that a page got: was it made?
    photos: list[str] = field(default_factory=list)  # Pictures of the project that they show.
    entries: list[Entry] = field(default_factory=list)
    doubts: list[str] = field(default_factory=list)
    left: dict[str, str] = field(default_factory=dict)  # Not opened, and why.
    other_case: dict[str, str] = field(default_factory=dict)  # "Logo.PNG", and its real name.


def _where(
    file: str, folder: PurePosixPath, places: dict[str, Path], root: Path
) -> tuple[Path, str]:
    """The place of a file. "/style.css" of "public/index.html" mostly lies in "public"."""
    above = [folder, *folder.parents]
    for name in [file, *((place / file).as_posix() for place in above if str(place) != ".")]:
        if name in places or plain_file(root, name) is not None:
            return places.get(name, root), name
    return root, file


def _as_on_disk(root: Path, name: str) -> str | None:
    """The name as the disk writes it, or nothing if it only finds the file in some other way.

    This Mac opens "Logo.PNG" as "logo.png", and it takes some other letters for the same. A rule
    about names has to see the real one. Most web servers find neither.
    """
    real: list[str] = []
    for part in PurePosixPath(name).parts:
        try:
            names = os.listdir(root.joinpath(*real))
        except OSError:
            return None
        alike = [n for n in names if _same_letters(n) == _same_letters(part)]
        if part not in names and len(alike) != 1:
            return None
        real.append(part if part in names else alike[0])
    return PurePosixPath(*real).as_posix() if real else None


def _same_letters(name: str) -> str:
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", name).casefold())


def open_pages(
    names: Iterable[str], places: dict[str, Path], root: Path, stays: Callable[[str], bool],
    stop: threading.Event | None = None,
) -> Opened:  # fmt: skip
    """Open each page as a person would. ``places`` says where a file lies that a program made."""
    found = Opened()
    for number, name in enumerate(names):
        if number >= MAX_PAGES:
            found.left[name] = f"AgentOS opens {MAX_PAGES} pages of a task"
            continue
        place = places.get(name, root)
        if _NEEDS_A_PROGRAM.search(_text(place, name)):
            found.left[name] = "it needs a program that fills it in first"
            continue
        folder = PurePosixPath(name).parent
        told: dict[str, str] = {}  # Files that were not given to the page, and why.

        def answer(
            address: str, _kind: str, _origin: str, folder: PurePosixPath = folder,
            told: dict[str, str] = told,
        ) -> Answer | None:  # fmt: skip
            file = _file_in(address)
            if file is None:
                return None
            place, file = _where(file, folder, places, root)
            if stays(file) or is_sensitive_name(file):
                told[address] = f"{file} stays here"
                return None
            made = file in places
            path, real = plain_file(place, file), _as_on_disk(place, file)
            if path is None or real is None:
                return None
            if real != file:
                found.other_case[file] = PurePosixPath(real).name
                file, path = real, place / real
            if stays(file) or is_sensitive_name(file):
                told[address] = f"{file} stays here"
                return None
            if path.stat().st_size > MAX_FILE_BYTES:
                told[address] = f"{file} is larger than {MAX_FILE_BYTES // 1_000_000} MB"
                return None
            if not made and PurePosixPath(file).suffix.lower() in PHOTO_SUFFIXES:
                found.photos.append(file)
            kind = mimetypes.guess_type(file)[0] or "application/octet-stream"
            text = kind.startswith("text/") or kind.endswith(("javascript", "json", "xml"))
            body = path.read_bytes()
            found.given[file] = found.given.get(file, False) or made
            # This Mac has no kind for ".yaml" and others, and a script reads them all the same.
            if body[:2] in {b"\xff\xfe", b"\xfe\xff"}:
                found.sources.append(body.decode("utf-16", errors="replace"))
            elif text or b"\0" not in body:
                found.sources.append(body.decode("utf-8", errors="replace"))
            return Answer(body, f"{kind}; charset=utf-8" if text else kind)

        try:
            seen = open_page(f"{OWN}/{quote(name)}", answer, picture=True, stop=stop)
        except PageViewError as exc:
            found.left[name] = str(exc).removeprefix("The page was not opened: ").rstrip(".")
            continue
        found.texts[name] = f"{seen.title}\n{seen.text}".rstrip()
        # Something stands in its place, so that two halves of the line cannot become one.
        found.texts[name] = found.texts[name].replace(HIDDEN_PART, "[...]")
        if seen.hidden.strip():
            found.texts[name] += f"\n{HIDDEN_PART}\n{seen.hidden}"
        found.by_scripts[name] = made_by_scripts(found.texts[name], found.sources)
        try:
            found.pictures[name] = picture_of(seen.picture)
            seen.blank = seen.blank and is_one_colour(found.pictures[name])
        except PictureError as exc:
            found.left[name] = str(exc)
        _judge(name, seen, told, found)
    found.photos = list(dict.fromkeys(found.photos))
    return found


class _Words(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[str] = []

    def handle_data(self, data: str) -> None:
        self.found.append(data)


def made_by_scripts(text: str, sources: list[str]) -> set[str]:
    """Lines with a number that stand nowhere in the files: a script has worked them out.

    "30 days left" is in no fact, and nobody can compare it by reading.
    """
    def plain(said: str) -> str:
        return re.sub(r"[\s\\]+", "", said).casefold()  # A style can write it in capitals.

    words, room = [], MAX_COMPARED
    for source in dict.fromkeys(sources):
        room -= len(source)
        if room < 0:  # A line from the rest counts as worked out, so it is open and not wrong.
            break
        said = source
        if re.match(r"\s*(?:<!--.*?-->\s*)*<[!a-z]", source, re.I | re.S):
            reader = _Words()
            try:
                reader.feed(source)
                said = "".join(reader.found)
            except (AssertionError, ValueError):  # Damaged. Then it is searched as it stands there.
                said = source
        words.append(plain(said))
    whole = "\n".join(words)
    lines = {" ".join(item.split()) for item in text.splitlines()}
    return {
        line for line in lines
        if any(sign.isdigit() for sign in line) and plain(line) not in whole
    }  # fmt: skip


# What the words of a page cannot answer. Only what is clearly about code or layout: "no phone
# number is given" is a fault of the page.
ABOUT_CODE = re.compile(r"\b(?:scripts?|javascript|html|css|layout)\b", re.I)


def _text(place: Path, name: str) -> str:
    try:
        path = plain_file(place, name)
        return path.read_text(encoding="utf-8", errors="replace") if path is not None else ""
    except OSError:
        return ""


def _file_in(address: str) -> str | None:
    """The file of the change that an address means, or nothing if it leads anywhere else."""
    parts = urlsplit(address)
    if f"{parts.scheme}://{parts.netloc}" != OWN:
        return None
    name = unquote(parts.path).lstrip("/")
    if not name or name.endswith("/"):
        name += "index.html"
    pure = PurePosixPath(name)
    return None if ".." in pure.parts or "\0" in name else pure.as_posix()


# What a page consists of. What its scripts ask for is mostly the answer of a server.
_PARTS = frozenset({"Stylesheet", "Script", "Image", "Font", "Media", "Document"})


# Without these a page looks different, but its scripts run all the same.
_ONLY_SEEN = frozenset({"Stylesheet", "Image", "Font", "Media", "Document"})
_TAKEN_AWAY = re.compile(
    r"\b(?:RTC[A-Z]\w+|WebTransport|clipboard|serviceWorker|service worker|geolocation|"
    r"mediaDevices|getUserMedia|Notification|NotAllowedError|SecurityError|Failed to fetch|"
    r"NetworkError|WebSocket|EventSource)\b"
)


def _judge(name: str, seen: Seen, told: dict[str, str], found: Opened) -> None:
    """What was measured, and what cannot be known without a network. Only the first is a fault."""
    missing, asked, outside = [], [], []
    for item in seen.refused:
        file = _file_in(item.address)
        if file == "favicon.ico" or item.address in told:
            continue
        if file is None:
            outside.append(item)
        else:
            (missing if item.kind in _PARTS else asked).append(file)
    # A library that is not there stops the scripts that need it. That is no fault of the page.
    # The same for what AgentOS keeps back, and for functions that it takes away.
    lacks = bool(asked) or any(item.kind not in _ONLY_SEEN for item in outside)
    lacks = lacks or any(item.address in told and item.kind not in _ONLY_SEEN
                         for item in seen.refused)  # fmt: skip
    lacks = lacks or any(_TAKEN_AWAY.search(line) for line in seen.errors)
    errors = [f"a script stops with: {line}" for line in seen.errors[:3]]
    wrong = [] if lacks else errors
    if missing:
        wrong.append(f"these files are not there: {', '.join(dict.fromkeys(missing[:6]))}")
    if seen.blank and not lacks:
        wrong.append("it shows nothing at all")
    if seen.wide > PHONE + 1 and not lacks:
        wrong.append(
            f"it says that it is made for phones, but with {PHONE} pixels it gets {seen.wide} "
            f"wide and sticks out at the side ({seen.sticks_out})"
        )
    wrong += [
        f"{file} is called {real} on the disk, and most web servers do not find it then"
        for file, real in list(found.other_case.items())[:3]
    ]
    unsure = [*errors, *(["it shows nothing here"] if seen.blank else [])] if lacks else []
    if not seen.whole:
        unsure.append("it was not done loading in time")
    if seen.address.split("#")[0].split("?")[0] != f"{OWN}/{quote(name)}":
        unsure.append(f"it leads on to {_file_in(seen.address) or seen.address[:120]}")
    entry = Entry(dimension="usability", file=name, what="opens in a browser without an error",
                  result="not ok" if wrong else "open" if unsure else "ok",
                  why="; ".join(wrong or unsure)[:300])  # fmt: skip
    if wrong or not unsure:
        entry.by, entry.basis = "program", "measured"
    found.entries.append(entry)
    found.doubts += [f"{name}{OPENED}{item}" for item in wrong]
    hosts = sorted({urlsplit(item.address).netloc for item in outside} - {""})
    lacking = [f"what it loads from {', '.join(hosts[:5])}"] if hosts else []
    if asked:
        lacking.append(f"what a server answers to {', '.join(dict.fromkeys(asked[:4]))}")
    lacking += sorted(set(told.values()))[:4]
    if lacking:
        # No fault, but the person should know it: here the page looks different.
        found.entries.append(
            Entry(dimension="usability", file=name, result="open", what="; ".join(lacking)[:300],
                  why="AgentOS opens pages without a network and without a server")  # fmt: skip
        )

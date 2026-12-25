"""Whether a request is about program code, or about anything else.

Program code has its own ways (bug, feature, refactoring, security), which know tests and code
reviews. Everything else goes the general way. A wrong guess does no harm: the lead of the general
way plans tests and scripts as well, and the ways for code also end in a review.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path, PurePosixPath

from app.config import get_settings
from app.core.media import MEDIA_SUFFIXES
from app.orchestration.intent import security_signals
from app.orchestration.outcome import CODE_SUFFIXES
from app.orchestration.targets import about_all, listed_texts, named_texts, written_files
from app.security.git import run_git

_FILE = re.compile(r"[\w./-]*\w\.[A-Za-z][A-Za-z0-9]{0,5}\b")
_NOT_CODE = MEDIA_SUFFIXES | frozenset(
    ".md .txt .rst .csv .tsv .xlsx .docx .pptx .srt .vtt .rtf .tex .odt .ics".split()
)
_OF_CODE = (
    r"(?:commands?|functions?|class(?:es)?|methods?|modules?|endpoints?|routes?|apis?|buttons?|"
    r"pages?|screens?|fields?|options?|flags?|features?|scripts? that|parsers?|models?|tables? in)"
)
# What a request names as its result, right after the verb.
_RESULT = re.compile(
    r"\b(?:write|draft|create|make|prepare|produce|compose|translate|rewrite|rephrase|shorten|"
    r"summari[sz]e|edit|cut|trim|design|plan|generate|give me|need|want|turn)\b"
    r"(?:\W+[\w'’-]+){0,7}?\W+"
    r"(?:posts?|articles?|blogs?|essays?|stor(?:y|ies)|poems?|speech(?:es)?|captions?|newsletters?|"
    r"e-?mails?|letters?|invitations?|scripts? (?:for|about|on)|(?:video|youtube|reel|podcast|"
    r"film|radio|\d+[ -]?(?:second|minute)s?) scripts?|slides?|presentations?|pitch(?:es)?|"
    r"calendars?|itinerar(?:y|ies)|recipes?|cv|resumes?|cover letters?|translations?|videos?|"
    r"clips?|trips?|names|"
    r"reels?|shorts?|subtitles?|podcasts?|posters?|summar(?:y|ies)|headlines?|hooks?|titles?|"
    r"slogans?|taglines?|biograph(?:y|ies)|bios?|quiz(?:zes)?|lesson plans?|meal plans?|"
    r"budgets?|schedules?|ideas|reports?|documents?|templates?|checklists?|agendas?|minutes|guides?|"
    r"handouts?|worksheets?|surveys?|questionnaires?|contracts?|proposals?|flyers?|logos?|banners?|"
    r"menus?|spreadsheets?|excel(?: sheets?| tables?)?|to-?do lists?|lists?|release notes|"
    r"(?:test|exam|quiz|interview) questions?|"
    r"(?:tests?|exams?|exercises?) for (?:my |the |our |a )?(?:students?|class|pupils?|children|"
    r"kids|course))\b(?!\W+" + _OF_CODE + r"\b)",
    re.I,
)
# A page to look at is written, unless it belongs to a program that is there.
_SITE = re.compile(
    r"\b(?:make|build|create|design|write|need|want)\b(?:\W+[\w'’-]+){0,6}?\W+"
    r"(?:web ?sites?|web ?pages?|landing ?pages?|home ?pages?|one-?pagers?|portfolios?)\b",
    re.I,
)
_VERSIONS = re.compile(r"\b(?:an?|one|the)\s+\w+\s+and\s+(?:an?|one|the)\s+\w+\s+version", re.I)
_WRITES = re.compile(
    r"\W*(?:please\W+|can you\W+|could you\W+)?(?:write|draft|compose|translate|rewrite|rephrase|"
    r"shorten|summari[sz]e|proofread)\b",
    re.I,
)
_CODE = re.compile(
    r"\b(?:code(?:base)?|functions?|class(?:es)?|methods?|modules?|bugs?|crash\w*|exceptions?|"
    r"traceback|unit tests?|pytest|tests?|refactor\w*|endpoints?|apis?|cli|command[- ]line|"
    r"commands?|librar(?:y|ies)|databases?|schemas?|migrations?|compil\w+|deploy\w*|docker\w*|"
    r"repo(?:sitory)?|programs?|apps?|applications?|websites?|web ?pages?|frontend|backend|"
    r"servers?|buttons?|log-?in|algorithms?|regex|sql|html|css|javascript|typescript|react|"
    r"django|flask|scripts? (?:that|which|to)|plugins?|sdk|dependenc(?:y|ies)|variables?)\b",
    re.I,
)
_DATA = MEDIA_SUFFIXES | {".csv", ".tsv", ".xlsx", ".json", ".sqlite", ".db"}
_MANY = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s", re.M)
# Work in which something has to run or has to be looked up needs a lead.
_NEEDS_A_LEAD = re.compile(
    r"\b(?:video|clips?|audio|sound|silence|subtitles?|render\w*|convert\w*|comput\w+|"
    r"calculat\w+|analy[sz]\w+|charts?|graphs?|spreadsheets?|dataset|statistics|python|"
    r"ffmpeg|each|every|all (?:the |my )?(?:files|photos|pictures|images)|series|campaign|"
    r"chapters?|"
    # The short way writes one text. These need a program, or cannot be done at all.
    r"book|course|website|excel|xlsx|word (?:file|document)|docx|pdfs?|power ?point|pptx|slides?|"
    r"presentations?|logos?|svg|png|jpe?g|posters?|flyers?|banners?|(?:sub)?folders?|rename|"
    r"organi[sz]e|move|delete|remove (?:the |all |my )?(?:\w+ )?files?|erase|merge the files)\b",
    re.I,
)
# If one text file is named as the result, these are only words about it: "every warning has to mean
# the same", "for our website", "before the course begins".
_ONLY_WORDS = re.compile(r"\b(?:each|every|websites?|courses?)\b", re.I)
# Then all else that needs a lead still does. One plan too many costs a little quota. One too few
# lost the flyer in "write text.md for our shop and make a flyer from it".
_NEEDS_MORE = re.compile(
    r"\b(?:and|then|also|plus|und|dann|sowie)\s+(?:also\s+)?(?:make|create|design|write|record|draw|"
    r"build|prepare|draft|translate|produce|generate|mach\w*|erstell\w*|gestalt\w*|schreib\w*|"
    r"\u00fcbersetz\w*)\s+(?!(?:it|them|sure|this|that|clear|sie|es|ihn|down)\b)|"
    r"\b(?:send|publish|upload|e-?mail (?:it|them)|post it|put (?:it|them) (?:on|in)|"
    r"for the printer|schick\w*|send\w*|ver\u00f6ffentlich\w*|druck\w*)\b|"
    r"\b(?:pr\u00e4sentation\w*|folien|plakat\w*|word[- ]dokument\w*|tabellen?|bild(?:er)?|"
    r"lessons?|lektion\w*|kapiteln?|handbook|handbuch|manual)\b|"
    r"\b(?:each|every|all|jede\w*|alle)\b(?:\W+\w+){0,4}?\W+(?:files?|folders?|pictures?|photos?|"
    r"images?|invoices?|documents?|products?|customers?|dateien|bilder|fotos|rechnungen|produkte)\b|"
    r"(?<![\w/])[\w-]+/(?=[\s,.;]|$)|"
    r"\b(?:[2-9]|\d{2,})[ -]?(?:pages?|seiten?|seitig\w*)\b",
    re.I,
)
_ADDS_UP = re.compile(
    r"\b(?:totals?|sums?|averages?|mean|median|growth|per (?:month|year|week|day)|add(?:ed)? up|"
    r"altogether|percent(?:age)?s?|summen?|gesamt\w*|insgesamt|durchschnitt\w*|jahres\w+|"
    r"berechne\w*|prozent)\b|%",
    re.I,
)
_LENGTH = re.compile(r"(\d[\d.,]*)\s*(?:words|w\u00f6rter|worte)\b", re.I)
MAX_SHORT_WORDS = 1_000
MAX_READ_ROWS = 20
MAX_READ_TABLE = 2_000
_LOOKS_UP = re.compile(
    r"\b(?:research|look up|find out|latest|newest|current(?:ly)?|today['’]s|trends?|trending|news|"
    # "Shows the price" is about a price that is known. "Prices of laptops" have to be found.
    r"(?:cheapest|best) \w+|prices? (?:of|for|in)|(?:compare|under|below) (?:\w+ )?\w+ under|"
    r"on the web|online (?:search|sources?)|with (?:\w+ )?sources|cite|statistics (?:on|about))\b|"
    r"https?://",
    re.I,
)


def mentions_code(text: str) -> bool:
    if _RESULT.search(text):
        # A post about our app is a post. A script file is still a program.
        return any(PurePosixPath(name).suffix.lower() in CODE_SUFFIXES for name in _files(text))
    return _CODE.search(text) is not None or any(
        PurePosixPath(name).suffix.lower() in CODE_SUFFIXES for name in _files(text)
    )


def _files(text: str) -> list[str]:
    return _FILE.findall(re.sub(r"https?://\S+", " ", text))


_PAGES = frozenset({".html", ".htm", ".css"})
_OF_PAGES = re.compile(r"\b(?:web ?)?(?:sites?|pages?)\b|\b(?:html|css)\b", re.I)


def _is_a_page_beside_texts(objective: str) -> bool:
    """ "index.html, post.md and helpers.csv" is an announcement, and no program with a page.

    It was planned like a software feature, with tests and a security review of three texts.
    """
    if security_signals(objective):
        return False  # "Where our members sign in" is no announcement.
    names = _files(objective)
    kinds = {PurePosixPath(name).suffix.lower() for name in names}
    words = _OF_PAGES.sub(" ", _FILE.sub(" ", objective))
    return (
        bool(kinds & _PAGES)
        and bool(kinds & _NOT_CODE)
        and not (kinds & CODE_SUFFIXES) - _PAGES
        and _CODE.search(words) is None
    )


def is_code_work(objective: str, root: str | Path | None) -> bool:
    page = _SITE.search(objective) or _is_a_page_beside_texts(objective)
    if page and root is not None and not mostly_code(Path(root)):
        return False
    if mentions_code(objective):
        return True
    protects = security_signals(objective) and not _WRITES.match(objective)
    if protects and root is not None and mostly_code(Path(root)):
        return True  # "Make sure only admins can edit posts" is no post.
    named = {PurePosixPath(name).suffix.lower() for name in _files(objective)}
    if _RESULT.search(objective) or named & _NOT_CODE:
        return False
    return root is not None and mostly_code(Path(root))


def _suffixes(root: Path) -> list[str] | None:
    """The endings of all files of a project, or ``None`` if Git cannot tell."""
    try:
        listed = run_git(
            root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", check=False
        )
    except OSError:
        return None
    if listed.returncode != 0:
        return None
    return [PurePosixPath(name).suffix.lower() for name in listed.stdout.split("\0") if name]


def mostly_code(root: Path) -> bool:
    kinds = Counter(suffix in CODE_SUFFIXES for suffix in _suffixes(root) or [])
    return kinds[True] > 0 and kinds[True] * 3 >= kinds[False]


# Settings and notes. A page or a language that is not known here is work that exists.
_NO_PROGRAM = _NOT_CODE | {"", ".json", ".toml", ".yaml", ".yml", ".cfg", ".ini", ".lock"}


def begins_from_nothing(root: Path) -> bool:
    """Whether there is no program yet that a new feature would have to fit into."""
    suffixes = _suffixes(root)
    return suffixes is not None and set(suffixes) <= _NO_PROGRAM


def is_small(objective: str, root: Path | None = None) -> bool:
    """One short result that needs no plan. In doubt a lead plans it: that gains the most."""
    if get_settings().several_results and _lists_new_texts(objective, root):
        return True
    if root is not None and sum(not (root / name).exists() for name in named_texts(objective)) > 1:
        return False  # "Write one.md (900 words) and two.md": the second one was lost.
    if (
        len(objective.split()) > 60
        or len(_MANY.findall(objective)) >= 3
        or len(written_files(objective)) > 1  # The short way writes one file.
        or _VERSIONS.search(objective)
        or about_all(objective)
        or _LOOKS_UP.search(objective)
    ):
        return False
    if _writes_one_text(objective):
        return not _is_more_than_a_text(objective) and _is_readable(objective, root)
    return (
        len(set(_files(objective))) <= 2
        and not _NEEDS_A_LEAD.search(objective)
        and not any(PurePosixPath(name).suffix.lower() in _DATA for name in _files(objective))
        and not mentions_code(objective)
    )


MAX_TEXTS = 4  # Of so many a senior still sees all at once.


def _lists_new_texts(objective: str, root: Path | None) -> bool:
    """Whether a request lists some short new texts by name, each with its own limits."""
    listed = listed_texts(objective)
    if root is None or not 2 <= len(listed) <= MAX_TEXTS or len(objective.split()) > 90:
        return False
    # "poster.md" is a text that the person has named, and no order for a poster.
    words = _FILE.sub(" ", objective)
    if (
        any((root / name).exists() for name in listed)
        or _NEEDS_A_LEAD.search(_ONLY_WORDS.sub(" ", words))
        or _NEEDS_MORE.search(words)
        or _LOOKS_UP.search(words)
        or about_all(objective)
        or mentions_code(words)
    ):
        return False
    long = [int(re.sub(r"\D", "", number) or 0) for number in _LENGTH.findall(objective)]
    read = [name for name in _files(objective) if name not in listed]
    texts = all(PurePosixPath(name).suffix.lower() in {".md", ".txt"} for name in read)
    return sum(long) <= MAX_SHORT_WORDS and len(set(read)) <= 2 and texts


def _writes_one_text(objective: str) -> bool:
    """Whether the person names the one text that comes out, and at most two others to read."""
    names = set(_files(objective))
    texts = [name for name in written_files(objective)
             if PurePosixPath(name).suffix.lower() in {".md", ".txt"}]  # fmt: skip
    code = any(PurePosixPath(name).suffix.lower() in CODE_SUFFIXES for name in names)
    return len(texts) == 1 and len(names) <= 3 and not code


def _is_more_than_a_text(objective: str) -> bool:
    long = any(int(re.sub(r"\D", "", number) or 0) > MAX_SHORT_WORDS
               for number in _LENGTH.findall(objective))  # fmt: skip
    table = any(PurePosixPath(name).suffix.lower() in _DATA for name in _files(objective))
    return (
        long
        or _NEEDS_A_LEAD.search(_ONLY_WORDS.sub(" ", objective)) is not None
        or _NEEDS_MORE.search(objective) is not None
        or (table and _ADDS_UP.search(objective) is not None)
    )


def _is_readable(objective: str, root: Path | None) -> bool:
    """A table that a free model can read as a whole needs no program."""
    data = [name for name in _files(objective) if PurePosixPath(name).suffix.lower() in _DATA]
    if not data:
        return True
    from app.services.surroundings import readable

    if root is None or any(PurePosixPath(name).suffix.lower() not in {".csv", ".tsv"}
                           for name in data):  # fmt: skip
        return False
    for name in data:
        # A cloned project can hold a link to a file that never ends, or to one outside of it.
        path = readable(root, name)
        try:
            if path is None or path.stat().st_size > 4 * MAX_READ_TABLE:
                return False
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            return False
        if len(text) > MAX_READ_TABLE or len(text.splitlines()) > MAX_READ_ROWS:
            return False
    return True


def looks_up(objective: str) -> bool:
    """Whether the answer is not in the project but in the world outside."""
    return _LOOKS_UP.search(objective) is not None

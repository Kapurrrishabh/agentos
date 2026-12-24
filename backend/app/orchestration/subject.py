"""Whether a request is about program code, or about anything else.

Program code has its own ways (bug, feature, refactoring, security), which know tests and code
reviews. Everything else goes the general way. A wrong guess does no harm: the lead of the general
way plans tests and scripts as well, and the ways for code also end in a review.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path, PurePosixPath

from app.core.media import MEDIA_SUFFIXES
from app.orchestration.intent import security_signals
from app.orchestration.outcome import CODE_SUFFIXES
from app.orchestration.targets import about_all, written_files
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


def is_code_work(objective: str, root: str | Path | None) -> bool:
    if _SITE.search(objective) and root is not None and not mostly_code(Path(root)):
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


def mostly_code(root: Path) -> bool:
    try:
        listed = run_git(
            root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", check=False
        ).stdout.split("\0")
    except OSError:
        return False
    kinds = Counter(PurePosixPath(name).suffix.lower() in CODE_SUFFIXES for name in listed if name)
    return kinds[True] > 0 and kinds[True] * 3 >= kinds[False]


def is_small(objective: str) -> bool:
    """One short result that needs no plan. In doubt a lead plans it: that gains the most."""
    return (
        len(objective.split()) <= 60
        and len(_MANY.findall(objective)) < 3
        and len(set(_files(objective))) <= 2
        and len(written_files(objective)) <= 1  # The short way writes one file.
        and not _VERSIONS.search(objective)
        and not about_all(objective)
        and not _NEEDS_A_LEAD.search(objective)
        and not any(PurePosixPath(name).suffix.lower() in _DATA for name in _files(objective))
        and not _LOOKS_UP.search(objective)
        and not mentions_code(objective)
    )


def looks_up(objective: str) -> bool:
    """Whether the answer is not in the project but in the world outside."""
    return _LOOKS_UP.search(objective) is not None

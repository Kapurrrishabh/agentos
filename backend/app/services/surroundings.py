"""What a lead has to know before it plans: which files are here, and which programs can run.

Files are listed as Git shows them, and media is read from its header. Nothing of the project is
started: only a Python that the person installed for everything is asked which packages work.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path, PurePosixPath

from app.core.media import MEDIA_SUFFIXES, read_media
from app.orchestration.outcome import is_code
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.file_policy import (
    FileOperation,
    FilePolicyConfig,
    SafeFilePolicy,
    is_sensitive_name,
)
from app.security.git import run_git
from app.security.sandbox import working_packages

MAX_LISTED = 60
MAX_FACT_BYTES = 40_000
_PROGRAMS = ("python3 ffmpeg ffprobe node pandoc magick sox afconvert avconvert say").split()
# Packages that help to make something, with the name under which each one is imported.
_USEFUL = {
    "numpy": "numpy",
    "pandas": "pandas",
    "matplotlib": "matplotlib.pyplot",
    "pillow": "PIL",
    "moviepy": "moviepy",
    "imageio": "imageio",
    "imageio_ffmpeg": "imageio_ffmpeg",
    "openpyxl": "openpyxl",
    "xlsxwriter": "xlsxwriter",
    "pydub": "pydub",
    "opencv_python": "cv2",
    "scipy": "scipy",
    "reportlab": "reportlab",
    "python_docx": "docx",
    "python_pptx": "pptx",
    "markdown": "markdown",
    "jinja2": "jinja2",
    "beautifulsoup4": "bs4",
    "lxml": "lxml",
    "pyyaml": "yaml",
    "pysrt": "pysrt",
    "wordcloud": "wordcloud",
    "seaborn": "seaborn",
    "plotly": "plotly",
    "kaleido": "kaleido",
    "pypdf": "pypdf",
}
_TEXTS = frozenset(".md .txt .rst .srt .vtt .html".split())
# These can hold customers or prices, so they are only shown if the person or the plan names them.
_DATA = frozenset(
    ".csv .tsv .json .yaml .yml .toml .ini .jsonl .ndjson .geojson .gpx .vcf .ics .xml .log "
    ".sql".split()
)
_TABLES = frozenset(".xlsx .xls .ods .numbers .parquet .sqlite .sqlite3 .db .pdf .docx".split())
# What a page consists of. Whatever else it reads by itself can be data of somebody.
_OF_A_PAGE = frozenset(
    ".html .htm .css .js .mjs .map .png .jpg .jpeg .gif .webp .avif .svg .ico .woff .woff2 .ttf "
    ".otf .eot .mp3 .wav .ogg .m4a .mp4 .webm .mov .md .txt".split()
)
# Files that usually hold what every text has to follow.
_RULES = re.compile(
    r"(?<![a-z])(?:brand|facts?|style|tone|guide|guidelines?|rules?|brief|voice|readme|notes?|about)"
    r"(?![a-z])",
    re.I,
)


def project_files(root: Path) -> list[str]:
    """All files that Git shows, also those it does not track yet, such as large clips."""
    listed = run_git(
        root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", check=False
    ).stdout.split("\0")
    names = [name for name in listed if name and not name.startswith(".agentos")]
    return [name for name in dict.fromkeys(names) if not is_sensitive_name(name)]


_LARGE_DATA = frozenset(".csv .tsv .json .xlsx .xls .parquet .txt .pdf .zip .sqlite".split())


def left_out_of_git(root: Path, wish: str = "") -> list[str]:
    """What Git ignores: clips and pictures, as large files usually are, and data that is named.

    People also ignore files because they are private, so nothing else is mentioned.
    """
    listed = run_git(
        root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", check=False
    ).stdout.split("\0")
    found = [
        name
        for name in listed
        if (kind := PurePosixPath(name).suffix.lower()) in MEDIA_SUFFIXES - {".pdf"}
        or (kind in _LARGE_DATA and is_named(name, wish))
    ]
    return [name for name in found if not _hidden(name) and not is_sensitive_name(name)]


def _hidden(name: str) -> bool:
    parts = PurePosixPath(name).parts
    return any(part.startswith(".") or part in {"node_modules", "venv"} for part in parts)


def about_files(root: Path, wish: str = "") -> str:
    """The files with their size, and what a clip or picture is."""
    names = [
        name for name in [*project_files(root), *left_out_of_git(root, wish)] if not _hidden(name)
    ]
    if not names:
        return "The folder is empty."
    lines = []
    for name in names[:MAX_LISTED]:
        path = root / name
        if path.is_symlink():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        facts = read_media(path) if path.suffix.lower() in MEDIA_SUFFIXES else None
        amount = f"{size / 1_000_000:.1f} MB" if size >= 100_000 else f"{size / 1000:.1f} KB"
        lines.append(f"- {name} ({amount}{f'; {facts}' if facts else ''})")
    if len(names) > MAX_LISTED:
        lines.append(f"- and {len(names) - MAX_LISTED} more")
    return "Files in this folder:\n" + "\n".join(lines)


MAX_OTHERS = 6
# No letter before or after: "internal_prices" has an underscore, and "berechnung" is no "rechnung".
_BEGIN, _END = r"(?<![^\W\d_])", r"(?![^\W\d_])"
_STRONG = (
    rf"diar(?:y|ies)|salar|payroll|payslip|{_BEGIN}wages?{_END}|privat|confidential|secret|medical|"
    r"patient|password|gehalt|geh(?:\u00e4|ae)lt|(?<!be)lohn(?!en|t)|l\u00f6hne|vertraulich|geheim|"
    r"tagebuch|passw(?:o|\u00f6|oe)rt|krankmeld|krankenakt|passport|personalausweis|reisepass"
)
_WEAK = (
    rf"journal|personal|health|{_BEGIN}tax|bank|invoice|contract|resume|{_BEGIN}cv{_END}|"
    rf"applica(?:tion|nt)|customer|client|{_BEGIN}intern(?:al)?{_END}|employee|kunden|vertrag|"
    r"vertr(?:\u00e4|ae)ge?|(?<!be)rechnung|steuer(?!ung)|bewerb|lebenslauf|mitarbeiter|gesundheit"
)
# Folders of a program. That counts only for what belongs to one: "internal/strategy.md" is private.
_OF_CODE = frozenset("client internal application".split())
_PAGES_IN = frozenset("templates views src app public static client".split())
_PRIVATE = re.compile(f"{_STRONG}|{_WEAK}", re.I)
# These look like programs, and often hold what was in a table.
_HOLDS_DATA = frozenset(".sql .ipynb .r".split())
_LOOKS = frozenset(".css .scss .less .ico .svg .woff .woff2 .ttf .otf .eot .map .lock".split())
# "Do not use salaries.md" releases nothing. Any "not" in the same thought counts, so in doubt a
# senior does the step. Of the words of a person all are in small letters, and "\u00df" is "ss".
_NO_LIMIT = re.compile(r"\b(?:no|not) (?:more|longer|less|fewer) than\b|\bnot only\b")
_ALL_BUT = re.compile(
    r"\b(?:everything|anything|all|alles|every|each)(?: \w+){0,2} (?:but|except|ausser|bis auf)\s*$"
)
_KEEPS_OUT = re.compile(
    rf"{_BEGIN}(?:not|cannot|(?:do|does|did|must|should|ca|wo|need|is|are)n['\u2019]?t|never|"
    r"neither|nor|without|except|avoid|ignore|leave|no|nothing|instead of|nicht\w*|kein\w*|nie|"
    rf"niemals|weder|ohne|ausser|statt|lass\w*){_END}"
)
_KEPT_OUT = re.compile(
    rf"\W*(?:out|aside|alone|away|weg|aussen vor|weglassen){_END}|"
    rf"\W*(?:\w+\W+){{0,2}}?(?:not|never|nicht|nie|private|confidential|secret|privat|geheim|"
    rf"vertraulich){_END}"
)
_KEEP_SO = re.compile(r"\W*(?:short|simple|brief|friendly|formal|clear|as it is|as is)")
_THEN_NOT = re.compile(
    r"[^.!?\n]*[.!?]\s+(?:please |bitte )?(?:do not|don['\u2019]?t|never|nicht|nie)[^.!?\n]*"
    r"\b(?:it|them|that|this|file|sie|es|diese|datei)\b"
)
_WITHOUT_THAT = re.compile(r"^\W*(?:without|ohne)\b[^,]*,")


def _is_left_out(before: str, after: str) -> bool:
    """Whether a file is named so that it is not used."""
    # A list belongs to the line above it, and the dot of "e.g." ends nothing.
    before = re.sub(r"\s*\n\s*[-*\u2022]\s*", " ", before[-400:])
    sentence = re.split(r"(?<!\b\w)[.!?](?:\s|$)|[;\n]", before)[-1]
    if _ALL_BUT.search(sentence):
        return True
    # "Do not change the layout, but use a.md", "Without changing the meaning, shorten a.md".
    same = _WITHOUT_THAT.sub("", re.split(r"\b(?:but|aber|sondern)\b", sentence)[-1])
    if _KEEPS_OUT.search(_NO_LIMIT.sub(" ", same)):
        return True
    if re.search(r"\b(?:keep|halte|behalte)\b[^,]*$", same) and not _KEEP_SO.match(after):
        return True
    rest = re.split(r"[.!?](?:\s|$)|[,;\n]|\b(?:and|but|und|aber)\b", after[:100])[0]
    return _KEPT_OUT.match(rest) is not None or _THEN_NOT.match(after[:300]) is not None


# A clear no about a file, and nothing else. In doubt this is no refusal: a flyer "from orders.csv"
# that is written without the orders helps nobody. Longer lists were tried, and each of them took
# ordinary requests for a refusal: "sales.csv, do not show the legend", "a.py does not send mails".
_USE = (
    r"(?:use|using|used|read|reading|open|opening|opened|show|showing|shown|send|sending|sent|"
    r"share|sharing|shared|include|including|included|quote|quoting|quoted|"
    r"look(?:ing)? (?:at|into)|"
    r"take|taking|taken|upload|uploading|uploaded|publish|published|print|"
    r"printed|display|displayed|disclose|disclosed|reveal|revealed|copy|copied|pass on|seen|"
    r"benutzen|benutze|benutzt|verwenden|verwende|verwendet|nutzen|nutze|nimm|nehmen|zeigen|zeige|"
    r"gezeigt|lesen|lies|gelesen|senden|sende|gesendet|schicken|schicke)"
)
# Between the verb and the name: only what belongs to the name, and other names before it.
_THE = (
    r"(?:(?:the|my|our|any|anything|data|numbers|rows|values|file|table|from|in|of|die|der|das|"
    r"den|daten|zahlen|aus|von|(?:[\w/.-]+\.\w{1,8},?)|and|or|nor|und|oder) )*"
)
_DO_NOT = (
    r"(?:^|[,;:(\u2013-] ?|\b(?:please|and|but|also|just|bitte|und|aber) )"
    r"(?:do not|don['\u2019]?t|never|you must not|you mustn['\u2019]?t|not) (?:ever |please )?"
)
_PRIVATELY = r"(?:private|confidential|secret|off limits|privat|geheim|vertraulich)"
_MAC = r"(?:here|on (?:this|the|my) (?:mac|computer|laptop)|hier)"
_MORE_NAMES = r"(?:(?:, ?| and | or |, and | und | oder )[\w/.-]+\.\w{1,8})*"
_REFUSED_BEFORE = re.compile(
    rf"{_DO_NOT}{_USE} {_THE}$|"
    rf"\b(?:nobody|no one|niemand) (?:may|should|must|darf|soll) {_USE.replace('seen', 'see')} "
    rf"{_THE}$|"
    rf"\b(?:without|except|except for|instead of|rather than|apart from|aside from|neither|ohne|"
    rf"ausser|statt)(?: {_USE})? {_THE}$|"
    # "Exclude rows from sales.csv where the amount is 0" is work with that file.
    r"\b(?:excluding|exclude|ignore|skip|omit|leave out) (?:(?:the|my|our|file|table) )*$|"
    rf"\b(?:everything|anything|all) but {_THE}$|"
    r"\btell (?:anyone|anybody|people) what is in $"
)
_REFUSED_AFTER = re.compile(
    rf"{_MORE_NAMES}[ ,:]*(?:"
    rf"(?:must|should|may|shall) (?:not|never) be {_USE}\b|(?:is|are) not to be {_USE}\b|"
    rf"(?:must|should|may) (?:not|never) leave\b|"
    rf"(?:(?:that|which) )?(?:is|are|stays?|ist|bleibt) (?:strictly |very |streng )?{_PRIVATELY}\b|"
    rf"[(\u2013-]* ?{_PRIVATELY}(?=\s*(?:[.,;!?)]|$))|"
    rf"(?:has to |must )?stays? {_MAC}\b|(?:is|are) (?:only |just )?for me\b|"
    rf"(?:do not|don['\u2019]?t|never) {_USE}(?=\s*(?:[.,;!?)]|$))|"
    rf"(?:darf |soll |bitte )(?:bitte )?nicht {_USE}\b|weg(?=\s*(?:[.,;!?)]|$)))"
)
_IT = r"(?:it|them|(?:the|this|that|these|those) (?:file|table|data)|sie|die (?:datei|tabelle))"
# "Read orders.csv, but do not show it to anybody". "Do not change it" is no such thing.
_REFUSED_LATER = re.compile(
    # Right after the name. Further on, "do not include it" can mean a row or a logo.
    rf"[ .,;:!()\u2013-]*(?:(?:please|and|but) )*"
    rf"(?:do not|don['\u2019]?t|never) {_USE} (?:from )?{_IT}\b|"
    rf"[^\n]{{0,120}}?(?:\bkeep {_IT} (?:{_PRIVATELY}|to yourself|{_MAC})\b|"
    rf"\b{_IT} (?:is|stays|must stay|has to stay) (?:strictly |very )?(?:{_PRIVATELY}|{_MAC})\b)"
)
_KEEPS = re.compile(rf"\b(?:keep|leave|halte|lass) {_THE}$")
_KEPT_HERE = re.compile(
    rf"{_MORE_NAMES}[ ,]*(?:{_PRIVATELY}|to yourself|{_MAC}|hidden|out|aside|alone|away|weg)\b"
)


# Of a text. "Do not copy menu.md word for word" and "do not publish post.md yet" are wishes about
# the work with it.
_TEXT_BEFORE = re.compile(
    rf"\b(?:nobody|no one|niemand) (?:may|should|must|darf|soll) "
    rf"(?:see|read|sehen|lesen) {_THE}$"
)
_TEXT_AFTER = re.compile(
    rf"[ ,:]*(?:(?:(?:that|which) )?(?:is|stays?|ist|bleibt) (?:strictly |very |streng )?"
    rf"{_PRIVATELY}|must (?:not|never) leave)\b"
)


def _is_refused(before: str, after: str, *, text: bool = False, table: bool = False) -> bool:
    """Whether the words around the name of a file clearly say that nobody may use or show it."""
    before = re.sub(r"\s*\n\s*[-*\u2022]\s*", " ", before[-400:])
    sentence = re.split(r"(?<!\b\w)[.!?](?:\s|$)|[;\n]", before)[-1].lstrip()
    if _KEEPS.search(sentence) and _KEPT_HERE.match(after):
        # "Leave package.json alone" means not to change it, "leave orders.csv alone" hands off.
        if table or not re.match(rf"{_MORE_NAMES}[ ,]*alone\b", after):
            return True
    if text:
        return bool(_TEXT_BEFORE.search(sentence) or _TEXT_AFTER.match(after[:120]))
    return any((
        _REFUSED_BEFORE.search(sentence), _REFUSED_AFTER.match(after[:120]),
        _REFUSED_LATER.match(after[:200]),
    ))  # fmt: skip


def _sounds(name: str) -> bool:
    """Whether the name of a file, or of a folder that it is in, sounds private."""
    path = PurePosixPath(name)
    kind, folders = path.suffix.lower(), [part.casefold() for part in path.parts[:-1]]
    if kind == ".sql" and "migrations" in folders:
        return False
    if kind in {".html", ".htm"}:
        # "templates/customers/list.html" is a page of a program, "private/app/a.html" is not.
        folders = folders[: next((n for n, f in enumerate(folders) if f in _PAGES_IN), None)]
    text = kind in _TEXTS | _TABLES | {".csv", ".tsv", ".doc", ".rtf", ".odt"}
    if not text or path.stem.casefold() == "readme" or kind in {".html", ".htm"}:
        folders = [part for part in folders if part not in _OF_CODE]
    return any(_PRIVATE.search(part) for part in [path.name, *folders])


def is_named(name: str, wish: str, *, refusals: bool = True) -> bool:
    """Whether the words of a wish name this file, by its name or as "the sales table".

    Without ``refusals`` it is an alarm: then "do not show salaries.md" names it all the same.
    """
    path, words = PurePosixPath(name), wish.casefold()
    stem = re.escape(path.stem.casefold())
    # "For our customers" does not name customers.csv, but "the customers table" does. "How we
    # protect customer data" is about something else, so for what sounds private that is no name.
    private = _sounds(name)
    kinds = "files?|tables?|lists?|spreadsheet|csv|json" + ("" if private else "|data")
    named = re.finditer(
        rf"(?<![\w.]){re.escape(path.name.casefold())}(?!\w)|\b{stem}[ -](?:{kinds})\b|"
        rf"\b(?:file|table|csv|json{'' if private else '|data'}) {stem}"
        rf"(?:{re.escape(path.suffix.lower())})?(?!\w)",
        words,
    )
    if not private and is_code(name) and path.suffix.lower() not in _HOLDS_DATA:
        return next(named, None) is not None  # "Do not use legacy.py": do not build on it.
    text = not private and not _holds_rows(name)
    table = path.suffix.lower() in _TABLES | {".csv", ".tsv"}
    # One after the other, and only what the rules look at: a log can name a file a thousand times.
    around = ((words[max(0, hit.start() - 400) : hit.start()], words[hit.end() : hit.end() + 300])
              for hit in named)  # fmt: skip
    # "Make a flyer. Do not use orders.csv" released that table.
    return any(
        not (refusals and _is_refused(before, after, text=text, table=table))
        and not (private and _is_left_out(before, after))
        for before, after in around
    )


def _holds_rows(name: str) -> bool:
    """Whether it is neither a program nor a text nor a part of a page, by its name."""
    kind = PurePosixPath(name).suffix.lower()
    return kind in _HOLDS_DATA or not (is_code(name) or kind in _OF_A_PAGE | _TEXTS | {""})


def is_refused(name: str, words: str) -> bool:
    """Whether the person names this file, and only to say that nobody may use or show it."""
    if PurePosixPath(name).stem.casefold() not in words.casefold():
        return False  # Asked about every file of a project, and nearly all of them end here.
    return is_named(name, words, refusals=False) and not is_named(name, words)


_BUILD_FILES = frozenset(
    "package.json package-lock.json pyproject.toml setup.cfg tox.ini pytest.ini tsconfig.json "
    "pom.xml androidmanifest.xml strings.xml sitemap.xml "
    "composer.json cargo.toml .agentos.json .pre-commit-config.yaml .prettierrc.json "
    "mkdocs.yml application.yml application.yaml application.properties".split()
)


def says_how_it_is_built(name: str) -> bool:
    """``pyproject.toml`` holds no data of anybody, other than ``customers.json``."""
    known = PurePosixPath(name).name.casefold()
    return known in _BUILD_FILES and (known.startswith("application.") or not _sounds(name))


def texts_to_name(root: Path, wish: str) -> list[str]:
    """Texts of the project whose names a free model may read. A name can be private in itself."""
    return [
        name
        for name in project_files(root)
        if PurePosixPath(name).suffix.lower() in _TEXTS and may_be_shown(name, wish)
    ]


def may_be_shown(name: str, wish: str) -> bool:
    """Whether a file may go to a model for a task that is not about code.

    What sounds private, and tables, only if the wish names them.
    """
    if is_named(name, wish):
        return True
    data = PurePosixPath(name).suffix.lower() in _DATA | _TABLES
    # Whatever it is, the person says not to use it: "Do not use orders.dat".
    return not (data or _sounds(name) or is_refused(name, wish))


def sounds_private(name: str, wish: str) -> bool:
    """Whether the name of a file sounds private and the person has not named it.

    ``client.py`` is a program and holds nothing of a client.
    """
    kind = PurePosixPath(name).suffix.lower()
    holds_nothing = (is_code(name) and kind not in _HOLDS_DATA) or kind in _LOOKS
    holds_nothing = holds_nothing or says_how_it_is_built(name)
    return not holds_nothing and _sounds(name) and not is_named(name, wish)


def needs_a_word(name: str, words: str) -> bool:
    """Whether what a page shows of this file stays here until the person names the file.

    A page reads a table by itself, so its rows get out without anybody having named it.
    """
    if is_named(name, words):
        return False
    # Also "application.yml": no page needs it, and it can hold a password.
    return PurePosixPath(name).suffix.lower() not in _OF_A_PAGE or sounds_private(name, words)


def how_to_release(name: str, words: str) -> str:
    """What the person can write so that a file may be shown."""
    if PurePosixPath(name).name.casefold() in words.casefold():
        end = "at the end of your request if it may be shown"
        return f'your request seems to leave it out. Write "Use {name}." {end}'
    return "name that file in your request if it may be shown"


def fact_files(root: Path, *, wish: str = "", limit: int = 6) -> list[str]:
    """Text files that a text should agree with: rules and facts first, then short ones.

    Files with data count if ``wish``, the words of the person and the plan, names them.
    """
    found = []
    for name in project_files(root):
        path = PurePosixPath(name)
        kind = path.suffix.lower()
        named = kind in _DATA and is_named(name, wish)
        if _sounds(name) and not is_named(name, wish):
            continue  # Whoever needs it can be told its name.
        if _hidden(name) or not (kind in _TEXTS or named):
            continue
        try:
            size = (root / name).stat().st_size
        except OSError:
            continue
        if 0 < size <= MAX_FACT_BYTES and readable(root, name) is not None:
            found.append((_RULES.search(path.name) is None, len(path.parts), size, name))
    return [name for *_order, name in sorted(found)[:limit]]


def readable(root: Path, name: str) -> Path | None:
    """The file, if it may be shown to a model: inside the folder, no link, and no secret."""
    decision = SafeFilePolicy().evaluate(root, name, FileOperation.READ, FilePolicyConfig())
    path = root / name
    linked = any((root / part).is_symlink() for part in [name, *map(str, Path(name).parents)][:-1])
    if not decision.allowed or linked or not path.is_file():
        return None
    return path


def text_of(root: Path, name: str) -> str | None:
    path = readable(root, name)
    try:
        return path.read_text(encoding="utf-8") if path is not None else None
    except (OSError, UnicodeDecodeError):
        return None


def facts_by_file(root: Path, *, wish: str = "", limit: int = 6000) -> dict[str, str]:
    """The files that hold rules and facts, as far as there is room. With their own lines."""
    found: dict[str, str] = {}
    left = limit
    for name in fact_files(root, wish=wish):
        text = text_of(root, name) or ""
        size = len(text.strip())
        if size and size <= left:
            found[name] = text
            left -= size
    return found


def facts_shown(root: Path, *, wish: str = "", limit: int = 6000) -> str:
    """The text of these files, for whoever writes or checks something."""
    found = facts_by_file(root, wish=wish, limit=limit)
    return "\n\n".join(f"--- {name} ---\n{text.strip()}" for name, text in found.items())


def facts_and_rest(root: Path, *, wish: str, limit: int = 9000) -> tuple[str, list[str]]:
    """What a lead needs to know before it plans, and the files that it was not shown.

    Of a table that the person names, the beginning is enough: a program reads all of it.
    """
    parts, rest, left = [], [], limit
    found = fact_files(root, wish=wish, limit=200)
    wanted = [n for n in found if _RULES.search(PurePosixPath(n).name) or is_named(n, wish)]
    # A few others show the tone. What sounds private is left out of ``found`` and only named.
    others = [name for name in found if name not in wanted][:MAX_OTHERS]
    chosen = [name for name in found if name in wanted or name in others]
    for name in chosen:
        text = (text_of(root, name) or "").strip()
        lines = text.splitlines()
        if len(text) > min(left, 3000) and PurePosixPath(name).suffix.lower() in _DATA:
            text = "\n".join(lines[:6])[:1500]
            text += f"\n[only the beginning, {len(lines)} lines in all]"
        if text and len(text) <= left:
            parts.append(f"--- {name} ---\n{text}")
            left -= len(text)
        elif text:
            rest.append(name)
    for name in project_files(root):
        kind = PurePosixPath(name).suffix.lower()
        if name in chosen or _hidden(name):
            continue
        if kind in _TEXTS | _DATA or is_code(name):
            rest.append(name)
    return "\n\n".join(parts), rest


def all_facts(root: Path) -> str:
    """The text of the project's files, to see whether a number in a new text has a source.

    It stays here and is shown to nobody, so files with data count without being named.
    """
    names = [
        name
        for name in project_files(root)
        if PurePosixPath(name).suffix.lower() in _TEXTS | _DATA and not _hidden(name)
    ]
    return "\n".join(
        text_of(root, name) or ""
        for name in names[:60]
        if (root / name).is_file() and (root / name).stat().st_size <= MAX_FACT_BYTES
    )


def about_programs(root: Path) -> str:
    """The programs that AgentOS can start here after a yes, with the packages that help."""
    env = SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION)
    path = env.get("PATH", "")
    lines = []
    for name in _PROGRAMS:
        found = shutil.which(name, path=path)
        if found is None:
            continue
        packages = _packages(Path(found), env) if name == "python3" else []
        lines.append(f"- {name}" + _with(packages, name == "python3"))
    for folder in (".venv", "venv"):
        own = root / folder / "bin" / "python"
        if own.exists():
            lines.append(f"- {own}" + _with(_packages(own, env), True))
    return (
        "Programs that can run here, after the person says yes. Each Python has only the packages "
        "named beside it, so start the one that has what you need, by the name given here:\n"
        + "\n".join(lines)
    )


def _with(packages: list[str], python: bool) -> str:
    if not python:
        return ""
    return f" (packages: {', '.join(packages)})" if packages else " (standard library only)"


def _packages(python: Path, env: dict[str, str]) -> list[str]:
    """The packages that this Python has and that really start, under their import names."""
    folders = [python.parent.parent, python.resolve().parent.parent]
    versions: dict[str, str] = {}
    for folder in dict.fromkeys(folders):
        for site in folder.glob("lib/python3*/site-packages"):
            for info in site.glob("*.dist-info"):
                name, _, version = info.name.removesuffix(".dist-info").partition("-")
                if known := _USEFUL.get(name.lower().replace(".", "_")):
                    versions[known] = version
    there = sorted(versions)
    # A package can be there and still not start, for example after an update of another one.
    works = working_packages(python, there, env)
    # Models know old versions best, so they have to be told which one this is.
    return [f"{name} {versions[name]}".strip() for name in (there if works is None else works)]


# What small models still write as it was years ago: package, first version, what changed.
_CHANGED = (
    ("PIL", 10, "ImageDraw.textsize and ImageFont.getsize are gone: use draw.textbbox((0, 0), "
     "text, font=font). Image.ANTIALIAS is gone: use Image.LANCZOS."),
    ("numpy", 2, "np.float_, np.product and np.trapz are gone: use np.float64, np.prod, "
     "np.trapezoid."),
    ("pandas", 2, "DataFrame.append is gone: use pd.concat."),
    ("moviepy", 2, "moviepy.editor is gone: import from moviepy. subclip is now subclipped, "
     "set_audio with_audio, resize resized."),
    ("openpyxl", 3, "get_sheet_by_name is gone: use workbook[name]."),
)  # fmt: skip


def changed_since(packages: list[str]) -> str:
    """What is different in these packages, as ``name version``, from what models remember."""
    versions = dict(item.partition(" ")[::2] for item in packages)
    notes = [
        f"- {name} {versions[name]}: {what}"
        for name, first, what in _CHANGED
        if (major := versions.get(name, "").split(".")[0]).isdigit() and int(major) >= first
    ]
    if "plotly" in versions and "kaleido" not in versions:
        notes.append("- plotly can save no picture here (kaleido is missing): draw with another.")
    return "\nMind this:\n" + "\n".join(notes) if notes else ""


SAFE_PATH = SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION).get("PATH", "")


def python_of(program: str) -> Path | None:
    """The Python that ``program`` names, if it is one."""
    found = program if "/" in program else shutil.which(program, path=SAFE_PATH)
    path = Path(found) if found else None
    return path if path is not None and path.name.startswith("python") and path.exists() else None


def packages_of(python: Path) -> list[str]:
    return _packages(python, SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION))

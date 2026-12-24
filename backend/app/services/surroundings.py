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
_DATA = frozenset(".csv .tsv .json .yaml .yml .toml .ini".split())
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
        or (kind in _LARGE_DATA and _is_named(name, wish))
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
_PRIVATE = re.compile(
    r"diar(?:y|ies)|journal|salar|payroll|private|personal|confidential|secret|medical|health|"
    r"\btax|bank|invoice|contract|resume|\bcv\b|applica(?:tion|nt)|customer|client|password|intern(?:al)?\b",
    re.I,
)


def _is_named(name: str, wish: str) -> bool:
    """Whether the words of a wish name this file, by its name or as "the sales table"."""
    path, words = PurePosixPath(name), wish.casefold()
    stem = re.escape(path.stem.casefold())
    # "For our customers" does not name customers.csv, but "the customers table" does.
    return (
        re.search(
            rf"(?<![\w.]){re.escape(path.name.casefold())}(?!\w)|"
            rf"\b{stem}[ -](?:files?|tables?|lists?|data|spreadsheet|csv|json)\b|"
            rf"\b(?:file|table|data|csv|json) {stem}\b",
            words,
        )
        is not None
    )


def may_be_shown(name: str, wish: str) -> bool:
    """Whether a file may go to a model for a task that is not about code.

    What sounds private, and tables, only if the wish names them.
    """
    data = PurePosixPath(name).suffix.lower() in _DATA
    return _is_named(name, wish) or not (data or _PRIVATE.search(name))


def fact_files(root: Path, *, wish: str = "", limit: int = 6) -> list[str]:
    """Text files that a text should agree with: rules and facts first, then short ones.

    Files with data count if ``wish``, the words of the person and the plan, names them.
    """
    found = []
    for name in project_files(root):
        path = PurePosixPath(name)
        kind = path.suffix.lower()
        named = kind in _DATA and _is_named(name, wish)
        if _PRIVATE.search(name) and not _is_named(name, wish):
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


def facts_shown(root: Path, *, wish: str = "", limit: int = 6000) -> str:
    """The text of the files that hold rules and facts, as far as there is room."""
    parts, left = [], limit
    for name in fact_files(root, wish=wish):
        text = (text_of(root, name) or "").strip()
        if text and len(text) <= left:
            parts.append(f"--- {name} ---\n{text}")
            left -= len(text)
    return "\n\n".join(parts)


def facts_and_rest(root: Path, *, wish: str, limit: int = 9000) -> tuple[str, list[str]]:
    """What a lead needs to know before it plans, and the files that it was not shown.

    Of a table that the person names, the beginning is enough: a program reads all of it.
    """
    parts, rest, left = [], [], limit
    found = fact_files(root, wish=wish, limit=200)
    wanted = [n for n in found if _RULES.search(PurePosixPath(n).name) or _is_named(n, wish)]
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

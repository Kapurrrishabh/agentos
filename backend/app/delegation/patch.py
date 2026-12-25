"""Patch proposals: how a model without file access does real coding work.

A free model names exact changes. AgentOS checks them against the files, applies them only inside
the scope of the task and only in its separate worktree, and a senior agent reviews the result
before a person decides. The model itself never gets write access.
"""

from __future__ import annotations

import ast
import difflib
import json
import os
import re
import tempfile
import tomllib
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.security.file_policy import FileOperation, FilePolicyConfig, SafeFilePolicy, steers
from app.security.redaction import REDACTED_MARKER, SecretRedactor

MAX_EDITS = 12
MAX_TOGETHER = 8  # Workers whose changes are applied as one.
# The least room for an answer. It gets all that the question leaves of a request, up to the most.
PATCH_ANSWER_TOKENS = 3000
LEAST_ANSWER_TOKENS = 1500
MOST_ANSWER_TOKENS = 5000
MAX_FILE_BYTES = 200_000
# Shown to the model. Small models follow an example better than a schema.
PATCH_EXAMPLE: dict[str, object] = {
    "summary": "<what is changed and why, in one or two sentences>",
    "edits": [
        {
            "path": "src/existing.py",
            "old_text": "<lines copied exactly from the file, enough to occur only once>",
            "new_text": "<the same lines with your change>",
        },
        {"path": "tests/test_new.py", "old_text": "", "new_text": "<a whole new file>"},
        {"path": "tests/test_old.py", "add_to_end": True, "new_text": "<lines to add to the end>"},
    ],
}
PATCH_TASK = (
    "\nMake the change yourself, as a patch: complete code, no description of it. Copy old_text "
    "exactly from the file. An empty old_text creates a new file. To add to a file, such as more "
    "tests, use add_to_end. You cannot run anything, so do not say that you did. Before you "
    "answer, go through all of what the person asked for, rule by rule: your files have to do each "
    "rule that is about them exactly as it is written."
)

# The same for anything that is no program.
MAKE_TASK = (
    "\nWrite the result itself, complete and ready to use, as a patch: not a description of it and "
    "no comments about it. An empty old_text creates a new file. To change a file that exists, "
    "copy old_text exactly from it. Use only facts from the request and the files. What you do "
    "not know, leave out. A text for people says what is special here, such as why something was "
    "made, if the facts tell it, and has no stock phrases like 'we are excited' or 'best of all'. "
    "It ends with a question only if one is asked for, and then with a real one that the reader "
    "would like to answer. If there is no room for all facts, first comes what the readers need to "
    "take part or to use it: when, where, the price, how to get there, who may come, and what "
    "happens if something changes, such as rain. Who made it comes after that."
)


def about_files(names: list[str]) -> str:
    """What two kinds of files need that nobody asks for. A rule for posts spoiled both of them."""
    kinds = {PurePosixPath(name).name.lower() for name in names}
    said = ""
    if any(name.startswith("readme.") for name in kinds):
        said += (
            "\nThe README is a guide: it explains how to install and start the program, and each "
            "command, option and rule that the request names. It has no question for the reader."
        )
    if "pyproject.toml" in kinds:
        said += (
            '\npyproject.toml has a name, a version such as "0.1.0" and a build system, so that '
            "`pip install .` works, and that also brings along files that are no code."
        )
    return said


_TEXT = {"type": "string"}
PATCH_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "summary": _TEXT,
        "edits": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "path": _TEXT,
                    "old_text": _TEXT,
                    "new_text": _TEXT,
                    "add_to_end": {"type": "boolean"},
                },
                "required": ["path", "new_text"],
            },
        },
    },
    "required": ["summary", "edits"],
}


class Edit(BaseModel):
    model_config = ConfigDict(extra="ignore")

    path: str = Field(min_length=1, max_length=500)
    old_text: str = ""
    new_text: str
    # Put after all that is there. Copying the last lines of a long file is where models slip.
    add_to_end: bool = False


class PatchProposal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = ""
    edits: list[Edit] = Field(min_length=1, max_length=MAX_EDITS * MAX_TOGETHER)


_LOOKALIKES = str.maketrans(
    {
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2212", "-"),
        **dict.fromkeys("\u00a0\u2007\u2009\u202f", " "),
        **dict.fromkeys("\u2018\u2019", "'"),
        **dict.fromkeys("\u201c\u201d", '"'),
    }
)


class PatchError(ValueError):
    """The proposal cannot be applied. Says why, so that the model can correct it."""


def read_patch(reply: object) -> PatchProposal | None:
    try:
        return PatchProposal.model_validate(reply)
    except ValidationError:
        return None


def syntax_problem(path: str, text: str) -> str | None:
    try:
        if path.endswith(".py"):
            ast.parse(text)
        elif path.endswith(".json"):
            json.loads(text)
        elif path.endswith(".toml"):
            tomllib.loads(text)
    except SyntaxError as exc:
        return f"line {exc.lineno}: {exc.msg}"
    except MemoryError:  # That is what Python says about thousands of levels in each other.
        return "it is nested too deeply"
    except (ValueError, RecursionError) as exc:
        return str(exc)[:200]
    return None


def _defined_twice(path: str, before: str, after: str) -> str | None:
    """A function or class that this change leaves in a Python file a second time.

    A senior replaced the beginning of a file with all of its new text, and the old one stayed
    below. It counted, eighteen tests failed, and two more sessions were paid for.
    """
    if not path.endswith(".py"):
        return None

    def places(text: str) -> dict[str, list[int]]:
        found: dict[str, list[int]] = {}
        for node in ast.parse(text).body:
            # With a decorator it can be meant, as for the forms of an overloaded function.
            if (
                isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                and not node.decorator_list
                and node.name != "_"
            ):
                found.setdefault(node.name, []).append(node.lineno)
        return found

    try:
        known = places(before)
    except (SyntaxError, ValueError, RecursionError):
        known = {}
    for name, lines in places(after).items():
        if len(lines) > max(1, len(known.get(name, []))):
            return (
                f"{name} twice, in lines {lines[0]} and {lines[-1]}, and the later one counts. "
                "Take the old text out as well. To write the file anew, give its whole text once."
            )
    return None


def _plain(line: str) -> str:
    """A line as it is meant: some models write other hyphens, spaces and quotes than they read."""
    return line.translate(_LOOKALIKES).rstrip()


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _replace_alike(text: str, edit: Edit) -> str | None:
    """Replace the one place whose lines are the same but for lookalikes and a shift to the side.

    ``None`` if there is no such place, or more than one. The result is still checked and reviewed.
    """
    old = [_plain(line) for line in edit.old_text.strip("\n").splitlines()]
    lines = text.splitlines()
    plain = [_plain(line) for line in lines]
    words = [line.strip() for line in old]
    places = [
        start
        for start in range(len(lines) - len(old) + 1)
        if [line.strip() for line in plain[start : start + len(old)]] == words
    ]
    if len(places) != 1 or not any(words):
        return None
    start = places[0]
    shifts = {
        _indent(line) - _indent(meant)
        for line, meant in zip(plain[start : start + len(old)], old, strict=True)
        if meant.strip()
    }
    if len(shifts) != 1:
        return None  # The lines are nested differently, so this is not the same code.
    shift = shifts.pop()
    new = edit.new_text.strip("\n").splitlines() if edit.new_text.strip() else []
    if shift < 0 and any(line.strip() and _indent(line) < -shift for line in new):
        return None
    moved = [
        line if not line.strip() else (" " * shift + line if shift > 0 else line[-shift:])
        for line in new
    ]
    end = "\n" if text.endswith("\n") else ""
    return "\n".join([*lines[:start], *moved, *lines[start + len(old) :]]) + end


def new_contents(
    root: Path, proposal: PatchProposal, write_patterns: tuple[str, ...] | None = None
) -> dict[str, tuple[str | None, str]]:
    """The files after the patch, as path to (before, after). Nothing is written.

    Without ``write_patterns`` the scope is not known yet. Then only the rules that hold for every
    task apply: inside the project, no secrets, nothing of Git.
    """
    # Imported here, because the research package itself needs the workers.
    from app.research.browser import detect_prompt_injections

    policy = FilePolicyConfig(allowed_write_patterns=write_patterns or ("**",))
    result: dict[str, tuple[str | None, str]] = {}
    for edit in proposal.edits:
        if not edit.path.isprintable():
            raise PatchError("A path holds characters that cannot be shown.")
        decision = SafeFilePolicy().evaluate(root, edit.path, FileOperation.WRITE, policy)
        if not decision.allowed or decision.resolved_path is None:
            raise PatchError(f"{edit.path} may not be changed: {decision.reason}")
        target = Path(decision.resolved_path)
        name = target.relative_to(root.resolve()).as_posix()
        if steers(edit.path) or steers(name):  # A link inside the project has two names.
            raise PatchError(
                f"{edit.path} may not be changed by a free model: such a file steers an agent or "
                "runs by itself."
            )
        if name not in result:
            before = None
            if target.exists():
                if not target.is_file() or target.stat().st_size > MAX_FILE_BYTES:
                    raise PatchError(f"{name} cannot be changed this way.")
                try:
                    before = target.read_bytes().decode("utf-8")
                except UnicodeDecodeError:
                    raise PatchError(f"{name} is not a text file.") from None
                if "\r\n" in before:
                    raise PatchError(f"{name} uses Windows line ends.")
            result[name] = (before, before or "")
        before, now = result[name]
        if edit.add_to_end and now.strip():
            gap = "\n\n\n" if name.endswith(".py") else "\n\n"
            after = f"{now.rstrip()}{gap}{edit.new_text.strip(chr(10))}\n"
        elif not edit.old_text.strip():
            if now.strip():
                raise PatchError(
                    f"{name} exists. Give the exact old_text that you replace, or set add_to_end."
                )
            after = edit.new_text if edit.new_text.endswith("\n") else f"{edit.new_text}\n"
        else:
            count = now.count(edit.old_text)
            if count == 0:
                edit = _without_half_a_line(now, edit)
                count = now.count(edit.old_text)
            if count == 1:
                after = now.replace(edit.old_text, edit.new_text)
            elif count == 0 and (close := _replace_alike(now, edit)) is not None:
                after = close
            else:
                raise PatchError(
                    f"old_text occurs {count} times in {name}. Copy it exactly from the file, "
                    "with enough lines that it occurs once."
                )
        if REDACTED_MARKER in after and REDACTED_MARKER not in now:
            raise PatchError(f"{name} would lose a value that AgentOS hides.")
        result[name] = (before, after)
    changed = {name: pair for name, pair in result.items() if pair[0] != pair[1]}
    if not changed:
        raise PatchError(NOTHING_NEW)
    for name, (before, after) in changed.items():
        if any(name.startswith(f"{other}/") for other in changed):
            raise PatchError(f"{name} cannot be a file and a folder.")
        if (problem := syntax_problem(name, after)) is not None:
            raise PatchError(f"{name} would be broken, {problem}")
        if (twice := _defined_twice(name, before or "", after)) is not None:
            raise PatchError(f"{name} would define {twice}")
        # The senior has to see every line, so nothing may be in it that would be hidden from it.
        known = set((before or "").splitlines())
        added = "\n".join(line for line in after.splitlines() if line not in known)
        if detect_prompt_injections(added):
            raise PatchError(f"{name} would hold text that reads like an instruction to an AI.")
        # With a "+" too, as the diff shows them: what is hidden there, no senior can review.
        as_shown = "\n".join(f"+{line}" for line in added.splitlines())
        if any(SecretRedactor().redact_text(part) != part for part in (added, as_shown)):
            raise PatchError(f"{name} would hold something that looks like a secret.")
    return changed


def _without_half_a_line(now: str, edit: Edit) -> Edit:
    """Leave out the beginning of the next line that a model copied on both sides.

    Only if the file really goes on with these words right there. Anything else that does not
    match is refused: with fewer lines it could fit in the wrong place.
    """
    old, _, half = edit.old_text.rpartition("\n")
    new, _, same = edit.new_text.rpartition("\n")
    if not old.strip() or not half.strip() or half != same or now.count(f"{old}\n") != 1:
        return edit
    following = now[now.index(f"{old}\n") + len(old) + 1 :]
    if not following.lstrip(" \t").startswith(half.strip()):
        return edit
    return edit.model_copy(update={"old_text": old, "new_text": new})


def with_exact_text(reply: object, shown: dict[str, str]) -> object:
    """Let a model write a whole file anew, if it was shown all of it.

    The old text is then all of that file, so the usual rules apply to the change.
    """
    if not isinstance(reply, dict) or not isinstance(reply.get("edits"), list):
        return reply
    edits = [
        {**edit, "old_text": shown[edit["path"]]}
        if isinstance(edit, dict)
        and isinstance(edit.get("path"), str)
        and not str(edit.get("old_text") or "").strip()
        and not edit.get("add_to_end")
        and shown.get(edit["path"], "").strip()
        else edit
        for edit in reply["edits"]
    ]
    return {**reply, "edits": edits}


# The same model that wrote a program right in a plain block made slips in every second one that it
# had to pack into JSON, where each line end and each quote is written in another way.
FILES_CONTRACT = (
    "The whole text of each of your files, and nothing else. For each one a line `FILE: path`, "
    "then the text in one code block, then a line `END FILE`. Write it exactly as it stands in the "
    "file: no JSON, nothing escaped, nothing left out or shortened."
)
NOTHING_NEW = "The patch changes nothing."
MAX_WHOLE_REPAIR = 9_000  # Characters. A longer file is repaired with edits.
_FILE_LINE = re.compile(r"^[#* \t]*FILE:[ \t]*[`*]*([^\s`*]+)[`*]*[ \t]*$", re.I | re.M)
_END_LINE = re.compile(r"^[#*` \t]*END[ _]FILE[`* \t]*$", re.M)
_FENCE = re.compile(r"[ \t]*(`{3,})([^`]*)")


def _there(root: Path, path: str) -> str:
    """The file as it is, so that a whole new text can take its place. Nothing outside of root."""
    target = root / path
    try:
        inside = target.resolve().is_relative_to(root.resolve()) and not target.is_symlink()
        return target.read_text(encoding="utf-8") if inside and target.is_file() else ""
    except (OSError, UnicodeDecodeError, ValueError):
        return ""


def whole_files(text: str, only: list[str], *, cut: bool = False) -> list[tuple[str, str]]:
    """The files of an answer that came to their end, also if the answer itself was ``cut`` off."""
    found, at = [], 0
    while head := _FILE_LINE.search(text, at):
        end = _END_LINE.search(text, head.end())
        if end is None:
            break
        at = end.end()
        between = [item[1] for item in _FILE_LINE.finditer(text, head.end(), end.start())]
        if any(name in only and name != head[1] for name in between):
            # One end for several files. The first one would have swallowed the others.
            found += _named(text[head.start() : end.start()])
            continue
        # Between the two, a line "File: x" or a block belongs to the file.
        lines = text[head.end() : end.start()].strip("\n").split("\n")
        while lines and not lines[0].strip():
            lines = lines[1:]
        while lines and not lines[-1].strip():
            lines = lines[:-1]
        if len(lines) > 1 and _FENCE.fullmatch(lines[0].rstrip()):
            last = _FENCE.fullmatch(lines[-1].rstrip())
            lines = lines[1:-1] if last is not None else lines[1:]
        found.append((head[1], "\n".join(lines)))
    # The end was forgotten once, mostly after the last file. If the answer was cut off, nobody can
    # tell that from a guide that stops in the middle of an example.
    return found + (_named(text[at:]) if found and not cut else [])


def _named(text: str) -> list[tuple[str, str]]:
    """Files without an end of their own. A guide with blocks inside is not told apart then."""
    blocks = _blocks(text)
    guides = any(
        name is not None and PurePosixPath(name).suffix.lower() in {".md", ".rst"}
        for name, _said in blocks
    )
    if guides and any(name is None for name, _said in blocks):
        return []  # What came after its first inner block would be lost.
    return [(name, said) for name, said in blocks if name is not None]


def files_reply(text: str, root: Path, only: list[str]) -> dict[str, object] | None:
    """An answer of whole files as a patch, or ``None`` if it has another form, such as JSON."""
    named = whole_files(text, only) or _named(text)
    blocks = [] if named or len(only) != 1 else _blocks(text)
    if blocks and all(name is None for name, _said in blocks):
        longest = max((said for _path, said in blocks), key=len)
        guide = only[0].endswith(".md") and len(blocks) > 1
        named = [] if guide or _is_json(longest) else [(only[0], longest)]
    if not named:
        return None
    return {"summary": "", "edits": [as_edit(root, path, said) for path, said in named]}


def as_edit(root: Path, path: str, said: str) -> dict[str, object]:
    return {"path": path, "old_text": _there(root, path), "new_text": f"{said}\n"}


def _blocks(text: str) -> list[tuple[str | None, str]]:
    """Code blocks with the file that is named above them. Without its end, none of them counts."""
    blocks: list[tuple[str | None, str]] = []
    name: str | None = None
    fence, inner, body = "", 0, []
    for line in text.split("\n"):
        mark = _FENCE.fullmatch(line.rstrip())
        if not fence:
            if mark is not None:
                fence = mark[1]
            elif found := _FILE_LINE.fullmatch(line):
                name = found[1]
            continue
        if mark is not None and len(mark[1]) >= len(fence):
            if mark[2].strip():
                inner += 1  # "```bash" in a README that itself stands in three backticks.
            elif inner:
                inner -= 1
            else:
                blocks.append((name, "\n".join(body)))
                name, fence, body = None, "", []
                continue
        body.append(line)
    return [] if fence else blocks


def _is_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


def own_part(reply: object, only: list[str]) -> object:
    """Take out what others write at the same time, if something of this worker's own is left.

    Models like to add tests as well. Their own files are no worse for that.
    """
    if not only or not isinstance(reply, dict) or not isinstance(reply.get("edits"), list):
        return reply
    own = [edit for edit in reply["edits"] if isinstance(edit, dict) and edit.get("path") in only]
    return {**reply, "edits": own} if own else reply


def real_name(root: Path, path: str) -> str:
    """The name under which ``new_contents`` lists a file, also if ``path`` is a link."""
    return (root / path).resolve().relative_to(root.resolve()).as_posix()


def patch_issues(root: Path, reply: object, only: list[str] | None = None) -> list[str]:
    """Why a reply is no usable patch. Empty if it can be applied.

    ``only`` names the files of this worker, if others write the rest at the same time.
    """
    proposal = read_patch(reply)
    if proposal is not None and only:
        foreign = sorted({edit.path for edit in proposal.edits} - set(only))
        if foreign:
            return [f"Write only {', '.join(only)}. Others do {', '.join(foreign[:3])}."]
    if proposal is None or len(proposal.edits) > MAX_EDITS:
        return [f'The reply has no "edits" with path, old_text and new_text (1 to {MAX_EDITS}).']
    try:
        new_contents(root, proposal)
    except (PatchError, OSError) as exc:
        return [str(exc)]
    return []


def as_diff(changed: dict[str, tuple[str | None, str]]) -> str:
    parts: list[str] = []
    for name, (before, after) in changed.items():
        parts.extend(
            difflib.unified_diff(
                (before or "").splitlines(keepends=True),
                after.splitlines(keepends=True),
                "/dev/null" if before is None else f"a/{name}",
                f"b/{name}",
            )
        )
    return "".join(part if part.endswith("\n") else f"{part}\n" for part in parts)


def apply_patch(root: Path, proposal: PatchProposal, write_patterns: tuple[str, ...]) -> list[str]:
    """Write the patch into the worktree of its task: all of it, or nothing."""
    if not write_patterns:
        raise PatchError("No file was released for this task.")
    root = root.resolve()
    changed = new_contents(root, proposal, write_patterns)
    ready: dict[Path, Path] = {}
    folders: list[Path] = []
    replaced: list[tuple[Path, str | None]] = []
    try:
        for name, (before, after) in changed.items():
            target = root / name
            missing = [folder for folder in target.parents if not folder.exists()]
            target.parent.mkdir(parents=True, exist_ok=True)
            folders += missing
            mode = target.stat().st_mode & 0o777 if before is not None else 0o644
            # A name nobody can know, so that nothing can wait there, such as a link to elsewhere.
            handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".agentos_tmp_")
            ready[target] = Path(temporary)
            with os.fdopen(handle, "wb") as stream:
                stream.write(after.encode())
            os.chmod(temporary, mode)
        for target, temporary in ready.items():
            before = changed[target.relative_to(root).as_posix()][0]
            now = target.read_bytes().decode("utf-8") if target.is_file() else None
            if target.is_symlink() or now != before:
                raise PatchError(f"{target.relative_to(root)} changed meanwhile.")
            os.replace(temporary, target)
            replaced.append((target, before))
    except BaseException:
        for target, before in replaced:
            if before is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(before.encode())
        for temporary in ready.values():
            temporary.unlink(missing_ok=True)
        for folder in folders:  # The innermost ones come first.
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        raise
    return sorted(changed)

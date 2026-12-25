"""One way to run Git: no repository hooks, no external diff programs, no provider secrets.

A coding agent can write files in a worktree. If the repository points ``core.hooksPath`` inside
the tree (Husky does), an ordinary ``git commit`` would run whatever the agent put there, with
AgentOS's own environment. Every AgentOS Git call goes through here instead.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import unicodedata
from collections.abc import Callable, Iterator
from pathlib import Path

from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer

_SAFE_CONFIG = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "protocol.ext.allow=never",
    "-c",
    "core.quotePath=false",
    "-c",
    "color.ui=false",
    "-c",
    "diff.noprefix=false",
    "-c",
    "diff.mnemonicPrefix=false",
    "-c",
    "advice.graftFileDeprecated=false",
    # Signing asks for a passphrase, which nobody could enter here. It is also the person's word,
    # not AgentOS's.
    "-c",
    "commit.gpgSign=false",
)
_DIFF_COMMANDS = frozenset({"diff", "log", "show"})


def git_environment() -> dict[str, str]:
    env = SubprocessEnvSanitizer().sanitize(EnvProfile.BASE)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    # Replace refs and grafts make Git show other content than what a merge really brings in.
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_GRAFT_FILE"] = "/dev/null"
    # Every path given to Git is the name of one file. "src/[id].tsx" must not also mean src/i.tsx.
    env["GIT_LITERAL_PATHSPECS"] = "1"
    return env


def _environment_for(cwd: str | Path) -> dict[str, str]:
    """Pin Git to the folder it is called in.

    ``core.worktree`` in a repository's settings can name another folder, and an agent can change
    those settings. Without this, a command meant for a task's workspace could overwrite files in
    the user's own checkout.
    """
    env = git_environment()
    folder = Path(os.path.realpath(cwd))
    link = folder / ".git"
    if link.is_dir():
        env["GIT_DIR"] = str(link)
    elif link.is_file():
        text = link.read_text(encoding="utf-8", errors="surrogateescape").strip()
        env["GIT_DIR"] = os.path.realpath(folder / text.removeprefix("gitdir: "))
    else:
        return env  # Below the top folder, or not a repository: Git has to look for it.
    env["GIT_WORK_TREE"] = str(folder)
    return env


def _argv(args: tuple[str, ...]) -> list[str]:
    head, rest = args[0], list(args[1:])
    if head in _DIFF_COMMANDS:
        rest = ["--no-ext-diff", "--no-textconv", "--no-color", *rest]
    return ["git", *_SAFE_CONFIG, head, *rest]


def run_git(
    cwd: str | Path, *args: str, check: bool = True, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    argv = _argv(args)
    done = subprocess.run(
        argv,
        cwd=cwd,
        check=False,
        capture_output=True,
        env=_environment_for(cwd),
        stdin=subprocess.DEVNULL,
        timeout=timeout,
    )
    # Not ``text=True``: that turns a carriage return into a line break, also in a file name.
    out, err = (part.decode("utf-8", "surrogateescape") for part in (done.stdout, done.stderr))
    if check and done.returncode != 0:
        raise subprocess.CalledProcessError(done.returncode, argv, out, err)
    return subprocess.CompletedProcess(argv, done.returncode, out, err)


def run_git_bytes(
    cwd: str | Path,
    *args: str,
    check: bool = True,
    stdin: bytes = b"",
    index: Path | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Like ``run_git`` for raw bytes. ``index`` keeps the repository's own index untouched."""
    env = _environment_for(cwd)
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    return subprocess.run(
        _argv(args),
        cwd=cwd,
        check=check,
        capture_output=True,
        env=env,
        input=stdin,
    )


class ShownFiles:
    """The files of a project that Git tracks or would track. Models may read only these.

    People keep passwords and private notes in ignored files. A file counts by its real name, as
    Git lists it, so a link, other capitals or another spelling of a letter does not lead to one
    that is ignored. If there is a repository and it cannot answer, nothing is shown.
    """

    def __init__(self, root: str | Path, *, but: Callable[[str], bool] | None = None) -> None:
        """``but`` says which of them stay here all the same, by their name."""
        self.root, self._but = Path(root).resolve(), but
        self._names: frozenset[str] | None = None  # Without Git nothing is ignored.
        listed = run_git(
            self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", check=False
        )
        if listed.returncode == 0:
            self._names = frozenset(name for name in listed.stdout.split("\0") if name)
        elif any((folder / ".git").exists() for folder in (self.root, *self.root.parents)):
            self._names = frozenset()

    def __contains__(self, name: str | Path) -> bool:
        try:
            real = (self.root / name).resolve().relative_to(self.root).as_posix()
        except (OSError, RuntimeError, ValueError):
            return False
        if self._but is not None and self._but(real):
            return False
        # Git lists composed letters, also for a file whose name is stored in the other form.
        return (
            self._names is None
            or real in self._names
            or unicodedata.normalize("NFC", real) in self._names
        )

    def holds(self, folder: str | Path) -> bool:
        """Whether any shown file is in ``folder``."""
        if self._names is None:
            return True
        try:
            real = (self.root / folder).resolve().relative_to(self.root).as_posix()
        except (OSError, RuntimeError, ValueError):
            return False
        return any(real == "." or name.startswith(f"{real}/") for name in self._names)


def read_blobs(
    cwd: str | Path, commit: str, names: list[str]
) -> Iterator[tuple[str, bytes]]:
    """Read many files of a commit with one Git process. A missing one is empty."""
    # Git reads one name per line, and drops a carriage return at its end.
    odd = [name for name in names if "\n" in name or "\r" in name]
    plain = [name for name in names if "\n" not in name and "\r" not in name]
    for name in odd:
        yield name, run_git_bytes(cwd, "show", f"{commit}:{name}", check=False).stdout
    if not plain:
        return
    asked = "".join(f"{commit}:{name}\n" for name in plain).encode(errors="surrogateescape")
    data = run_git_bytes(cwd, "cat-file", "--batch", check=False, stdin=asked).stdout
    at = 0
    for name in plain:
        end = data.find(b"\n", at)
        if end < 0:
            raise RuntimeError(f"Git stopped before it had read {name}")
        header = data[at:end].rsplit(b" ", 1)
        at = end + 1
        if header[-1] == b"missing":
            yield name, b""
            continue
        size = int(header[-1])
        yield name, data[at : at + size]
        at += size + 1


# These run whatever the project's own files say.
_TASK_RUNNERS = frozenset(
    "cargo gradle just make mise npm npx nox pnpm poetry rake task tox uv uvx yarn".split()
)


_INTERPRETERS = re.compile(r"(?:ba|z|da|k|fi)?sh|env|python[\d.]*|node|deno|bun|ruby|perl|php|lua")


def filters_from_worktree(worktree: str | Path) -> list[str]:
    """Git filters and merge drivers that would run a file of the worktree.

    ``git add`` runs them, so an agent could change such a script and have it executed before
    anyone has reviewed the change. Leaving them out is no answer either: a filter may encrypt
    files.
    """
    listed = run_git(
        worktree,
        "config",
        "--null",
        "--get-regexp",
        r"^(filter\..*\.(clean|smudge|process)|merge\..*\.driver)$",
        check=False,
    ).stdout
    return [
        entry.replace("\n", " = ", 1)
        for entry in filter(None, listed.split("\0"))
        if _may_run_project_files(entry.partition("\n")[2], Path(worktree))
    ]


def _may_run_project_files(command: str, root: Path) -> bool:
    """Whether ``command`` could execute something an agent is able to change.

    Installed programs such as ``git-lfs clean -- %f`` are fine. Shell expansions are not
    followed, and neither are interpreters that look for code in the current folder.
    """
    if re.search(r"[$`;|&<>]", command):
        return True
    try:
        words = shlex.split(command)
    except ValueError:
        return True
    if not words:
        return False
    program = Path(words[0]).name
    if program in _TASK_RUNNERS or _INTERPRETERS.fullmatch(program):
        return True
    return any(
        Path(word).is_relative_to(root) if word.startswith("/") else (root / word).exists()
        for word in words
        if not word.startswith("%")
    )


def shared_settings(repository: str | Path) -> bytes:
    """What the repository's own settings files hold, to notice when they change."""
    shown = run_git(repository, "rev-parse", "--path-format=absolute", "--git-common-dir")
    folder = Path(shown.stdout.strip())
    names = ("config", "config.worktree", "info/exclude", "info/attributes")
    return b"\0".join(
        (folder / name).read_bytes() if (folder / name).is_file() else b"" for name in names
    )


def branch_tips(repository: str | Path) -> dict[str, str]:
    listed = run_git(
        repository, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads"
    ).stdout
    return dict(line.rsplit(" ", 1) for line in listed.splitlines() if " " in line)


def diff_bytes(cwd: str | Path, *revision: str) -> bytes:
    """The diff as raw bytes, with text always shown as text.

    An attribute such as ``*.py -diff`` would reduce a changed file to "Binary files differ".
    """
    shown = run_git_bytes(cwd, "diff", *revision, check=False).stdout
    if b"\nBinary files " not in shown:
        return shown
    listed = run_git(cwd, "diff", "--name-only", "--no-renames", "-z", *revision, check=False)
    head = revision[0].rpartition("..")[2] if ".." in revision[0] else None
    text, binary = [], []
    for name in filter(None, listed.stdout.split("\0")):
        if head is not None:
            content = run_git_bytes(cwd, "show", f"{head}:{name}", check=False).stdout
        else:
            path = Path(cwd) / name
            content = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
        (binary if b"\0" in content[:8000] else text).append(name)
    parts = []
    if text:
        parts.append(run_git_bytes(cwd, "diff", "--text", *revision, "--", *text, check=False))
    if binary:
        parts.append(run_git_bytes(cwd, "diff", *revision, "--", *binary, check=False))
    return b"".join(part.stdout for part in parts)


def changed_paths(cwd: str | Path, base: str, head: str) -> list[str]:
    """List every path that differs, with both sides of a rename.

    Git reports a rename as its new name only by default. That would hide the removal of a file
    the task does not own.
    """
    proc = run_git(cwd, "diff", "--name-only", "--no-renames", "-z", f"{base}..{head}", check=False)
    return [path for path in proc.stdout.split("\0") if path]


# Untracked files that tools create and that never belong to a change.
IGNORED_UNTRACKED_DIRS = frozenset(
    {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
)


def status_entries(cwd: str | Path) -> list[tuple[str, str]]:
    """Return ``(XY, path)`` for each change, skipping untracked tool caches.

    A rename yields two entries, so callers see the old and the new path.
    """
    raw = run_git(cwd, "status", "--porcelain=v1", "-z", "-uall", check=False).stdout
    tokens = raw.split("\0")
    entries: list[tuple[str, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if len(token) < 4:
            continue
        code, path = token[:2], token[3:]
        if code == "??" and (
            path.endswith(".pyc") or IGNORED_UNTRACKED_DIRS.intersection(Path(path).parts)
        ):
            continue
        entries.append((code, path))
        if ("R" in code or "C" in code) and index < len(tokens):
            entries.append((code, tokens[index]))
            index += 1
    return entries

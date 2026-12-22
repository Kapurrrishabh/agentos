"""Asking Git about many files at once: their content, and whether it ignores them."""

import subprocess
from pathlib import Path

import pytest

from app.security.git import ShownFiles, read_blobs, run_git_bytes


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def commit(tmp_path: Path) -> tuple[Path, str, dict[str, bytes]]:
    files = {
        "plain.txt": b"one\ntwo\n",
        "empty.txt": b"",
        "no newline.txt": b"last line",
        "looks like a header.txt": b"0123456789abcdef blob 5\nmissing\n",
        "binary.bin": bytes(range(256)) * 40,
        "übersicht 日本.md": "grüße\n".encode(),
        "line\nbreak.txt": b"odd name\n",
        "plain.txt\r": b"another file than plain.txt\n",
        "missing": b"named like an answer of Git\n",
    }
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "T")
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "files")
    return tmp_path, _git(tmp_path, "rev-parse", "HEAD"), files


def test_every_file_comes_back_unchanged(commit: tuple[Path, str, dict[str, bytes]]) -> None:
    repo, sha, files = commit
    assert dict(read_blobs(repo, sha, list(files))) == files


def test_same_as_reading_one_by_one(commit: tuple[Path, str, dict[str, bytes]]) -> None:
    repo, sha, files = commit
    names = [*files, "not there.txt", "not there\neither.txt", "plain.txt"]
    single = [
        (name, run_git_bytes(repo, "show", f"{sha}:{name}", check=False).stdout) for name in names
    ]
    assert sorted(read_blobs(repo, sha, names)) == sorted(single)


def test_a_missing_file_does_not_shift_the_others(
    commit: tuple[Path, str, dict[str, bytes]],
) -> None:
    repo, sha, files = commit
    found = dict(read_blobs(repo, sha, ["not there.txt", "plain.txt", "gone", "binary.bin"]))
    assert found["plain.txt"] == files["plain.txt"] and found["binary.bin"] == files["binary.bin"]
    assert found["not there.txt"] == found["gone"] == b""


def test_a_failing_git_is_an_error_and_not_an_empty_file(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".git" / "HEAD").write_text("broken")
    with pytest.raises(RuntimeError):
        list(read_blobs(tmp_path, "0" * 40, ["plain.txt"]))


def test_nothing_asked_starts_nothing(tmp_path: Path) -> None:
    assert list(read_blobs(tmp_path, "0" * 40, [])) == []


def test_only_files_that_git_lists_are_shown(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "core.ignorecase", "false")
    rules = ["private/", "*.secret", "x y.txt", "caf\u00e9.txt", "tracked.secret"]
    (tmp_path / ".gitignore").write_text("\n".join(rules) + "\n")
    for folder in ("private", "src"):
        (tmp_path / folder).mkdir()
    hidden = ["private/a.txt", "b.secret", "x y.txt", "caf\u00e9.txt"]
    for name in (*hidden, "src/open.py", "tracked.secret"):
        (tmp_path / name).write_text("x")
    (tmp_path / "link.py").symlink_to("b.secret")
    (tmp_path / "folder").symlink_to("private")
    (tmp_path / "good.py").symlink_to("src/open.py")
    _git(tmp_path, "add", "-f", "tracked.secret", "link.py", "folder", "good.py")
    shown = ShownFiles(tmp_path)
    for name in ("src/open.py", "./src/open.py", "tracked.secret", "good.py", ".gitignore"):
        assert name in shown, name
    assert tmp_path / "src" / "open.py" in shown
    other_ways = [
        "B.SECRET", "PRIVATE/a.txt", "./private/./a.txt", "private//a.txt", "link.py",
        "folder/a.txt", "cafe\u0301.txt", str(tmp_path / "b.secret"), "src/../b.secret",
        "../outside", "missing.py", "b.secret ",
    ]  # fmt: skip
    for name in hidden + other_ways:
        assert name not in shown, name
    assert shown.holds("src") and shown.holds(".") and not shown.holds("private")
    assert not shown.holds("folder") and not shown.holds("sr")


def test_a_repository_that_cannot_answer_shows_nothing(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("x")
    with (tmp_path / ".git" / "config").open("a") as stream:
        stream.write("\n[broken\n")
    assert "a.txt" not in ShownFiles(tmp_path) and not ShownFiles(tmp_path).holds(".")
    assert "b.txt" not in ShownFiles(tmp_path / "sub")


def test_without_git_everything_inside_is_shown(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x")
    assert "a.txt" in ShownFiles(tmp_path) and "../a.txt" not in ShownFiles(tmp_path)

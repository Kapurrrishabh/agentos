# ruff: noqa: F811 - fixtures of other test files are used by name
"""Sorting a folder of the person: nothing without a yes, nothing replaced, nothing lost."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app.database.models import Artifact, AuditLog
from app.services import file_moves
from app.services.file_moves import (
    TO_DELETE,
    FileMoveError,
    bring_back,
    carry_out,
    folder_of,
    go_on,
    last_run,
    rename_plan,
    set_aside_plan,
    sort_plan,
    way_back,
)
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, repo  # noqa: F401
from app.tui import files
from app.workforce.permissions import PermissionGuard, PermissionMode

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="Only macOS never replaces")

NAMES = {
    "a.png": "picture", "b.JPG": "photo", "plan.pdf": "plan", "Sick note May.pdf": "private",
    "sales.xlsx": "table", "film.mp4": "film", "film.srt": "words", "old.dmg": "installer",
    "strange.xyz": "?", "news.crdownload": "half", ".hidden": "x", "server.key": "secret",
}  # fmt: skip


@pytest.fixture
def mine(tmp_path: Path) -> Path:
    folder = tmp_path / "Downloads"
    folder.mkdir()
    for number, (name, text) in enumerate(NAMES.items()):
        (folder / name).write_text(text)
        os.utime(folder / name, (1_700_000_000 + number * 3_000_000,) * 2)
    (folder / "Trip").mkdir()
    (folder / "Trip" / "inside.png").write_text("inside")
    return folder


def state(folder: Path) -> dict[str, tuple[str, int, int]]:
    """Every file with its content, its time and its identity."""
    return {
        str(path.relative_to(folder)): (path.read_text(), path.stat().st_mtime_ns,
                                        path.stat().st_ino)
        for path in sorted(folder.rglob("*")) if path.is_file()
    }  # fmt: skip


@pytest.fixture(autouse=True)
def nothing_is_deleted(monkeypatch: pytest.MonkeyPatch) -> None:
    """No way to delete or to replace a file is ever taken."""

    def never(*args: object, **_kwargs: object) -> None:
        raise AssertionError(f"a file would be deleted or replaced: {args}")

    blocked = dict.fromkeys(("remove", "unlink", "rename", "replace", "renames"), never)
    calm = SimpleNamespace(**{**vars(os), **blocked})  # The tests clean up with the real one.
    monkeypatch.setattr(file_moves, "os", calm)
    assert "shutil" not in vars(file_moves)


# -- the list -------------------------------------------------------------------------------------


def test_sorting_by_kind_and_all_the_way_back(mine: Path, production_db: Session) -> None:
    before = state(mine)
    plan = sort_plan(mine)
    assert state(mine) == before, "making the list moves nothing"
    done = carry_out(production_db, plan)
    assert done.moved == 8 and not done.skipped
    assert (mine / "Pictures" / "b.JPG").read_text() == "photo"
    assert (mine / "Videos" / "film.srt").exists(), "the words go where the film goes"
    assert {"strange.xyz", "news.crdownload", ".hidden"} <= set(os.listdir(mine))
    assert plan.folders == 1, "it says that a folder stays"
    assert plan.left == {"strange.xyz": "AgentOS does not know this kind",
                         "server.key": "it can be a secret key",
                         "news.crdownload": "its download is not finished"}  # fmt: skip
    assert sorted(before.values()) == sorted(state(mine).values()), "contents, times, identity"
    back = bring_back(production_db, way_back(last_run(production_db)))  # type: ignore[arg-type]
    assert back.moved == 8 and not back.skipped
    assert state(mine) == before
    assert sorted(p.name for p in mine.iterdir() if p.is_dir()) == ["Trip"], "our folders are gone"
    assert last_run(production_db) is None


def test_by_month(mine: Path) -> None:
    targets = {move.source: move.target for move in sort_plan(mine, by="month").moves}
    assert targets["a.png"] == "2023-11/a.png" and "strange.xyz" in targets


def test_only_some(mine: Path) -> None:
    assert [move.source for move in sort_plan(mine, only="*.PDF, *.png").moves] == [
        "Sick note May.pdf", "a.png", "plan.pdf",
    ]  # fmt: skip


def test_nothing_is_replaced(mine: Path, production_db: Session) -> None:
    """Names that differ only in capitals or in how an accent is written are the same here."""
    (mine / "Pictures").mkdir()
    (mine / "Pictures" / "A.PNG").write_text("there before")
    (mine / "Documents").mkdir()
    (mine / "Documents" / "caf\u00e9.pdf").write_text("one accent")
    (mine / "cafe\u0301.pdf").write_text("two signs")
    plan = sort_plan(mine)
    targets = {move.source: move.target for move in plan.moves}
    assert targets["a.png"] == "Pictures/a 2.png"
    (mine / "Documents" / "plan.pdf").write_text("came after the yes")
    done = carry_out(production_db, plan)
    assert done.skipped == {"plan.pdf": "something with the new name is there"}
    assert (mine / "Documents" / "plan.pdf").read_text() == "came after the yes"
    assert (mine / "plan.pdf").read_text() == "plan"
    assert (mine / "Pictures" / "A.PNG").read_text() == "there before"
    texts = {path.read_text() for path in (mine / "Documents").iterdir()}
    assert {"one accent", "two signs"} <= texts
    bring_back(production_db, way_back(last_run(production_db)))  # type: ignore[arg-type]
    assert (mine / "Pictures").is_dir(), "it was there before, so it stays"


def test_the_system_call_itself_refuses(tmp_path: Path) -> None:
    (tmp_path / "a").write_text("a")
    (tmp_path / "b").write_text("b")
    handle = os.open(tmp_path, os.O_RDONLY)
    try:
        with pytest.raises(FileExistsError):
            file_moves._rename(handle, "a", handle, "B")
    finally:
        os.close(handle)
    assert (tmp_path / "b").read_text() == "b"


def test_what_is_left_alone(mine: Path) -> None:
    (mine / "link.png").symlink_to(mine / "a.png")
    (mine / "locked.pdf").write_text("x")
    os.chflags(mine / "locked.pdf", stat.UF_IMMUTABLE)
    (mine / "Letter.docx").write_text("x")
    (mine / "~$Letter.docx").write_text("x")
    (mine / "page.html").write_text("x")
    (mine / "page_files").mkdir()
    os.mkfifo(mine / "pipe.txt")
    try:
        plan = sort_plan(mine)
        moved = {move.source for move in plan.moves}
        assert plan.left["link.png"] == "it is a link" and plan.left["locked.pdf"] == "it is locked"
        assert plan.left["Letter.docx"] == "it is open in another program"
        assert plan.left["page.html"] == "the folder beside it belongs to it"
        assert plan.left["pipe.txt"] == "it is no ordinary file"
        assert not moved & {*plan.left, "Trip"}
    finally:
        os.chflags(mine / "locked.pdf", 0)


def test_no_file_is_opened(mine: Path, production_db: Session) -> None:
    """A file that lies only in iCloud would be fetched, and one that nobody may read is no
    reason to stop."""
    for name in ("a.png", "plan.pdf"):
        (mine / name).chmod(0)
    assert carry_out(production_db, sort_plan(mine)).moved == 8
    assert bring_back(production_db, way_back(last_run(production_db))).moved == 8  # type: ignore[arg-type]


# -- which folder ---------------------------------------------------------------------------------


def test_folders_that_nobody_sorts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path  # noqa: F811
) -> None:
    person = tmp_path / "person"
    for name in ("Library/Mail", "work/.git", "work/docs", ".ssh", "Photos.photoslibrary/a", "ok",
                 ".git", "My Stuff"):  # fmt: skip
        (person / name).mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: person)
    monkeypatch.setenv("HOME", str(person))
    for name in (person, person / "Library" / "Mail", person / "work", person / "work" / "docs",
                 person / ".ssh", person / "Photos.photoslibrary" / "a", Path("/"), Path("/Users"),
                 Path("/System/Library"), Path("/usr/local"), home, person / "nowhere",
                 person / ".." / "person"):  # fmt: skip
        with pytest.raises(FileMoveError):
            folder_of(str(name))
    assert folder_of(str(person / "ok")) == (person / "ok").resolve()
    # Its .git at home holds the settings of a person, and no project.
    assert folder_of("~/My Stuff") == (person / "My Stuff").resolve()
    (person / "way").symlink_to(person / "Library")
    with pytest.raises(FileMoveError):
        folder_of(str(person / "way"))


# -- names ----------------------------------------------------------------------------------------


def test_renaming_keeps_the_ending_and_the_order(mine: Path, production_db: Session) -> None:
    before = state(mine)
    plan = rename_plan(mine, to="Trip {n} {date}", only="*.png,*.jpg")
    assert [(move.source, move.target) for move in plan.moves] == [
        ("a.png", "Trip 01 2023-11-15.png"), ("b.JPG", "Trip 02 2023-12-19.JPG"),
    ]  # fmt: skip
    assert carry_out(production_db, plan).moved == 2
    assert not rename_plan(mine, to="Trip {n} {date}", only="Trip*").moves, "called that already"
    assert bring_back(production_db, way_back(last_run(production_db))).moved == 2  # type: ignore[arg-type]
    assert state(mine) == before


def test_only_capitals_change(mine: Path, production_db: Session) -> None:
    carry_out(production_db, rename_plan(mine, to="PLAN", only="plan.pdf"))
    assert "PLAN.pdf" in os.listdir(mine)
    assert bring_back(production_db, way_back(last_run(production_db))).moved == 1  # type: ignore[arg-type]
    assert "plan.pdf" in os.listdir(mine)


@pytest.mark.parametrize(
    "name", ["", "a/b {n}", "../{n}", ".{n}", "{x}", "same", "a\n{n}", "a:{n}", "x" * 250 + "{n}"]
)
def test_names_that_are_refused(name: str, mine: Path) -> None:
    with pytest.raises(FileMoveError):
        rename_plan(mine, to=name)


def test_old_installers_go_into_a_folder_and_not_away(mine: Path, production_db: Session) -> None:
    plan = set_aside_plan(mine, only="*.dmg", older_than_days=30)
    assert [move.target for move in plan.moves] == [f"{TO_DELETE}/old.dmg"]
    carry_out(production_db, plan)
    assert (mine / TO_DELETE / "old.dmg").read_text() == "installer"
    assert not set_aside_plan(mine, only="*.pdf", older_than_days=99_999).moves
    with pytest.raises(FileMoveError):
        set_aside_plan(mine, only=" ")


# -- what can happen in between -------------------------------------------------------------------


def test_a_file_that_changed_since_the_list_stays(mine: Path, production_db: Session) -> None:
    plan = sort_plan(mine)
    (mine / "plan.pdf").write_text("a new plan, which is longer")
    os.link(mine / "a.png", mine / "keeps.png")  # So that the old identity is not used again.
    os.system(f"rm '{mine / 'a.png'}' && echo other > '{mine / 'a.png'}'")  # noqa: S605
    os.system(f"rm '{mine / 'sales.xlsx'}'")  # noqa: S605
    done = carry_out(production_db, plan)
    assert done.skipped == {
        "a.png": "it has changed since you saw the list",
        "plan.pdf": "it has changed since you saw the list",
        "sales.xlsx": "it is not there any more",
    }
    assert (mine / "plan.pdf").exists() and done.moved == 5


def test_another_folder_with_the_same_name(mine: Path, production_db: Session) -> None:
    plan = sort_plan(mine)
    os.system(f"mv '{mine}' '{mine}-old' && mkdir '{mine}'")  # noqa: S605
    with pytest.raises(FileMoveError, match="another folder now"):
        carry_out(production_db, plan)
    assert last_run(production_db) is None


def test_a_link_in_place_of_the_new_folder_is_not_followed(
    mine: Path, production_db: Session, tmp_path: Path
) -> None:
    plan = sort_plan(mine, only="*.pdf")
    (tmp_path / "elsewhere").mkdir()
    (mine / "Documents").symlink_to(tmp_path / "elsewhere")
    done = carry_out(production_db, plan)
    assert done.moved == 0 and len(done.skipped) == 2
    assert os.listdir(tmp_path / "elsewhere") == [] and (mine / "plan.pdf").exists()
    with pytest.raises(FileMoveError, match="is a file or a link"):
        sort_plan(mine, only="*.pdf")


@pytest.mark.parametrize("finish", [True, False])
def test_a_run_that_was_stopped_can_be_finished_or_undone(
    finish: bool, mine: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:  # fmt: skip
    before, real, count = state(mine), file_moves._rename, [0]

    def stops(*args: object) -> None:
        count[0] += 1
        if count[0] == 4:
            raise KeyboardInterrupt
        real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(file_moves, "_rename", stops)
    with pytest.raises(KeyboardInterrupt):
        carry_out(production_db, sort_plan(mine))
    production_db.rollback()
    row = last_run(production_db)
    assert row is not None and file_moves.was_stopped(row)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert last_run(production_db, elsewhere) is None, "another folder is not blocked"
    way = way_back(row)
    assert len(way.back) == 3 and way.not_moved == 5
    said: list[str] = []
    guard = PermissionGuard(PermissionMode.ASK)
    assert not files.move_files(production_db, "sort", str(mine), guard, said.append)
    assert "stopped in the middle" in said[0], "first that, before anything new"
    if finish:
        assert go_on(production_db, way).moved == 8 and not file_moves.was_stopped(row)
        way = way_back(row)
    assert bring_back(production_db, way).moved == (8 if finish else 3)
    assert state(mine) == before


def test_what_was_edited_keeps_its_edits(mine: Path, production_db: Session) -> None:
    """In place, saved as a new file, moved on by hand, and an old name that is taken again."""
    carry_out(production_db, sort_plan(mine))
    (mine / "Documents" / "plan.pdf").write_text("edited in place")
    note = mine / "Documents" / "Sick note May.pdf"
    os.system(f"echo anew > '{note}.new' && mv '{note}.new' '{note}'")  # noqa: S605
    os.system(f"mv '{mine / 'Tables' / 'sales.xlsx'}' '{mine / 'Trip'}'")  # noqa: S605
    (mine / "old.dmg").write_text("another one")
    way = way_back(last_run(production_db))  # type: ignore[arg-type]
    assert [move["source"] for move in way.saved_anew] == ["Sick note May.pdf"]
    assert way.left == {
        "Tables/sales.xlsx": "it is not there any more",
        "Installers/old.dmg": "there is another file called old.dmg now",
    }
    done = bring_back(production_db, way, also_saved_anew=True)
    assert (mine / "plan.pdf").read_text() == "edited in place"
    assert (mine / "Sick note May.pdf").read_text() == "anew\n"
    assert (mine / "old.dmg").read_text() == "another one" and done.moved == 6
    assert (mine / "Installers" / "old.dmg").read_text() == "installer"


def test_two_windows_move_one_after_the_other(mine: Path, production_db: Session) -> None:
    from app.core.alone import BusyError

    with file_moves._alone(), pytest.raises(BusyError):
        carry_out(production_db, sort_plan(mine))
    assert last_run(production_db) is None and carry_out(production_db, sort_plan(mine)).moved == 8


def test_no_name_is_written_anywhere_else(
    mine: Path, production_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    from app.services.project_service import ensure_project

    caplog.set_level(0)
    carry_out(production_db, sort_plan(mine))
    row = last_run(production_db)
    assert row is not None and row.file_path is None, "the memory of a project takes that over"
    bring_back(production_db, way_back(row))
    logged = [json.dumps(row.metadata_json) + row.action for row in production_db.query(AuditLog)]
    assert len(logged) == 2 and "Sick" not in str(logged) + caplog.text
    assert "Sick" not in str(ensure_project(production_db, mine).project_summary)


# -- asking ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", list(PermissionMode))
@pytest.mark.parametrize("answer", ["yes", "no", None])
def test_nothing_moves_without_a_yes_in_any_mode(
    mode: PermissionMode, answer: str | None, mine: Path, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    before, asked = state(mine), []

    def choose(_question: str, choices: list, **more: object) -> str | None:
        assert choices[int(more.get("selected", 0))].value == "no", "Enter alone moves nothing"  # type: ignore[call-overload]
        assert state(mine) == before and production_db.query(Artifact).count() == 0
        asked.append(1)
        return answer

    monkeypatch.setattr(files, "choose", choose)
    monkeypatch.setattr(files.TerminalPromptDriver, "is_interactive", lambda _s: True)
    monkeypatch.setattr(files.TerminalPromptDriver, "can_show_menu", lambda _s: True)
    said: list[str] = []
    moved = files.move_files(production_db, "sort", str(mine), PermissionGuard(mode), said.append)
    may = mode in {PermissionMode.ASK, PermissionMode.AUTO_EDIT}
    assert moved is (may and answer == "yes") and bool(asked) is may
    assert (state(mine) == before) is not moved
    text = "\n".join(said)
    for name in ("Sick note May.pdf", "Pictures/  (2)", "strange.xyz"):
        assert name in text, "the whole list, also of what stays"


def test_there_is_no_yes_before_a_long_list_was_shown(
    tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(100):
        (tmp_path / f"p{number:03}.png").write_text("x")
    offered: list[list[str]] = []

    def choose(_question: str, choices: list) -> str:
        offered.append([item.value for item in choices])
        return "all" if len(offered) == 1 else "yes"

    monkeypatch.setattr(files, "choose", choose)
    monkeypatch.setattr(files.TerminalPromptDriver, "is_interactive", lambda _s: True)
    monkeypatch.setattr(files.TerminalPromptDriver, "can_show_menu", lambda _s: True)
    said: list[str] = []
    files.move_files(production_db, "sort", str(tmp_path), PermissionGuard(), said.append)
    at = said.index("    … and 95 more")
    assert "p099.png" not in "".join(said[:at]) and "p099.png" in "".join(said[at:])
    assert offered == [["no", "all"], ["no", "yes"]]
    offered.clear()
    said.clear()
    files.undo(production_db, "", PermissionGuard(), said.append)
    assert offered[0] == ["no", "all"] and "no" in offered[1] and "back" in offered[1]


@pytest.mark.parametrize("words", [["--yes"], ["-y"], []])
def test_a_script_cannot_say_yes(
    words: list[str], mine: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import cli

    before = state(mine)
    monkeypatch.setattr(cli, "db", lambda: production_db)
    said = CliRunner().invoke(cli.app, ["files", "sort", str(mine), *words], input="y\nyes\n2\n")
    assert state(mine) == before and (said.exit_code == 0) is (not words)


def test_a_name_cannot_steer_the_terminal(
    tmp_path: Path, production_db: Session
) -> None:
    (tmp_path / "a\x1b[2Jb\nMove these.png").write_text("x")
    said: list[str] = []
    files.move_files(production_db, "sort", str(tmp_path), PermissionGuard(), said.append)
    assert "\x1b" not in "".join(said) and all("\n" not in line for line in said)


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("sort my downloads", ("~/Downloads", "kind", True)),
        ("Please tidy up my Downloads folder by month.", ("~/Downloads", "month", True)),
        ("can you sort my downloads please?", ("~/Downloads", "kind", True)),
        ("clean my downloads", ("~/Downloads", "kind", True)),
        ("clean up ~/Desktop/Old Things", ("~/Desktop/Old Things", "kind", True)),
        ("R\u00e4ume meinen Schreibtisch auf", ("~/Desktop", "kind", True)),
        ("r\u00e4ume bitte den Schreibtisch auf", ("~/Desktop", "kind", True)),
        ("Sortiere bitte meine Downloads nach Jahr", ("~/Downloads", "year", True)),
        ("Kannst du meinen Schreibtisch aufr\u00e4umen?", ("~/Desktop", "kind", False)),
        ("organize the files in my documents by date", ("~/Documents", "month", True)),
        ("my downloads are a mess, sort them", ("~/Downloads", "kind", False)),
        ("sort the downloads table by month", None),
        ("sort my downloads page by date", None),
        ("Write a script that sorts my downloads", None),
        ("clean up the code in calc.py", None),
        ("sort /api/users by name", None),
        ("sort ~/work/app", None),
        ("clean up the pictures", None),
        ("what do my downloads do?", None),
    ],
)
def test_what_asks_to_sort_a_folder(
    line: str, found: tuple[str, str, bool] | None, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "Desktop" / "Old Things").mkdir(parents=True)
    (tmp_path / "work" / "app" / ".git").mkdir(parents=True)
    (tmp_path / "site" / "pictures").mkdir(parents=True)
    assert files.wants_sorting(line, tmp_path / "site") == found


@pytest.mark.parametrize("yes", [True, False])
def test_an_unclear_sentence_is_asked_about(
    yes: bool, repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda question: asked.append(question) or yes
    )
    sorted_: list[str] = []
    monkeypatch.setattr("app.tui.shell.files.run_words", lambda _db, w, *_a: sorted_.append(w))
    term = Terminal(production_db, repo)
    out = term.type("my downloads are a mess, sort them")
    assert "~/Downloads on this Mac" in asked[0]
    assert sorted_ == (["sort '~/Downloads' --by kind"] if yes else [])
    assert ("Plan" in out) is not yes, "without that folder it is an ordinary wish"


def test_bring_my_files_back_as_a_sentence(mine: Path, production_db: Session) -> None:
    lines = ["undo", "Undo that!", "Please bring my files back", "put everything back",
             "hol bitte meine Dateien zur\u00fcck"]  # fmt: skip
    assert not any(files.wants_them_back(production_db, line) for line in lines)
    carry_out(production_db, sort_plan(mine))
    assert all(files.wants_them_back(production_db, line) for line in lines)
    assert not files.wants_them_back(production_db, "undo the last commit in calc.py")
    row = last_run(production_db)
    assert row is not None
    row.created_at = row.created_at - timedelta(days=2)
    production_db.commit()
    assert not files.wants_them_back(production_db, "undo"), "by now it can mean something else"


def test_undo_at_the_terminal(
    mine: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = state(mine)
    carry_out(production_db, sort_plan(mine))
    monkeypatch.setattr(files.TerminalPromptDriver, "is_interactive", lambda _s: True)
    monkeypatch.setattr(files.TerminalPromptDriver, "can_show_menu", lambda _s: True)
    answers = ["no", "back"]
    monkeypatch.setattr(files, "choose", lambda *_a, **_k: answers.pop(0))
    said: list[str] = []
    guard = PermissionGuard(PermissionMode.AUTO_EDIT)
    files.run_words(production_db, "undo", guard, said.append)
    assert state(mine) != before, "it asks here, too"
    files.run_words(production_db, "undo", guard, said.append)
    assert state(mine) == before and "8 files brought back." in said
    files.run_words(production_db, "undo", guard, said.append)
    assert said[-1] == "There is nothing to bring back."


# -- what the reviews found -----------------------------------------------------------------------


def test_other_capitals_are_the_same_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """"~/library" was no "Library", and the settings of all programs could be moved."""
    person = tmp_path / "Person"
    for name in ("Library/Mail", "work/.git", "Photos.photoslibrary", "Files"):
        (person / name).mkdir(parents=True)
    own = tmp_path / "Person" / "Own Data"
    own.mkdir()
    monkeypatch.setenv("AGENTOS_HOME", str(own))
    monkeypatch.setenv("HOME", str(person))
    for name in ("library", "LIBRARY/mail", "WORK", "photos.PHOTOSLIBRARY", "own data", "."):
        with pytest.raises(FileMoveError):
            folder_of(str(tmp_path / "person" / name))
    assert folder_of(str(tmp_path / "PERSON" / "files")).name == "Files", "as the disk writes it"
    for name in ("/system/library", "/USERS", "~nobody-at-all/x"):
        with pytest.raises(FileMoveError):
            folder_of(name)


def test_what_could_not_go_back_can_go_back_later(mine: Path, production_db: Session) -> None:
    before = state(mine)
    carry_out(production_db, sort_plan(mine))
    (mine / "plan.pdf").write_text("a new download")
    done = bring_back(production_db, way_back(last_run(production_db)))  # type: ignore[arg-type]
    assert done.moved == 7 and "Documents/plan.pdf" in done.skipped
    os.system(f"mv '{mine / 'plan.pdf'}' '{mine.parent}'")  # noqa: S605
    row = last_run(production_db)
    assert row is not None, "it is not given up"
    assert bring_back(production_db, way_back(row)).moved == 1
    assert state(mine) == before and last_run(production_db) is None


@pytest.mark.parametrize("first", ["finish", "back"])
def test_two_windows_with_the_same_question(
    first: str, mine: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One finished the sorting, and the other brought only its old three files back."""
    before, real, count = state(mine), file_moves._rename, [0]

    def stops(*args: object) -> None:
        count[0] += 1
        if count[0] == 4:
            raise KeyboardInterrupt
        real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(file_moves, "_rename", stops)
    with pytest.raises(KeyboardInterrupt):
        carry_out(production_db, sort_plan(mine))
    row = last_run(production_db)
    assert row is not None
    one, other = way_back(row), way_back(row)
    if first == "finish":
        go_on(production_db, one)
    else:
        bring_back(production_db, one)
    with pytest.raises(FileMoveError, match="has changed since"):
        (bring_back if first == "finish" else go_on)(production_db, other)
    if first == "finish":
        bring_back(production_db, way_back(row))
    assert state(mine) == before


def test_a_file_that_was_swapped_during_the_question(mine: Path, production_db: Session) -> None:
    carry_out(production_db, sort_plan(mine))
    way = way_back(last_run(production_db))  # type: ignore[arg-type]
    pdf = mine / "Documents" / "plan.pdf"
    os.system(f"echo other > '{pdf}.new' && mv '{pdf}.new' '{pdf}'")  # noqa: S605
    with pytest.raises(FileMoveError, match="has changed since"):
        bring_back(production_db, way)
    assert pdf.exists()


def test_a_stopped_run_in_a_folder_that_is_gone(
    mine: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every command said "first decide about that", and nothing could decide it."""
    def stops(*_args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(file_moves, "_rename", stops)
        carry_out(production_db, sort_plan(mine))
    os.system(f"mv '{mine}' '{tmp_path / 'gone'}'")  # noqa: S605
    monkeypatch.setattr(files.TerminalPromptDriver, "is_interactive", lambda _s: True)
    monkeypatch.setattr(files.TerminalPromptDriver, "can_show_menu", lambda _s: True)
    answers = ["no", "leave"]
    monkeypatch.setattr(files, "choose", lambda *_a, **_k: answers.pop(0))
    other = tmp_path / "Other"
    other.mkdir()
    (other / "a.png").write_text("x")
    said: list[str] = []
    guard = PermissionGuard()
    assert not files.move_files(production_db, "sort", str(other), guard, said.append)
    assert "1 file. Nothing has moved yet." in said[0], "it goes on as usual"
    files.undo(production_db, str(mine), guard, said.append)
    assert "Forgotten. Nothing was moved." in said and last_run(production_db) is None
    row = production_db.query(Artifact).one()
    assert len(row.metadata_json["moves"]) == 8, "the list is kept"  # type: ignore[arg-type]


def test_what_belongs_together_stays_together(tmp_path: Path, production_db: Session) -> None:
    tmp_path = tmp_path / "files"  # The database of the test lies beside it.
    tmp_path.mkdir()
    for number, name in enumerate(["film.mp4", "film.srt", "IMG_1.HEIC", "IMG_1.MOV", "b.jpg"]):
        (tmp_path / name).write_text(name)
        os.utime(tmp_path / name, (1_700_000_000 + number,) * 2)
    places = {move.source: move.target for move in sort_plan(tmp_path, only="*.*").moves}
    assert places["IMG_1.MOV"] == "Pictures/IMG_1.MOV" and places["film.srt"] == "Videos/film.srt"
    names = {move.source: move.target for move in rename_plan(tmp_path, to="Trip {n}").moves}
    assert names == {"film.mp4": "Trip 01.mp4", "film.srt": "Trip 01.srt",
                     "IMG_1.HEIC": "Trip 02.HEIC", "IMG_1.MOV": "Trip 02.MOV",
                     "b.jpg": "Trip 03.jpg"}  # fmt: skip


def test_the_same_rename_with_an_older_photo_more(tmp_path: Path, production_db: Session) -> None:
    tmp_path = tmp_path / "files"
    tmp_path.mkdir()
    for number, name in enumerate(["a.jpg", "b.jpg", "c.jpg"], 10):
        (tmp_path / name).write_text(name)
        os.utime(tmp_path / name, (1_700_000_000 + number,) * 2)
    carry_out(production_db, rename_plan(tmp_path, to="Trip {n}", only="*.jpg"))
    (tmp_path / "older.jpg").write_text("older")
    os.utime(tmp_path / "older.jpg", (1_600_000_000,) * 2)
    before = state(tmp_path)
    assert carry_out(production_db, rename_plan(tmp_path, to="Trip {n}", only="*.jpg")).moved == 4
    found = {name: (tmp_path / name).read_text() for name in os.listdir(tmp_path)
             if name.endswith(".jpg")}  # fmt: skip
    assert found == {"Trip 01.jpg": "older", "Trip 02.jpg": "a.jpg", "Trip 03.jpg": "b.jpg",
                     "Trip 04.jpg": "c.jpg"}  # fmt: skip
    assert bring_back(production_db, way_back(last_run(production_db))).moved == 4  # type: ignore[arg-type]
    assert state(tmp_path) == before


def test_a_folder_with_a_hidden_file_of_the_finder(mine: Path, production_db: Session) -> None:
    carry_out(production_db, sort_plan(mine))
    (mine / "Pictures" / ".DS_Store").write_text("x")
    done = bring_back(production_db, way_back(last_run(production_db)))  # type: ignore[arg-type]
    assert done.kept == {"Pictures": "a hidden file lies in it"} and (mine / "Pictures").is_dir()
    assert last_run(production_db) is None


def test_unknown_kinds_only_on_request_and_keys_never(mine: Path) -> None:
    places = {move.source: move.target for move in sort_plan(mine, other=True).moves}
    assert places["strange.xyz"] == "Other/strange.xyz" and "server.key" not in places


def test_an_agent_with_a_shell_is_refused(
    mine: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.security.env_policy import INSIDE_AN_AGENT, EnvProfile, SubprocessEnvSanitizer

    for profile in (EnvProfile.CODEX, EnvProfile.COPILOT, EnvProfile.ANTIGRAVITY):
        assert SubprocessEnvSanitizer().sanitize(profile)[INSIDE_AN_AGENT] == "1"
    monkeypatch.setenv(INSIDE_AN_AGENT, "1")
    for words in (f"sort {mine}", "undo"):
        with pytest.raises(FileMoveError, match="Only a person"):
            files.run_words(production_db, words, PermissionGuard(), print)


def test_an_error_of_the_database_shows_no_name(production_db: Session) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    with pytest.raises(SQLAlchemyError) as failed:
        production_db.execute(text("insert into nowhere values (:n)"), {"n": "Sick note May.pdf"})
    assert "Sick" not in str(failed.value)


def test_no_other_way_in_exists(mine: Path) -> None:
    """Agents and models have no tool for it."""
    found = subprocess.run(
        ["grep", "-rln", "file_moves\\|carry_out", str(Path(file_moves.__file__).parents[1])],
        capture_output=True, text=True, check=False,
    ).stdout.split()  # fmt: skip
    names = {Path(name).name for name in found if name.endswith(".py") and "/tests/" not in name}
    assert names == {"file_moves.py", "files.py", "shell.py", "cli.py"}

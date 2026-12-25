# ruff: noqa: F811 - fixtures of other test files are used by name
"""Seniors plan and judge, free models carry out. The owner's rule of 25 December 2026."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal
from app.tests.test_k_tree import (  # noqa: F401
    ReadingLead,
    Writers,
    edits,
    lead_with,
    part,
    texts,
    tree,
    writers,
)
from app.tests.test_orchestration import groq, keychain  # noqa: F401
from app.tests.test_workflow_end_to_end import agents  # noqa: F401

WISH = "Write a.md and b.md for the launch"
FINE = 'All of it is right now.\n\nNOTES:\n{"notes": [], "still_wrong": []}'


def notes(*found: dict[str, str], words: str = "Two things are wrong.") -> str:
    return f"{words}\n\nNOTES:\n{json.dumps({'notes': [*found], 'still_wrong': []})}"


def note(path: str, line: str, wrong: str, right: str = "", put: str = "") -> dict[str, str]:
    return {"path": path, "line": line, "wrong": wrong, "right": right, "put": put}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.coding_run_service.free_again_in", lambda _problem: 0.0)


@pytest.fixture
def plan_() -> str:
    return tree([part(name.upper(), f"{name}.md") for name in "ab"])["say"]


def written(db: Session) -> str:
    return db.query(IntegrationProposal).one().diff_text


def test_the_senior_names_what_is_wrong_and_a_free_model_writes_it(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["It costs money.\n", "It is free.\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "It costs money.", "The facts say that it is free", "Say it is free"))
    lead = ReadingLead(plan_, said, FINE)
    out = lead_with(monkeypatch, texts, production_db, lead, WISH)
    _plan, review, look = lead.prompts
    assert "NOTES:" in review and "EDITS:" not in review, "it is not asked to write"
    assert "+It is free." in written(production_db) and "costs" not in written(production_db)
    job = writers.jobs[-1]
    assert job.startswith("a.md is nearly right") and "The facts say that it is free" in job
    assert "Say it is free" in job and "It costs money." in job
    assert "It is free." in look and "b is here." not in look, "only what changed"
    assert "Two things are wrong." in out and "still_wrong" not in out


def test_exact_words_are_put_in_without_any_model(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["It were free.\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "It were free.", "Grammar", put="It is free."))
    lead = ReadingLead(plan_, said)
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert "+It is free." in written(production_db)
    assert len(lead.prompts) == 2, "its own words need no second look"
    assert not [job for job in writers.jobs if "nearly right" in job]


def test_the_senior_writes_what_no_free_model_could(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    """The exception. Otherwise the work would stop when all free accounts are used up."""
    writers.texts = {"a.md": ["It costs money.\n"], "b.md": ["b is here.\n"]}  # Never another one.
    said = notes(note("a.md", "It costs money.", "It is free", "Say that it is free"))
    lead = ReadingLead(plan_, said, edits(("a.md", "It costs money.", "It is free.")))
    out = lead_with(monkeypatch, texts, production_db, lead, WISH)
    asked = lead.prompts[-1]
    assert "No free model could do this in a.md" in asked and "EDITS:" in asked
    assert "As you know them: a.md." in asked and "--- a.md ---" not in asked, "not shown again"
    assert "+It is free." in written(production_db)
    assert "so codex writes that" in out


def test_what_is_still_wrong_goes_round_once_more(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["One.\n", "Two.\n", "Three.\n"], "b.md": ["b is here.\n"]}
    first = notes(note("a.md", "One.", "Not one", "Three"))
    second = notes(note("a.md", "Two.", "Not two either", "Three"))
    lead = ReadingLead(plan_, first, second, FINE)
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert "+Three." in written(production_db) and len(lead.prompts) == 4


def test_after_the_last_look_the_senior_writes_so_that_nothing_stays_unseen(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": [f"{n}.\n" for n in ("One", "Two", "Three", "Four")], "b.md": ["b.\n"]}
    wrong = [notes(note("a.md", f"{n}.", "Not this", "Five")) for n in ("One", "Two", "Three")]
    lead = ReadingLead(plan_, *wrong, edits(("a.md", "Three.", "Five.")))
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert len([job for job in writers.jobs if "nearly right" in job]) == 2, "each look costs"
    assert "+Five." in written(production_db) and "EDITS:" in lead.prompts[-1]


def test_access_and_private_words_never_reach_a_free_model(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    (texts / "salaries.csv").write_text("name,pay\nMilena Novakova,48250\n", encoding="utf-8")
    writers.texts = {"a.md": ["One.\n", "Two.\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "One.", "Milena Novakova,48250 is missing", "Name her"))
    lead = ReadingLead(plan_, said, edits(("a.md", "One.", "One of us.")))
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert not any("48250" in job for job in writers.jobs)
    assert "+One of us." in written(production_db)


def test_an_answer_without_notes_is_asked_for_once_and_then_nobody_has_reviewed(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["a is here.\n"], "b.md": ["b is here.\n"]}
    lead = ReadingLead(plan_, "Looks good to me.", FINE)
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert "no JSON object after a line that says NOTES:" in lead.prompts[-1]
    assert "+a is here." in written(production_db)


def test_the_senior_can_be_let_write_again(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "seniors_only_review", False)
    writers.texts = {"a.md": ["a is here.\n"], "b.md": ["b is here.\n"]}
    lead = ReadingLead(plan_, edits(("a.md", "a is", "A is")))
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert "EDITS:" in lead.prompts[-1] and "+A is here." in written(production_db)


def test_a_file_that_no_free_model_could_write_is_written_by_the_senior_after_its_notes(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["a is here.\n"]}  # Nobody writes b.md.
    lead = ReadingLead(plan_, FINE, edits(("b.md", "", "b is here.\n")))
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    review, asked = lead.prompts[1:]
    assert "need not name them: b.md" in review
    assert "No free model could do this in b.md" in asked and "EDITS:" in asked
    diff = written(production_db)
    assert "+a is here." in diff and "+b is here." in diff


def test_a_warning_about_access_keeps_the_free_models_out(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["One.\n", "Two.\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "One.", "It names the wrong door", "Name the right one"))
    said += "\n\nSECURITY: ACCESS it tells everybody the password"
    lead = ReadingLead(plan_, said, edits(("a.md", "One.", "Three.")))
    out = lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert not [job for job in writers.jobs if "nearly right" in job]
    assert "+Three." in written(production_db) and "password" in out


def test_notes_about_other_files_change_nothing_and_are_told(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["a is here.\n"], "b.md": ["b is here.\n"]}
    wild = [note(name, "", "Change it", put="x") for name in ("brand.md", "../x.md", ".git/config")]
    lead = ReadingLead(plan_, notes(*wild))
    out = lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert "Not in a file of this step: brand.md" in out
    assert "brand.md" not in written(production_db).replace("brand.md says", "")


def test_what_a_test_proves_is_told_in_short_only_for_the_version_it_ran_on(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    from app.services import coding_run_service as service

    given: list[object] = []
    real = service.hand_over

    def watched(root: Path, names: list[str], *, tried: object) -> object:
        given.append((names, tried))
        return real(root, names, tried=tried)

    monkeypatch.setattr(service, "hand_over", watched)
    writers.texts = {"a.md": ["a is here.\n"], "b.md": ["b is here.\n"]}
    lead = ReadingLead(plan_, FINE)
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert given == [(["a.md", "b.md"], None)], "nothing ran, so nothing is proven"


def test_who_did_the_work_is_written_down(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    from app.database.models import TaskCheckpoint

    writers.texts = {"a.md": ["One.\n", "Two.\n"], "b.md": ["b were here.\n"]}
    said = notes(note("a.md", "One.", "Not one", "Two"),
                 note("b.md", "b were here.", "Grammar", put="b is here."))  # fmt: skip
    lead_with(monkeypatch, texts, production_db, ReadingLead(plan_, said, FINE), WISH)
    [row] = production_db.query(TaskCheckpoint).filter_by(checkpoint_type="senior_notes").all()
    assert row.payload_json["by_free"] == ["a.md"] and row.payload_json["by_senior"] == []
    assert row.payload_json["notes"] == 2 and row.payload_json["word_for_word"] == 1


def test_a_free_model_that_was_busy_gets_a_second_try_before_the_senior_writes(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    """13 of 19 failed repairs had only met a limit, and a senior did the work."""
    from app.services.coding_run_service import CodingRunService

    real, asked = CodingRunService._mend_files, []

    async def busy_at_first(self, task, root, wanted, paths):  # type: ignore[no-untyped-def]
        asked.append([*wanted])
        return [] if len(asked) == 1 else await real(self, task, root, wanted, paths)

    monkeypatch.setattr(CodingRunService, "_mend_files", busy_at_first)
    writers.texts = {"a.md": ["One.\n", "Two.\n"], "b.md": ["b is here.\n"]}
    lead = ReadingLead(plan_, notes(note("a.md", "One.", "Not one", "Two")), FINE)
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert asked == [["a.md"], ["a.md"]] and "+Two." in written(production_db)


def test_nobody_waits_long_for_a_free_model() -> None:
    from datetime import UTC, datetime, timedelta

    from app.services.delegated_step_service import free_again_in

    def until(**more: int) -> str:
        end = datetime.now(UTC) + timedelta(**more)
        return f"no eligible inference model (3 excluded: cooldown_until:{end.isoformat()})"

    assert 38 <= (free_again_in(until(seconds=40)) or 0) <= 43
    assert free_again_in(until(hours=2)) is None, "then the senior does it"
    assert free_again_in("[groq:rate_limited] 429 too many requests") == 62.0
    assert free_again_in("The patch changes nothing.") is None, "waiting makes no answer better"


def test_without_a_free_model_notes_would_only_be_a_detour(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    """All accounts were used up. The senior wrote notes, waited, and then the corrections too."""
    from app.services.coding_run_service import CodingRunService

    monkeypatch.setattr(CodingRunService, "_somebody_can_write", lambda _self, _task: False)
    writers.texts = {"a.md": ["a is here.\n"], "b.md": ["b is here.\n"]}
    lead = ReadingLead(plan_, edits(("a.md", "a is", "A is")))
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert "EDITS:" in lead.prompts[-1] and "+A is here." in written(production_db)


def test_if_the_free_models_run_dry_the_senior_goes_on_by_itself(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    from app.services.coding_run_service import CodingRunService

    async def nobody(self, task, root, wanted, paths):  # type: ignore[no-untyped-def]
        return []

    service = "app.services.coding_run_service"
    monkeypatch.setattr(f"{service}.free_again_in", lambda _problem: None)
    monkeypatch.setattr(CodingRunService, "_mend_files", nobody)
    monkeypatch.setattr(CodingRunService, "_why_not_repaired",
                        lambda *_a: "no eligible inference model (2 excluded: cooldown_until)")
    writers.texts = {"a.md": ["One.\n"], "b.md": ["b is here.\n"]}
    lead = ReadingLead(plan_, notes(note("a.md", "One.", "Not one", "Two")),
                       edits(("a.md", "One.", "Two.")))  # fmt: skip
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert len(lead.prompts) == 3 and "+Two." in written(production_db)


def test_a_repair_after_the_seniors_own_words_is_shown_to_it(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    """A test failed on its own words, a free model rewrote the file, and nobody looked."""
    from app.services.coding_run_service import CodingRunService

    async def tests_fail_once(self, _task, workspace, _paths):  # type: ignore[no-untyped-def]
        (Path(workspace.worktree_path) / "a.md").write_text("Written by a free model.\n")

    monkeypatch.setattr(CodingRunService, "_check_repairs", tests_fail_once)
    writers.texts = {"a.md": ["It were free.\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "It were free.", "Grammar", put="It is free."))
    lead = ReadingLead(plan_, said, FINE)
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert "Written by a free model." in lead.prompts[-1]


def test_a_file_with_something_private_in_it_stays_here(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    """The senior put a figure from the salaries into it, and then the whole file went out."""
    (texts / "salaries.csv").write_text("name,pay\nMilena Novakova,48250\n", encoding="utf-8")
    writers.texts = {"a.md": ["One.\nTwo.\n", "x\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "One.", "The figure", put="The top pay is 48250."),
                 note("a.md", "Two.", "Not clear", "Say what it is about"))  # fmt: skip
    lead = ReadingLead(plan_, said, edits(("a.md", "Two.", "It is about pay.")))
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert not [job for job in writers.jobs if "nearly right" in job]


@pytest.mark.parametrize("later", ["none", "INPUT a file is read"])
def test_a_warning_about_access_holds_for_the_whole_run(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str, later: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["One.\n", "Two.\n"], "b.md": ["b is here.\n"]}
    second = notes(note("a.md", "One.", "Not one", "Two")) + f"\n\nSECURITY: {later}"
    lead = ReadingLead(plan_, "Not readable.\n\nSECURITY: ACCESS it shows the password", second,
                       edits(("a.md", "One.", "Three.")))  # fmt: skip
    out = lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert not [job for job in writers.jobs if "nearly right" in job]
    assert "it shows the password" in out, "the serious one stays, whatever came later"


def test_a_file_of_any_kind_can_be_corrected(texts: Path, production_db: Session) -> None:
    """Every note about a JSON file was taken for one about a foreign file, and dropped."""
    from app.services.coding_run_service import CodingRunService

    may = CodingRunService._may_be_written
    (texts / "data.json").write_text('{"a": 1}\n')
    (texts / "broken.json").write_text('{"a": \n')
    names = ["data.json", "broken.json", "new.json", "new.toml", "new.py", "brand.md"]
    assert all(may(None, texts, name, names) for name in names)  # type: ignore[arg-type]
    for name in ("../x.md", ".git/config", "AGENTS.md", "other.md"):
        assert not may(None, texts, name, names), name  # type: ignore[arg-type]


def test_tests_that_still_fail_are_told_even_if_nothing_changed(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    from app.services.coding_run_service import CodingRunService

    left = ["\nThe tests still fail: 1 failed", "", ""]
    monkeypatch.setattr(CodingRunService, "_what_fails_now", lambda _self, _root: left.pop(0))
    writers.texts = {"a.md": ["It were free.\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "It were free.", "Grammar", put="It is free."))
    lead = ReadingLead(plan_, said, FINE)
    lead_with(monkeypatch, texts, production_db, lead, WISH)
    assert "The tests still fail" in lead.prompts[-1]


def test_a_part_that_only_changes_a_file_has_to_be_noted(texts: Path) -> None:
    """The senior was told that it comes later, and it never came."""
    from types import SimpleNamespace

    from app.services import coding_run_service as service

    plan = SimpleNamespace(parts=[
        SimpleNamespace(title="API", files=["new.md"]),
        SimpleNamespace(title="API docs", files=["brand.md"]),
        SimpleNamespace(title="Shop", files=["brand.md", "other.md"]),
    ])  # fmt: skip
    run = SimpleNamespace(db=None, _root_of=lambda _t: texts,
                          _not_done=[f"{n} (failed: x)" for n in ("API", "API docs", "Shop")],
                          _files_not_there=lambda *_a: ["new.md", "other.md"])  # fmt: skip
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service, "tree_of", lambda *_a: plan)
        later, now = service.CodingRunService._told_as_missing(run, None, [])  # type: ignore[arg-type]
    assert "new.md, other.md" in later
    assert "API docs (" in now and "Shop (" in now and "API (" not in now


def test_a_file_that_begins_like_a_heading_of_agentos_keeps_it_once(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["--- Menu ---\nTea were free.\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "Tea were free.", "Grammar", put="Tea is free."))
    lead_with(monkeypatch, texts, production_db, ReadingLead(plan_, said), WISH)
    assert written(production_db).count("--- Menu ---") == 1


@pytest.mark.parametrize("private", [None, "salaries.xlsx"])
def test_with_a_private_file_that_nobody_can_read_the_senior_writes_itself(
    texts: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch, private: str | None
) -> None:
    """No note could go out, so it wrote the notes and then all corrections."""
    from types import SimpleNamespace

    from app.database.models import Project, Task
    from app.services import coding_run_service as service

    if private:
        (texts / private).write_bytes(b"PK\x03\x04\x00\x00")
    project = Project(name="p", root_path=str(texts), default_branch="main")
    production_db.add(project)
    production_db.flush()
    task = Task(project_id=project.id, name="t", description="Write a.md", role_required="maker")
    production_db.add(task)
    production_db.commit()
    monkeypatch.setattr(service, "contract_of", lambda _task: SimpleNamespace(risk="low"))
    run = SimpleNamespace(db=production_db, _by_patch=True, _proposed=("m", ["a.md"], ""),
                          mend=object(), _root_of=lambda _task: texts,
                          _somebody_can_write=lambda _task: True)  # fmt: skip
    may = service.CodingRunService._may_only_review(run, task, False)  # type: ignore[arg-type]
    assert may is (private is None)


def test_a_warning_survives_a_run_that_breaks_off(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, plan_: str,
) -> None:  # fmt: skip
    from app.services import coding_run_service as service

    kept: list[object] = []
    monkeypatch.setattr(service, "keep_for_seniors", lambda _db, task: kept.append(task))
    writers.texts = {"a.md": ["One.\n"], "b.md": ["b is here.\n"]}
    said = notes(note("a.md", "One.", "Wrong door")) + "\n\nSECURITY: ACCESS the password is shown"
    lead_with(monkeypatch, texts, production_db, ReadingLead(plan_, said), WISH)
    assert kept, "its next message had no answer, and the next senior would not have known"

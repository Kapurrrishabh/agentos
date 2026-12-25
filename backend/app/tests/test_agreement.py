# ruff: noqa: F811 - fixtures of other test files are used by name
"""Ordinary texts of a small business in three languages: what contradicts, and what only looks so.

Most of these come from the acceptance review of 24 December, which found that prices with cents,
German dates and Hindi were not compared, and that the right file was sent back for repair.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.orchestration.agreement import against, lines_of, plain_number, suspicions
from app.orchestration.sentences import sentences
from app.orchestration.tree import Part, Question, Tree
from app.paths import resolve_app_paths
from app.services.private_files import PrivateFiles
from app.services.quality import (
    Entry,
    Shown,
    about_claim,
    basis_of,
    in_short,
    one_by_one,
    quality_of,
    too_short,
    wrong_ones,
)
from app.services.tree_work import Made, Opinion
from app.tests.fake_agent import install_fake_agent
from app.tests.test_k_tree import (  # noqa: F401
    Writers,
    keychain,
    texts,
    the_change,
    work,
    writers,
)
from app.tests.test_orchestration import groq  # noqa: F401
from app.tests.test_quality_record import committed, judge, kept, the_project  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, agents, git  # noqa: F401

TICKET, EVENT = "टिकट की कीमत ", "कार्यक्रम "
CONTRADICT = f"""
Tickets cost $12.50 at the door. | Tickets cost $15 at the door.
Sourdough loaf: €4.80 | Our sourdough loaf costs only €4 this week.
We are open Monday to Friday. | We are open Monday to Saturday.
Call us: 030 5550134 | Call us: 030 5550143
Write to hello@greenthread.example. | Write to info@greenthread.example.
Visit us at 21 Station Street. | Visit us at 12 Station Street.
Sie finden uns in der Bahnhofstraße 21. | Sie finden uns in der Bahnhofstraße 12.
The course takes 90 minutes. | The course takes 60 minutes.
Der Eintritt kostet 12,50 €. | Der Eintritt kostet 13,50 €.
Der Eintritt kostet 12.50 Euro. | Der Eintritt kostet 14 Euro.
Das Konzert ist am 18. Juni 2027. | Das Konzert ist am 19. Juni 2027.
Open from 9 am to 5 pm. | Open from 10 am to 5 pm.
The market opens at 7 am on Saturday. | The market opens at 8 am on Saturday.
Open 9 am Monday to Friday. | Open 8 am Monday to Friday.
Wir haben von 9 bis 17 Uhr offen. | Wir haben von 10 bis 17 Uhr offen.
Open Mon–Fri. | Open Mon–Sat.
Ruf uns an: 030 / 555 01 34 | Ruf uns an: 030 / 555 01 43
Call (212) 555-0134. | Call (212) 555-0143.
Der Eintritt kostet 15,- €. | Der Eintritt kostet 12,- €.
Call us: (212) 555-0134 | Call us: (312) 555-0134
The concert is on 06/18/2027. | The concert is on 06/19/2027.
--- Entry is free for 500 guests | Entry is free for 400 guests
{TICKET}₹500 है। | {TICKET}₹600 है।
{EVENT}18 जून को है। | {EVENT}19 जून को है।
"""
AGREE = f"""
The concert begins at 7:30 p.m. | Concert: 19:30
Doors open at 7 p.m., the concert begins at 8 p.m. | Doors 19:00, concert 20:00
Haircut £25.50 | We open at 9:00.
Sie finden uns an Stand 5 am Eingang. | Wir öffnen um 10 Uhr.
Der Kaffee kostet 2.80 Euro. | Wir öffnen um 8 Uhr.
{TICKET}₹५०० है। | {TICKET}₹500 है।
The order is worth ₹1,50,000. | The order is worth ₹150,000.
Lunch from 12 noon. | Lunch from 12:00 to 14:00.
Closed on 24/12/2026. | Closed on 24 December 2026.
We have repaired clothes for 12 years. | We have repaired clothes since 2014.
Call 030 5550134. | Call +49 30 5550134.
The course takes 90 minutes. | The course takes 1.5 hours.
Pay within 14 days. | Pay within 2 weeks.
Der Kurs dauert 60 Minuten. | Der Kurs dauert 1 Stunde.
The order is worth ₹12,50,000. | The order is worth ₹12.5 lakh.
Open 9 to 5 pm. | Open 9:00 to 17:00.
Open Mon to Fri. | Open Monday to Friday.
The workshop is from 10 to 12 pm. | The workshop is from 10:00 to 12:00.
The workshop is from 11 to 12:30 pm. | The workshop is from 11:00 to 12:30.
Our bar is open from 8 to 2 am. | Our bar is open from 20:00 to 2:00.
Wir sind in der Hauptstraße 5 am Markt. Offen ab 9 Uhr. | Offen ab 9 Uhr, Hauptstraße 5.
Komm zum Marktplatz 3 am Rathaus ab 9 Uhr. | Offen ab 9 Uhr am Marktplatz 3.
The warranty lasts 24 months. | The warranty lasts 2 years.
Ruf an: 030 123456 | Ruf an: +49 30 123456
Ruf an: 0431 12345 | Ruf an: +49 (0)431 12345
The order is worth ₹1,250,000. | The order is worth ₹12.5 lakhs.
"""
# Two things with a value each. Only a reader can tell, so a model is asked.
TWO_THINGS = """
Croissant: 1,80 € | Butter cake: 3,20 €
The small hall seats 40 guests. | The large hall seats 120 guests.
Sign up by 11 June. | The concert is on 18 June.
Mitglieder erhalten 10 % Rabatt. | Kinder erhalten 50 % Rabatt.
"""


def pairs_of(line: str) -> list:
    one, _, other = line.partition(" | ")
    texts = {name: lines_of(name, text) or [] for name, text in (("a.md", one), ("b.md", other))}
    return suspicions(texts).pairs


@pytest.mark.parametrize("line", CONTRADICT.strip().splitlines())
def test_a_contradiction_is_found(line: str) -> None:
    [pair] = pairs_of(line)
    assert pair.value != pair.other_value


@pytest.mark.parametrize("line", AGREE.strip().splitlines())
def test_the_same_in_other_words_is_none(line: str) -> None:
    assert pairs_of(line) == []


@pytest.mark.parametrize("line", TWO_THINGS.strip().splitlines())
def test_two_things_are_a_question_for_a_reader(line: str, judge) -> None:
    one, _, other = line.partition(" | ")
    judge.replies = [Opinion(answered={1}, judge="groq/x")]
    no, nobody = asyncio.run(judge._peer(Tree(), {"a.md": one, "b.md": other}))
    assert len(judge.sent) == 1 and (no, nobody) == ({}, [])


@pytest.mark.parametrize("line", ["It begins at 19:00. | Our lunch is at 12:30."])
def test_without_a_common_word_nobody_is_bothered(line: str, judge) -> None:
    one, _, other = line.partition(" | ")
    judge.replies = [None]
    assert asyncio.run(judge._peer(Tree(), {"a.md": one, "b.md": other})) == ({}, [])
    assert [item.result for item in judge.entries] == ["open"], "and still it is on record"


@pytest.mark.parametrize(
    ("number", "plain"),
    [("1,200", "1200"), ("1.200", "1200"), ("1,50,000", "150000"), ("12,50", "12.50"),
     ("12.50", "12.50"), ("1.234,56", "1234.56"), ("1,234.56", "1234.56"), ("5.00", "5")],
)  # fmt: skip
def test_numbers_are_read_as_people_write_them(number: str, plain: str) -> None:
    assert plain_number(number) == plain


def test_a_dot_does_not_always_end_a_sentence() -> None:
    text = "Das Konzert ist am 18. Juni 2027 in der St. Anna Kirche. Der Eintritt ist frei. " \
        "Wir treffen uns z. B. um 10 Uhr."
    assert sentences(text) == [
        "Das Konzert ist am 18. Juni 2027 in der St. Anna Kirche.",
        "Der Eintritt ist frei.",
        "Wir treffen uns z. B. um 10 Uhr.",
    ]
    assert sentences("**Phone number:** [please add]") == [], "a label claims nothing"
    assert sentences("We were 18. Now we are 20.") == ["We were 18.", "Now we are 20."]


def test_a_table_is_compared_too(judge) -> None:
    """The press text said 19:00, the schedule 20:00, and the screen "Consistency: 4 right"."""
    judge.replies = [Opinion(answered={1}, no={1: "19:00 and 20:00"})]
    files = {"press.md": "The concert begins at 19:00.",
             "schedule.csv": "time,what\n20:00,concert begins\n"}  # fmt: skip
    _no, nobody = asyncio.run(judge._peer(Tree(), files))
    assert "20:00, concert begins" in nobody[0]
    assert lines_of("long.csv", "a,b\n" * 100) is None, "a table with data is not read like this"
    assert lines_of("page.html", "<p>19:00</p>") is None


# -- who has to repair it --------------------------------------------------------------------------


def test_the_right_file_stays_as_it_is(judge, tmp_path: Path) -> None:
    """The facts knew only the opening hours, and the right flyer went back because of them."""
    (tmp_path / "brand.md").write_text("Our shop is open from 11:00 to 17:00.")
    files = {"flyer.md": "The workshop begins at 10:00.", "web.md": "The workshop begins at 11:00."}
    judge.replies = [Opinion(answered={1}, no={1: "10 and 11"})]
    no, nobody = asyncio.run(judge._peer(Tree(), files))
    assert no == {} and "10:00" in nobody[0] and "11:00" in nobody[0]
    # The person often says it in the request.
    judge.task.description = "x\nObjective: Two texts for our workshop. The workshop is at 10:00"
    judge.replies = [Opinion(answered={1}, no={1: "10 and 11"})]
    no, _nobody = asyncio.run(judge._peer(Tree(), files))
    assert list(no) == ["web.md"]


@pytest.mark.parametrize(
    "known",
    [
        "The workshop room is cleaned at 11:00.",
        "Last year the workshop began at 11:00.",
        "Our shop is open from 11:00 to 17:00.",
    ],
)
def test_a_fact_about_something_else_sends_nobody_back(known: str) -> None:
    one, other = ["The workshop begins at 10:00."], ["The workshop begins at 11:00."]
    [pair] = suspicions({"flyer.md": one, "web.md": other}).pairs
    assert against(pair, [known]) is None
    assert against(pair, [known, "The workshop begins at 10:00, bring an apron."]) == "web.md"


@pytest.mark.parametrize(
    ("known", "one", "other"),
    [
        ("Children pay 5 euros for the tour.", "Adults pay 8 euros for the tour.",
         "The tour costs 5 euros."),
        ("In winter the shop closes at 14:00.", "In summer the shop closes at 18:00.",
         "The shop closes at 14:00."),
        ("The small hall costs 40 euros.", "The large hall costs 90 euros.",
         "The hall costs 40 euros."),
        ("On Saturday the shop closes at 14:00.", "On Friday the shop closes at 18:00.",
         "The shop closes at 14:00."),
    ],
)  # fmt: skip
def test_a_fact_for_others_sends_nobody_back(known: str, one: str, other: str) -> None:
    pairs = suspicions({"flyer.md": [one], "web.md": [other]}).pairs
    assert {against(pair, [known]) for pair in pairs if pair.kind != "weekday"} == {None}


def test_strange_texts_take_no_time() -> None:
    """One line of 200,000 letters took minutes, and nothing else ran meanwhile."""
    began = time.monotonic()
    numbers = "\n".join(f"{n}{'1' * 390}" for n in range(500))
    long = "a" * 200_000
    for text in (long, f"# {long}", "a." * 100_000, "St. Anna, " * 4_000, " " * 100_000, numbers):
        suspicions({"a.md": lines_of("a.md", text) or [], "b.md": ["At 9:00."]})
        for line in (lines_of("a.md", text) or [])[:20]:
            basis_of(line, line)
    assert time.monotonic() - began < 6


def test_if_the_facts_know_both_nobody_goes_back() -> None:
    known = ["Adults pay 8 euros for tickets.", "Children pay 4 euros for tickets."]
    one, other = ["Tickets cost 8 euros."], ["Tickets cost 4 euros."]
    [pair] = suspicions({"a.md": one, "b.md": other}).pairs
    assert against(pair, known) is None


# -- what may be called confirmed ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sentence", "row", "basis"),
    [
        ("Tickets are 15 euros at the door and 12 in advance.",
         "Tickets: 15 euros at the door, 12 euros in advance", "stated"),
        ("Tickets are 12 euros at the door and 15 in advance.",
         "Tickets: 15 euros at the door, 12 euros in advance", "inferred"),
        ("Clay and glaze are not included.", "Clay and glaze are included.", "inferred"),
        ("Open the lid after fifteen minutes.", "Open the lid after 5 minutes.", "inferred"),
        ("Open the lid after five minutes.", "Open the lid after 5 minutes.", "stated"),
        ("Guides pay 6 euros a year.", "Guides pay 6 euros a month.", "inferred"),
        ("A course needs at most 6 people.", "A course needs at least 6 people.", "inferred"),
        ("Children pay nothing, members pay 4 euros.",
         "Members pay nothing, children pay 4 euros.", "inferred"),
        ("The spring workshop is on Saturday, 27 April 2027, from 10:00 to 13:00.",
         "The spring workshop is on Saturday, 27 March 2027, from 10:00 to 13:00.", "inferred"),
        ("The spring workshop is on Sunday, 27 March 2027, from 10:00 to 13:00.",
         "The spring workshop is on Saturday, 27 March 2027, from 10:00 to 13:00.", "inferred"),
        ("The full price is due within 14 weeks.", "The full price is due within 14 days.",
         "inferred"),
        ("The shop is open on Mondays from 9:00.", "The shop is closed on Mondays from 9:00.",
         "inferred"),
        ("Children over 14 pay the full price.", "Children under 14 pay the full price.",
         "inferred"),
        ("Kinder zahlen in der Woche nur 4 Euro.", "Mitglieder zahlen in der Woche nur 4 Euro.",
         "inferred"),
        ("It is free.", "It is free for private use.", "inferred"),
        ("The kiln is on from 10 am.", "The kiln is on from 10 pm.", "inferred"),
        ("Routes work offline.", "Routes that you have saved work offline.", "inferred"),
        ("A course needs 6 people.", "A course needs at least 6 people.", "inferred"),
        ("Doors open at 19:00.", "Doors open at 18:30, the concert begins at 19:00.", "inferred"),
        ("Adults pay 4 euros.", "Adults pay 8 euros, children 4 euros.", "inferred"),
        ("Open Tuesday to Friday 9:00 to 14:00.",
         "Open Tuesday to Friday 9:00 to 18:00, Saturday 9:00 to 14:00.", "inferred"),
        ("Der Laden hat montags ge\u00f6ffnet.",
         "Der Laden hat montags geschlossen und samstags ge\u00f6ffnet.", "inferred"),
        ("Parking is free.", "Parking is free after 18:00.", "inferred"),
        ("Parking is free.", "On Sundays parking is free.", "inferred"),
        ("Dogs are welcome.", "Dogs are welcome on the terrace.", "inferred"),
        ("The shop is open to 17:00.", "The shop is open from 17:00.", "inferred"),
        ("Members can pay in cash.", "Members have to pay in cash.", "inferred"),
        ("The concert begins at 19:00.", "Doors open at 18:30, the concert begins at 19:00.",
         "stated"),
        ("Children pay 4 euros.", "Adults pay 8 euros, children pay 4 euros.", "stated"),
        ("It is free for private use.", "Our app. It is free for private use. It works offline.",
         "stated"),
        ("टिकट की कीमत ₹500 है।", "टिकट की कीमत ₹500 है।", "stated"),
    ],
)  # fmt: skip
def test_the_same_words_need_the_same_sense(sentence: str, row: str, basis: str) -> None:
    assert basis_of(sentence, row) == basis


@pytest.mark.parametrize("name", ["old a.md", "draft.md", "t/old-invitation.md", "found_before"])
def test_a_draft_confirms_nothing(name: str) -> None:
    """ "Bring your own clay" came from the old draft, and it was called confirmed."""
    shown = Shown()
    shown.add(name, "Bring your own clay.")
    shown.add("golden.md", "The kiln is hot until five.")
    facts = {"yes": True, "why": "", "shown": shown, "judge": "", "own": False}
    weak = about_claim("a.md", "Bring your own clay.", said_source="L1", **facts)
    assert (weak.result, weak.basis, weak.source) == ("ok", "inferred", f"{name}:1")
    fact = about_claim("a.md", "The kiln is hot until five.", said_source="L2", **facts)
    assert fact.basis == "stated"


def test_a_fact_is_found_whatever_the_model_names() -> None:
    """ "Address: 21 Station Street" was without proof: the model had named an earlier step."""
    shown = Shown()
    shown.add("found_before", "Address: 21 Station Street")
    shown.add("draft.md", "Open Monday to Friday")
    shown.add("shop.md", "- Address: 21 Station Street\n- Open Tuesday to Friday")
    facts = {"yes": True, "why": "", "shown": shown, "judge": "g/x"}
    for named in ("L1", "", "nothing", "L99"):
        found = about_claim("a.md", "Address: 21 Station Street", said_source=named, own=False,
                            **facts)  # fmt: skip
        assert (found.basis, found.source) == ("stated", "shop.md:1"), named
        assert in_short([found])[0] == "Facts: 1 confirmed"
    own = about_claim("a.md", "Address: 21 Station Street", said_source="L1", own=True, **facts)
    assert in_short([own])[0] == "Facts: 1 a free model agrees", "it wrote that itself"
    draft = about_claim("a.md", "Open Monday to Friday", said_source="", own=False, **facts)
    assert draft.basis == "none", "a draft proves nothing, and another day is another day"
    wrong = about_claim("a.md", "Address: 21 Station Street", said_source="L1", own=False,
                        **{**facts, "yes": False})  # fmt: skip
    assert wrong.result == "not ok", "the words alone never outvote a reader"


@pytest.mark.parametrize(
    ("name", "row", "sentence"),
    [
        ("request", "Write faq.md with these questions: Are dogs allowed?", "Dogs are allowed."),
        ("request", "Say that breakfast is included.", "Breakfast is included."),
        ("faq.md", "Is breakfast included?", "Breakfast is included."),
        ("earlier_requests", "The party is on 5 May.", "The party is on 5 May."),
        ("facts.md", "Wrong in the old flyer: The workshop costs 25 euros. Right: 30 euros.",
         "The workshop costs 25 euros."),
        ("facts.md", "In December the shop is open on Sunday.", "The shop is open on Sunday."),
        ("facts.md", "In December, the shop is open on Sunday.", "The shop is open on Sunday."),
        ("facts.md", "Until May: the shop is open on Sunday.", "The shop is open on Sunday."),
    ],
)  # fmt: skip
def test_only_a_fact_without_a_condition_is_found(name: str, row: str, sentence: str) -> None:
    """A question in the request confirmed the answer that a model had invented."""
    shown = Shown()
    shown.add(name, row)
    found = about_claim("a.md", sentence, yes=True, said_source="", why="", shown=shown,
                        judge="g/x", own=False)  # fmt: skip
    assert found.basis == "none" and in_short([found])[0] == "Facts: 1 without proof"
    named = about_claim("a.md", sentence, yes=True, said_source="L1", why="", shown=shown,
                        judge="g/x", own=False)  # fmt: skip
    assert named.basis != "stated" or name in {"request", "earlier_requests"}


def test_a_yes_of_a_model_is_never_called_certain() -> None:
    yes = Entry(dimension="correctness", file="a.md", what="It is free.", result="ok",
                source="brand.md:3", basis="stated", by="another model")  # fmt: skip
    assert yes.confidence == "medium"
    assert yes.model_copy(update={"by": "program", "basis": "measured"}).confidence == "high"
    lone = yes.model_copy(update={"basis": "none", "source": ""})
    follows = yes.model_copy(update={"basis": "inferred"})
    assert in_short([yes, lone, follows])[0] == (
        "Facts: 1 confirmed, 1 a free model agrees, 1 without proof"
    )
    read = yes.model_copy(update={"basis": "read", "source": "", "dimension": "instructions"})
    assert in_short([read])[0] == "What you asked for: 1 a free model agrees"


def test_who_says_that_it_is_wrong() -> None:
    no = Entry(dimension="correctness", file="a.md", what="x", result="not ok", by="another model")
    measured = no.model_copy(update={"by": "program"})
    assert wrong_ones([no]) == "a free model says that 1 point is wrong"
    assert wrong_ones([measured, no, no]) == (
        "1 point is wrong and a free model says that 2 points are wrong"
    )
    assert wrong_ones([]) == ""


# -- what nobody has looked at ---------------------------------------------------------------------


def test_short_lines_are_named(judge) -> None:
    text = (
        "# Completely free for everybody, forever\n\n# About us\n\n"
        "Spendlog is free. It's free! Always open. Ad-free."
    )
    judge.replies = [Opinion(answered={1, 2}, source={1: "L2", 2: "L2"})]
    asyncio.run(judge._claims({"a.md": text}))
    said = [item.what for item in judge.entries if item.by != "nobody"]
    assert said == ["Completely free for everybody, forever", "Spendlog is free."]
    [over] = [item for item in judge.entries if item.by == "nobody"]
    assert "Always open." in over.what and over.result == "open"
    assert in_short([over]) == ["Nobody has checked: the facts, whether all of it is there, your "
                                "instructions, whether files agree, how it looks, whether it "
                                "works, safety"]  # fmt: skip
    judge.entries, judge.replies = [], [Opinion(answered={1})]
    asyncio.run(judge._claims({"a.md": "# Pottery for beginners\n\nSpendlog is free."}))
    assert [item.by for item in judge.entries] == ["another model"], "a title only names the text"


def test_two_sources_at_most() -> None:
    shown = Shown()
    shown.add("a.md", "one\ntwo\nthree")
    assert [name for name, _row in shown.find("L1, L2, L3")] == ["a.md:1", "a.md:2"]


def test_a_test_that_passed_says_nothing_about_a_file_it_does_not_name(
    production_db: Session, tmp_path: Path
) -> None:
    _task, change = the_project(production_db, tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_bill.py").write_text("import bill\ndata = 1\nassert data\n")
    names = ["prices.py", "contest.py", "latest_prices.py", "data.py", "bill.py"]
    for name in names:
        (tmp_path / name).write_text("X = 1\n")
    committed(production_db, change, tmp_path, names)
    passed = {"check_type": "unit_tests", "command": "pytest -q", "status": "PASSED"}
    change.verification_json = {"checks": [passed]}
    production_db.commit()
    left = [item for item in quality_of(production_db, change) if item.result == "open"]
    assert [item.file for item in left] == names[:-1] and "none of them names" in left[0].why


def test_a_go_test_stands_beside_its_file(production_db: Session, tmp_path: Path) -> None:
    """It belongs to the same package and brings nothing in."""
    _task, change = the_project(production_db, tmp_path)
    for name in ("prices.go", "prices_test.go", "tax.go"):
        (tmp_path / name).write_text("package shop\n")
    committed(production_db, change, tmp_path, ["prices.go", "tax.go"])
    passed = {"check_type": "unit_tests", "command": "go test", "status": "PASSED"}
    change.verification_json = {"checks": [passed]}
    production_db.commit()
    left = [item for item in quality_of(production_db, change) if item.result == "open"]
    assert [item.file for item in left] == ["tax.go"]


def test_a_file_of_short_lines_is_not_compared(production_db: Session, tmp_path: Path) -> None:
    """Beside another file one read "Facts: 1 confirmed", and nothing about the poster."""
    task, change = the_project(production_db, tmp_path)
    (tmp_path / "poster.md").write_text("Free entry!\nDogs welcome!\n")
    committed(production_db, change, tmp_path, ["a.md", "poster.md"])
    fact = Entry(dimension="correctness", file="a.md", what="It is free.", result="ok",
                 source="brand.md:3", basis="stated", by="another model")  # fmt: skip
    kept(production_db, task, tmp_path, [fact, too_short("poster.md", ["Free entry!"])])
    entries = quality_of(production_db, change)
    assert "Facts: 1 confirmed, 1 open" in in_short(entries)


def test_an_old_version_does_not_confirm_itself(judge, tmp_path: Path) -> None:  # noqa: F811
    """A wrong sentence of an earlier round was "confirmed" by the file it stands in."""
    text = "The dragon has three wings."
    (tmp_path / "about.md").write_text(text)
    judge.replies = [None]
    asyncio.run(judge._claims({"about.md": text}))
    facts = judge.sent[0]["facts"]
    assert "--- old about.md ---" in facts and "text_before" not in judge.sent[0]
    [mark] = [line.partition("|")[0] for line in facts.splitlines() if "wings" in line]
    judge.entries, judge.replies = [], [Opinion(answered={1}, source={1: mark})]
    asyncio.run(judge._claims({"about.md": text}))
    assert [(item.source, item.basis) for item in judge.entries] == [("old about.md:1", "inferred")]
    assert judge._known_lines({"about.md"}) and text not in judge._known_lines({"about.md"})


def test_a_part_about_a_private_file_stays(judge, tmp_path: Path) -> None:  # noqa: F811
    """A plan can name what it likes. Only the words of the person release such a file."""
    (tmp_path / "salaries.md").write_text("Ana: 4,250")
    judge.made = Made()
    part = Part(title="One", job="Put the new numbers in", files=["salaries.md"])
    assert judge._stays(part) and "salaries.md stays here" in judge.made.why["One"]
    told = Part(title="Two", job="Write that Ana earns 4,250 euros", files=["page.md"])
    assert judge._stays(told), "a lead that has read it can tell the worker"
    assert not judge._stays(Part(title="Two", job="Write 250 words", files=["page.md"]))
    ask = Question(file="page.md", ask="Does it say that Ana gets 4,250?")
    judge.replies = []
    no, nobody = asyncio.run(judge._peer(Tree(questions=[ask]), {"page.md": "Hello there."}))
    assert no == {} and "stays here" in nobody[0] and judge.sent == []
    judge.private = PrivateFiles("Change salaries.md", tmp_path)
    assert not judge._stays(part) and not judge._stays(told)


@pytest.mark.parametrize(
    ("words", "limits", "says"),
    [
        (112, {"max_words": 110}, "Take out 7 words."),
        (101, {"max_words": 100, "min_words": 100}, "Take out 1 word."),
        (90, {"max_words": 100, "min_words": 95}, "Add 9 words."),
        (99, {"max_words": 100, "min_words": 95}, None),
        (90, {"max_words": 8, "min_words": 500}, None),  # Nothing can meet both.
    ],
)
def test_how_much_is_too_much(words: int, limits: dict[str, int], says: str | None) -> None:
    from app.orchestration.outcome import Condition
    from app.services.coding_run_service import _by_how_much

    asked = [Condition(file="a.md", rule=rule, value=value) for rule, value in limits.items()]
    assert _by_how_much(asked, "a.md", "word " * words) == ([f"a.md: {says}"] if says else [])


def test_a_deleted_file_has_nothing_to_compare(production_db: Session, tmp_path: Path) -> None:
    _task, change = the_project(production_db, tmp_path)
    git(tmp_path, "rm", "-q", "a.md")
    (tmp_path / "b.md").write_text("It is free.\n")
    committed(production_db, change, tmp_path, ["a.md", "b.md"])
    assert [item.file for item in quality_of(production_db, change)] == ["b.md"]


def test_the_newest_record_counts(production_db: Session, tmp_path: Path) -> None:
    task, change = the_project(production_db, tmp_path)
    for result in ("not ok", "ok"):
        kept(production_db, task, tmp_path, [
            Entry(dimension="correctness", file="a.md", what="It is free.", result=result,
                  source="brand.md:3", basis="stated", by="another model")
        ])  # fmt: skip
    assert [item.result for item in quality_of(production_db, change)] == ["ok"]


def test_several_files_are_never_called_consistent(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["It is free."]}
    more = {"posts/more.md": "It works offline.\n"}
    install_fake_agent(agents, "copilot", [{"write": more, "say": "Two files."}] * 3)
    term = Terminal(production_db, texts)
    term.type("/permission AUTO_EDIT")
    wish = "Write a post for the launch"
    term.shell.run_objective(wish, agent="copilot", scope="posts/")
    entries = quality_of(production_db, the_change(production_db))
    [whole] = [item for item in entries if len(item.files) > 1]
    assert set(whole.files) == {"posts/new.md", "posts/more.md"} and whole.result == "open"
    assert "cannot see swapped values, names and" in whole.why
    assert "Files agree: 1 open" in in_short(entries)


def test_a_doubt_is_said_only_once(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """If no free model answered, the last look and the comparison after it both said it."""
    monkeypatch.setattr("app.services.tree_work.TreeWork._second_opinion", _nobody_answers)
    writers.texts = {"posts/new.md": ["It is free."]}
    more = {"posts/a.md": "The tour for guests is at 10:00.\n",
            "posts/b.md": "The tour for guests is at 11:00.\n"}  # fmt: skip
    install_fake_agent(agents, "copilot", [{"write": more, "say": "Done."}] * 2)
    term = Terminal(production_db, texts)
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective("Write a post for the launch", agent="copilot", scope="posts/")
    entries = quality_of(production_db, the_change(production_db))
    about = [item for item in entries if item.dimension == "consistency" and "11:00" in item.what]
    assert len(about) == 1 and about[0].result == "open"


async def _nobody_answers(*_args: object, **_more: object) -> None:
    return None


@pytest.mark.parametrize(
    ("file", "text"),
    [
        ("salaries-overview.md", "Everybody here earns MARKER."),  # Only the plan chose this name.
        ("overview.md", "Ana gets 4,250 euros, says MARKER."),  # The number is from salaries.md.
    ],
)
def test_what_comes_from_a_private_file_gets_no_last_look(
    file: str, text: str, texts: Path, agents: Path, writers: Writers, production_db: Session,
    keychain: dict,
) -> None:  # fmt: skip
    (texts / "salaries.md").write_text("Ana: 4,250")
    git(texts, "add", "-A")
    git(texts, "commit", "-qm", "salaries")
    writers.read = {"file": file, "checks": [], "questions": []}
    writers.texts = {file: ["Nobody knows it yet."]}
    install_fake_agent(agents, "copilot", [{"write": {file: text}, "say": "Done."}] * 2)
    work(Terminal(production_db, texts), "Write an overview of what everybody earns")
    assert "MARKER" in git(texts, "show", f"{the_change(production_db).head_commit}:{file}")
    assert "MARKER" not in str(writers.sent) and "4,250" not in str(writers.sent)


def test_the_log_keeps_no_line_of_a_private_file(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    more = {"posts/salaries.md": "The fee for the MARKER tour is 5 euros.\n",
            "posts/flyer.md": "The fee for the tour is 8 euros.\n"}  # fmt: skip
    writers.texts = {"posts/new.md": ["It is free."]}
    install_fake_agent(agents, "copilot", [{"write": more, "say": "Done."}] * 2)
    term = Terminal(production_db, texts)
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective("Write a post for the launch", agent="copilot", scope="posts/")
    assert "MARKER" in term.buffer.getvalue(), "the person sees it"
    log = (resolve_app_paths().logs_dir / "agentos.jsonl").read_text()
    assert "coding_run_finished" in log and "MARKER" not in log
    assert "MARKER" not in str(writers.sent)


def test_a_file_that_stays_here_is_compared_all_the_same() -> None:
    """Six pairs of other files came first, and nobody heard of the other fee."""
    from app.services.coding_run_service import CodingRunService

    many = {f"{n}.md": f"We meet at {n + 9}:00 for tour {n}." for n in range(9)}
    texts = {**many, "salaries.md": "The fee for the tour is 5 euros.",
             "flyer.md": "The fee for the tour is 8 euros."}  # fmt: skip
    known = frozenset(
        str(pair)
        for _ in range(9)
        for pair in suspicions({name: [text] for name, text in many.items()}).pairs
    )
    texts = dict(sorted(texts.items(), key=lambda item: item[0] in many))
    doubts, entries = CodingRunService._unseen_differences(texts, known)
    assert not known & {item.what for item in entries}, "that was said already"
    assert any("5 euros" in doubt and "8 euros" in doubt for doubt in doubts)
    assert entries and {item.result for item in entries} == {"open"}


# -- the screen ------------------------------------------------------------------------------------


def test_a_person_reads_what_is_wrong_before_deciding(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    limit = {"rule": "max_words", "value": 100, "because": "at most 100 words"}
    writers.read = {"file": "posts/new.md", "questions": [], "checks": [limit]}
    writers.wrong = {"wings": "nothing says that"}
    writers.texts = {"posts/new.md": ["It is free. It has wings."]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)
    out = work(term, "Write a post for the launch, at most 100 words")
    assert "What was checked:" in out and "Facts: 1 confirmed, 1 wrong" in out, out
    change = the_change(production_db)
    assert term.shell._found_wrong(change) == ", but a free model says that 1 point is wrong"
    labels = [name for name, _lines in one_by_one(quality_of(production_db, change))]
    assert labels[0] == "Facts" and "What you asked for" in labels

# ruff: noqa: F811 - fixtures of other test files are used by name
"""What sounds private leaves this Mac through no door, unless the person has named it.

From the security reviews of 24 December: a remark, a plan, a crash, an old issue and the look-ups
of a free worker each carried the same salary out.
"""

from __future__ import annotations

import asyncio
import time
import tracemalloc
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, ProjectIssue, Task
from app.delegation.service import DelegationRequest, DelegationService
from app.memory.context_files import ContextFiles
from app.memory.issues import report_issue
from app.memory.packet import PacketBuilder
from app.memory.projector import update_memory
from app.orchestration.parts import Part
from app.orchestration.tree import Tree
from app.services.private_files import MAX_READ, PrivateFiles, carries
from app.services.project_service import ensure_project
from app.services.surroundings import is_named, may_be_shown, sounds_private
from app.services.tree_work import Made, TreeWork
from app.tests.fake_agent import install_fake_agent
from app.tests.test_k_tree import (  # noqa: F401
    Writers,
    edits,
    keychain,
    texts,
    work,
    writers,
)
from app.tests.test_orchestration import groq  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, agents, git  # noqa: F401
from app.tools.dev_tools import SharedDevToolService

PEOPLE = "name,address,since\nJane Doe,14 Elm St,2019\nBob Ray,2 Oak Rd,2020\n"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    (tmp_path / "brand.md").write_text("The tour costs 1,200 euros. We are open since 2019.\n")
    return tmp_path


def private(home: Path, wish: str = "Write a page", **files: str) -> PrivateFiles:
    for name, text in files.items():
        path = home / name.replace("__", "/").replace("_dot_", ".")
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    return PrivateFiles(wish, home)


# -- names -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["salaries.md", "gehaelter.md", "Geh\u00e4lter.csv", "kunden.md", "vertrag.md", "privat.md",
     "wages_2026.csv", "patients.csv", "employees.md", "data/salaries.csv", "rechnung-12.pdf",
     "income_tax_2025.md", "internal_prices.md", "cv_ana.md", "lebenslauf.md", "customers.sql",
     "patients.ipynb", "payroll/may.csv", "stundenlohn.md", "krankmeldung.md",
     "customers/acme/notes.md", "journal/2026-03-01.md", "personal/ana.md", "tax/2025.md",
     "bank/loan.md", "health/blood-test.md", "invoice/04.md", "customer/acme.md",
     "steuer/2025.md", "gesundheit/befund.md", "medical/report.html", "private/letter.html",
     "customers/acme/offer.html", "customers/acme/migrations/plan.md",
     "private/migrations/ana.md", "internal/strategy.md", "client/offer.md",
     "application/letter.md", "client/prices.csv", "private/templates/letter.html",
     "medical/client/report.html", "customers/app/offer.html"],
)  # fmt: skip
def test_what_sounds_private_in_two_languages(name: str) -> None:
    assert sounds_private(name, "Write a page about our company")
    assert not sounds_private(name, f"Write a page from {name}")


@pytest.mark.parametrize(
    "name",
    ["client.py", "client/src/App.css", "client/index.html", "client/package.json", "a.md",
     "client/favicon.ico", "internal/README.md", "health.py", "berechnung.md", "steuerung.md",
     "belohnung.md", "international.md", "templates/customers/list.html",
     "app/migrations/003_customers.sql", "src/main/resources/application.yml"],
)  # fmt: skip
def test_programs_and_ordinary_names_are_not_private(name: str) -> None:
    assert not sounds_private(name, "Repair it")


@pytest.mark.parametrize(
    ("wish", "name", "named"),
    [
        ("Write a post on how we protect customer data", "customer.csv", False),
        ("Write about health data", "health.csv", False),
        ("Do not use salaries.md", "salaries.md", False),
        ("Write a page without salaries.md", "salaries.md", False),
        ("Schreibe es, aber nicht aus salaries.md", "salaries.md", False),
        ("Do not use contacts.md or salaries.md", "salaries.md", False),
        ("Leave salaries.md out", "salaries.md", False),
        ("Keep salaries.md private", "salaries.md", False),
        ("Use brand.md instead of salaries.md", "salaries.md", False),
        ("Do not change the layout, but use salaries.md", "salaries.md", True),
        ("salaries.md must not be used", "salaries.md", False),
        ("Schreibe es, salaries.md bitte nicht verwenden", "salaries.md", False),
        ("Use everything but salaries.md", "salaries.md", False),
        ("Do not use a.md, b.md or salaries.md", "salaries.md", False),
        ("Do not use brand.md, contacts.md, or salaries.md", "salaries.md", False),
        ("Do not quote names, numbers or anything from salaries.md", "salaries.md", False),
        ("Please do not, under any circumstances, use salaries.md", "salaries.md", False),
        ("Never, ever use salaries.md", "salaries.md", False),
        ("Nimm alles au\u00dfer salaries.md", "salaries.md", False),
        ("Use all files but salaries.md", "salaries.md", False),
        ("Use neither brand.md nor salaries.md", "salaries.md", False),
        ("Nimm weder brand.md noch salaries.md", "salaries.md", False),
        ("Keep salaries.md to yourself", "salaries.md", False),
        ("Keep salaries.md in the drawer", "salaries.md", False),
        ("Do not use private tables, e.g. salaries.md", "salaries.md", False),
        ("Do not use:\n- brand.md\n- salaries.md", "salaries.md", False),
        ("K\u00fcrze noch vertrag.md", "vertrag.md", True),
        ("There is also salaries.md. Please don't use it", "salaries.md", False),
        ("You mustn't use salaries.md", "salaries.md", False),
        ("Do not guess. Use salaries.md", "salaries.md", True),
        ("Without changing the meaning, shorten contract.md", "contract.md", True),
        ("Write no more than 100 words about contract.md", "contract.md", True),
        ("Summarise invoice.md and leave out the addresses", "invoice.md", True),
        ("Keep contract.md short", "contract.md", True),
        ("Shorten contract.md so that it is not boring", "contract.md", True),
        ("Use salaries.md, not your memory", "salaries.md", True),
        ("Use the customers table", "customers.csv", True),
        ("Use the sales data", "sales.csv", True),
        ("Make a flyer. Do not use orders.csv", "orders.csv", False),
        ("Use everything except orders.xml", "orders.xml", False),
        ("Make a flyer from orders.csv", "orders.csv", True),
        ("Do not use the orders table", "orders.xlsx", False),
        ("Read orders.csv but do not change it", "orders.csv", True),
        ("Read orders.csv. Do not change it.", "orders.csv", True),
        ("Make a flyer from orders.csv. Do not use emojis, keep it short.", "orders.csv", True),
        ("List all in orders.csv that are not paid", "orders.csv", True),
        ("Don't guess, take the prices from orders.csv", "orders.csv", True),
        ("Write a text without emojis from orders.csv", "orders.csv", True),
        ("Look at orders.csv, but do not show it to anybody", "orders.csv", False),
        ("Look at salaries.md, but do not show it to anybody", "salaries.md", False),
        ("Make a flyer. Do not use orders.dat", "orders.dat", False),
        ("Make a chart. orders.csv must not be shown", "orders.csv", False),
        ("Use prices.csv instead of orders.csv", "orders.csv", False),
        ("Use prices.csv instead of orders.csv", "prices.csv", True),
        ("Do not copy menu.md word for word", "menu.md", True),
        # Of the security review.
        ("Make a chart. Keep orders.csv private", "orders.csv", False),
        ("Make a chart. Keep orders.csv to yourself", "orders.csv", False),
        ("Use orders.csv, but keep it to yourself", "orders.csv", False),
        ("Make a chart. orders.csv (confidential)", "orders.csv", False),
        ("orders.csv must not leave this Mac", "orders.csv", False),
        ("Nobody may see orders.csv", "orders.csv", False),
        ("Do not display orders.csv", "orders.csv", False),
        ("Exclude orders.csv", "orders.csv", False),
        ("Use prices.csv rather than orders.csv", "orders.csv", False),
        ("Take everything apart from orders.csv", "orders.csv", False),
        ("orders.csv and prices.csv must not be shown", "orders.csv", False),
        ("orders.csv darf nicht gezeigt werden", "orders.csv", False),
        ("orders.csv ist vertraulich", "orders.csv", False),
        ("Lass orders.csv weg", "orders.csv", False),
        ("Make a page from orders.csv. Show no names.", "orders.csv", True),
        ("Nimm orders.csv und schreibe nicht mehr als 80 W\u00f6rter", "orders.csv", True),
        ("Make a chart. orders.csv stays on this Mac", "orders.csv", False),
        ("Make a chart and keep orders.csv here", "orders.csv", False),
        ("orders.csv is only for me", "orders.csv", False),
        ("Don't tell anyone what is in orders.csv", "orders.csv", False),
        ("Do not make the post longer than 80 words, and use orders.csv", "orders.csv", True),
        ("Do not write less than 80 words about orders.csv", "orders.csv", True),
        ("Do not touch app.py", "app.py", True),
        ("Do not use app.py", "app.py", True),
        ("Do not use the orders file", "orders.dat", False),
        ("strategy.md is confidential", "strategy.md", False),
        ("Keep notes.md to yourself", "notes.md", False),
        ("Nobody may see plan.txt", "plan.txt", False),
        ("Do not quote plan.txt", "plan.txt", True),
        ("Keep plan.txt short", "plan.txt", True),
        ("Do not publish post.md yet", "post.md", True),
        ("Shorten the private post in post.md", "post.md", True),
        # Written before the rule was looked at again.
        ("Turn stock.csv into a chart, but don't touch the colours", "stock.csv", True),
        ("Compare stock.csv with last year; no jokes please", "stock.csv", True),
        ("From stock.csv make three posts. Never write more than 80 words.", "stock.csv", True),
        ("Use stock.csv. Do not invent anything that is not in it.", "stock.csv", True),
        ("Please summarise stock.csv, and do not forget the totals", "stock.csv", True),
        ("I want a page with the numbers of stock.csv. Do not use red.", "stock.csv", True),
        ("Use only stock.csv", "stock.csv", True),
        ("Why are the totals in stock.csv not right?", "stock.csv", True),
        ("Sort stock.csv, do not delete rows", "stock.csv", True),
        ("Write a report on stock.csv without any introduction", "stock.csv", True),
        ("Check that stock.csv does not contain duplicates", "stock.csv", True),
        ("Not everything matters: take the top five of stock.csv", "stock.csv", True),
        ("Make a chart. Don't use stock.csv for it", "stock.csv", False),
        ("Everything except stock.csv may be read", "stock.csv", False),
        ("Write the post without stock.csv", "stock.csv", False),
        ("stock.csv is confidential, so make up the numbers", "stock.csv", False),
        ("Leave stock.csv alone and write the post", "stock.csv", False),
        ("Do not send stock.csv to anyone", "stock.csv", False),
        ("Please ignore stock.csv", "stock.csv", False),
        ("You may look at the folder, but never open stock.csv", "stock.csv", False),
        ("There is a file stock.csv. Do not read it.", "stock.csv", False),
        ("Skip stock.csv", "stock.csv", False),
        ("Do not include any rows from stock.csv in the post", "stock.csv", False),
    ],
)
def test_only_a_real_name_releases_a_file(wish: str, name: str, named: bool) -> None:
    assert is_named(name, wish) is named


def test_a_no_to_a_private_file_is_an_alarm_all_the_same(tmp_path: Path) -> None:
    """The job of a plan stays here if it speaks of the file, whatever it says about it."""
    (tmp_path / "salaries.md").write_text("Ana earns 4,250 euros\n")
    kept = PrivateFiles("Write a page", tmp_path)
    assert kept.in_work("Use salaries.md for the average, but do not show it") == "salaries.md"


def test_a_refusal_needs_the_name_of_the_file() -> None:
    """"licenses" is not LICENSE, and all pictures of that project stayed here."""
    assert may_be_shown("LICENSE", "How many licenses did we sell? Make a chart from sales.csv")
    assert may_be_shown("utils.py", "Use test_utils.py")
    assert may_be_shown("app.py", "Do not touch app.py")
    assert not may_be_shown("orders.dat", "Do not use the orders file")
    assert not may_be_shown("strategy.md", "strategy.md is confidential")
    assert may_be_shown("menu.md", "Do not copy menu.md word for word")


@pytest.mark.parametrize(
    ("name", "said", "stays"),
    [("orders.csv", "Fix table.py. Do not use orders.csv", True),
     ("orders.csv", "Fix table.py with orders.csv", False),
     ("orders.csv", "Fix table.py", False), ("table.py", "Do not touch table.py", False),
     ("notes.md", "Fix table.py. Keep notes.md to yourself", True)],
)  # fmt: skip
def test_a_no_counts_in_a_task_about_code_too(
    name: str, said: str, stays: bool, tmp_path: Path
) -> None:
    """Chosen files, look-ups and MCP only ask this one, and it knew nothing of a refusal."""
    (tmp_path / name).write_text("Ana Lee paid 48213 euros for the blue lamp\n")
    kept = PrivateFiles(said, tmp_path)
    assert kept.stays(name) is stays
    assert (kept.in_work("Ana Lee paid 48213 euros for the blue lamp") == name) is stays


# Bug reports, wishes about the result, and refusals. A longer list of words took 18 of the bug
# reports for a refusal, and the next one 11 of the wishes. What needs understanding, such as
# "hands off orders.csv", is not known to this rule (F-379).
REPORTS = [
    ("Add a button. Do not touch package.json", "package.json", False),
    ("Leave package.json alone", "package.json", False),
    ("Why is config.yaml not used?", "config.yaml", False),
    ("Why is settings.json not read?", "settings.json", False),
    ("Make a table from orders.csv. If a row has no date, do not include it.", "orders.csv", False),
    ("Exclude rows from sales.csv where the amount is 0", "sales.csv", False),
    ("Nobody can open export.xlsx, repair it", "export.xlsx", False),
    ("Nobody can read menu.html on a phone", "menu.html", False),
    ("Die App kann settings.json nicht lesen", "settings.json", False),
    ("There is a file stock.csv. Do not read it.", "stock.csv", True),
    ("Look at orders.csv, but do not show it to anybody", "orders.csv", True),
    ("Nobody may see orders.csv", "orders.csv", True),
    ("orders.csv darf nicht gezeigt werden", "orders.csv", True),
    ("Exclude orders.csv", "orders.csv", True),
    ("Make a chart from sales.csv, do not show the legend", "sales.csv", False),
    ("Use prices.csv - never mention discounts", "prices.csv", False),
    ("Write a post from menu.json (don't use emojis)", "menu.json", False),
    ("Make a flyer from orders.csv. Do not use emojis in this flyer.", "orders.csv", False),
    ("Sum up orders.csv. Do not include anything that is not in the table.", "orders.csv", False),
    ("Make a chart from sales.csv. Do not use colours that are too bright.", "sales.csv", False),
    ("Do not show empty rows in orders.csv", "orders.csv", False),
    ("Why does the app not read settings.json?", "settings.json", False),
    ("docker-compose.yml should not use port 80", "docker-compose.yml", False),
    ("Do not use tabs in config.yaml", "config.yaml", False),
    ("Do not use red in theme.scss", "theme.scss", False),
    ("Use prices.csv, but do not mention discounts", "prices.csv", False),
    ("Make a table from orders.csv without the addresses", "orders.csv", False),
    ("The chart from sales.csv has no title, add one", "sales.csv", False),
    ("Fix export.json, the app can not read it", "export.json", False),
    ("prices.md is missing private lessons", "prices.md", False),
    ("index.html: internal links are broken", "index.html", False),
    ("orders.csv is confidential because it has addresses", "orders.csv", True),
    ("strategy.md is confidential until May", "strategy.md", True),
    ("orders.csv is private to me", "orders.csv", True),
    ("orders.csv: do not use", "orders.csv", True),
    ("Do not use a.csv or orders.csv", "orders.csv", True),
    ("Read orders.csv, but do not show it to anybody", "orders.csv", True),
    ("billing.py is not used anywhere, delete it", "billing.py", False),
    ("The button in header.html does not open the menu", "header.html", False),
    ("export.py never writes the last row", "export.py", False),
    ("settings.yaml is not read when the server starts", "settings.yaml", False),
    ("Users can't see their orders, look at orders.py", "orders.py", False),
    ("The tests do not include cache.py, add some", "cache.py", False),
    ("config.toml isn't found on Windows", "config.toml", False),
    ("Why does report.py not show totals?", "report.py", False),
    ("upload.js sends the file twice, it should not do that", "upload.js", False),
    ("The import cannot read data.json", "data.json", False),
    ("README.md does not mention the new command", "README.md", False),
    ("Make router.py private methods shorter", "router.py", False),
    ("Nothing happens when I run sync.py", "sync.py", False),
    ("login.html has no error message, show one", "login.html", False),
    ("The parser ignores comments in rules.yaml, that is wrong", "rules.yaml", False),
    ("Do not print passwords in auth.py", "auth.py", False),
    ("utils.py: secret keys are logged, remove that", "utils.py", False),
    ("schema.json does not contain the new field", "schema.json", False),
    ("menu.csv is not sorted, sort it", "menu.csv", False),
    ("Rename confidential.py to notes.py", "confidential.py", False),
    ("Leave members.csv as it is and only read it", "members.csv", False),
    ("mailer.py does not send attachments", "mailer.py", False),
    ("parser.py does not read empty lines", "parser.py", False),
    ("Fix chart.py, it does not read the file", "chart.py", False),
    ("The app cannot read the settings from config.py", "config.py", False),
    ("Do not show the password in login.py", "login.py", False),
    ("Fix server.py, internal server error on login", "server.py", False),
    ("index.html: internal links are broken", "index.html", False),
    ("prices.md: private lessons now cost 45 euros", "prices.md", False),
    ("The app does not read config.yaml", "config.yaml", False),
    ("Build the page. customers2.csv must not be shown", "customers2.csv", True),
    ("Fix the import. Don't use orders.csv for the tests", "orders.csv", True),
    ("orders.csv (confidential)", "orders.csv", True),
    ("orders.csv is confidential", "orders.csv", True),
    ("Fix table.py. Please never open orders.csv", "orders.csv", True),
    ("Do not send orders.json to anybody", "orders.json", True),
    ("Keep orders.xlsx to yourself", "orders.xlsx", True),
    ("orders.csv is not to be shown to anyone", "orders.csv", True),
    ("Do not use orders.csv", "orders.csv", True),
    ("plan.txt is private", "plan.txt", True),
]


@pytest.mark.parametrize(("said", "name", "stays"), REPORTS)
def test_a_bug_report_is_no_refusal(said: str, name: str, stays: bool) -> None:
    """18 of these files were kept from the free models that were to repair them."""
    assert PrivateFiles(said, Path("/nowhere")).stays(name) is stays


def test_many_mentions_need_little_memory() -> None:
    text = ("x" * 2000 + ". Do not use orders.csv. ") * 2000
    tracemalloc.start()
    began = time.monotonic()
    assert not is_named("orders.csv", text)
    _now, most = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert most < 40_000_000 and time.monotonic() - began < 20


# -- texts -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("remark", "files"),
    [
        ("Ana gets 3,500", {"payroll_dot_xlsx": "\0binary"}),
        ("As in the table, 3,500", {"data__salaries_dot_csv": "Ana,3500",
                                    "_dot_gitignore": "data/"}),
        ("The payroll says Ana earns too little", {"salaries_dot_md": "x"}),
        ("Ana gets 2000", {"salaries_dot_md": "Ana: 2,000"}),
        ("The door code is 4711", {"passwords_dot_txt": "door 4711"}),
        ("See staff.json: Ana 4,000", {"salaries_dot_md": "Ana 4000"}),
        ("Anas Gehalt ist 4.000", {}),
        ("Ana is pregnant", {"medical_dot_md": "Ana: pregnant since May"}),
        ("Take the address of Jane Doe", {"customers_dot_csv": PEOPLE}),
        ("Ana gets a pay of 2000", {"salaries_dot_md": "Ana: 2,000"}),
        ("Ana gets 4,250", {"salaries_dot_md": "Ana: 4 250"}),
        ("Take the address of Jane Doe", {"customers_dot_xlsx": "\0"}),
        ("Ana has HIV", {"medical_dot_md": "Ana: HIV"}),
    ],
)  # fmt: skip
def test_a_remark_that_can_be_private_stays(
    remark: str, files: dict[str, str], home: Path
) -> None:
    assert private(home, **files).in_remark(remark) is not None


@pytest.mark.parametrize(
    "remark",
    ["Make it shorter", "It is too formal for our readers", "The tour costs 1,200 euros",
     "Name the year 2019", "At most 120 words", "Write it for our customers"],
)  # fmt: skip
def test_an_ordinary_remark_still_goes_to_a_free_model(remark: str, home: Path) -> None:
    kept = private(home, salaries_dot_md="Ana: 4,250 since 2019", app_dot_py="x = 1")
    assert kept.in_remark(remark) is None


LONG = "The formal parts of this agreement are shorter than usual. Both sides sign it. " * 20


@pytest.mark.parametrize(
    "remark", ["Make it shorter", "Much too formal", "At most 150 words", "Use a friendlier tone"]
)
def test_ordinary_projects_go_on_as_before(remark: str, home: Path) -> None:
    """A contract, a bill, a logo and a client folder kept every remark and most parts here."""
    kept = private(home, contract_dot_pdf="%PDF-1.7", invoice_dot_pdf="%PDF-1.7", notes_dot_md="x",
                   customer_logo_dot_png="\0", client__index_dot_html="<p>Hi</p>",
                   client__package_dot_json="{}", client__favicon_dot_ico="\0")  # fmt: skip
    assert kept.in_remark(remark) is None
    assert private(home, contract_dot_md=LONG).in_remark(remark) is None
    job = "Write a blog post for client/index.html, at most 150 words. See client/package.json."
    assert kept.in_work(job) is None


def test_a_crash_that_quotes_a_row_stays(home: Path) -> None:
    kept = private(home, customers_dot_csv=PEOPLE)
    assert kept.in_work("ValueError: could not convert string to float: 'Jane Doe'")
    assert kept.in_output("KeyError: 'since' in line 12") is None
    crash = "could not convert string to float: 'Jane Doe, 14 Elm St'"
    for name, text in {
        "clients.json": '[{"name": "Jane Doe", "home": "14 Elm St"}]',
        "clients.yaml": "- name: Jane Doe\n  home: 14 Elm St\n",
        "clients.md": "We wrote to Jane Doe, 14 Elm St, on Monday about the new prices.",
        "clients.csv": "Jane Doe,14 Elm St,2019\n",  # Without a line of names.
        "clients.xlsx": "\0",
    }.items():
        folder = home / name.partition(".")[2]
        folder.mkdir()
        git(folder, "init", "-q")
        (folder / name).write_text(text)
        assert PrivateFiles("Make a chart", folder).in_output(crash) == name
    assert kept.in_work("KeyError: 'since' in line 12") is None
    named = private(home, "Make a chart from customers.csv", customers_dot_csv=PEOPLE)
    assert named.in_work("could not convert string to float: 'Jane Doe'") is None


def test_what_nobody_can_read_counts_as_a_match(home: Path) -> None:
    kept = private(home, payroll_dot_pdf="%PDF-1.7 x")
    assert kept.in_work("Ana earns 4,250") == "payroll.pdf"
    assert kept.in_work("The tour costs 1,200 euros") is None, "that stands in brand.md"
    (home / "payroll.pdf").rename(home / "customer-logo.png")
    assert PrivateFiles("Write a page", home).in_work("Ana earns 4,250") is None, "a picture"
    (home / "customer-logo.png").rename(home / "payroll.pdf")
    many = {f"invoice{n}_dot_md": "x" for n in range(MAX_READ + 3)}
    (home / "payroll.pdf").unlink()
    assert private(home, **many).in_work("Ana earns 4,250") is not None


def test_a_database_beside_the_texts_blocks_nothing(home: Path) -> None:
    """Each project of a web page has one. Then every number would have stayed here."""
    kept = private(home, app_dot_db="\0binary", server_dot_pem="\0binary")
    assert kept.kept and kept.in_work("Ana earns 4,250") is None
    assert kept.in_remark("Make it 4,250 letters long") is None


def test_an_old_table_of_excel_is_read(home: Path) -> None:
    table = "Name;Ort\nJ\u00fcrgen Wei\u00df;K\u00f6ln\n"
    (home / "kunden.csv").write_bytes(table.encode("cp1252"))
    assert PrivateFiles("Write a page", home).in_work("Ask J\u00fcrgen Wei\u00df") == "kunden.csv"


def test_a_link_and_a_pipe_are_not_followed(home: Path) -> None:
    import os

    (home / "salaries.md").symlink_to("/dev/zero")
    os.mkfifo(home / "payroll.csv")
    kept = PrivateFiles("Write a page", home)
    assert all(item.unread for item in kept.kept)


def test_the_last_look_finds_a_line_anywhere_in_a_packet(home: Path) -> None:
    kept = private(home, salaries_dot_md="- Ana Lee gets a raise in spring\n")
    packet = {"a": [{"b": "He wrote: Ana  Lee gets a raise\nin spring."}], "n": 3}
    assert kept.in_packet(packet) == "salaries.md"
    assert kept.in_packet({"a": "Ana gets a new desk"}) is None
    told = private(home, "Write: Ana Lee gets a raise in spring", salaries_dot_md="x")
    assert told.in_packet(packet) is None, "the person has said it"
    (home / "salaries.md").unlink()
    short = private(home, salaries_dot_csv="Ana,3500\nBob,2900\n")
    assert short.in_packet({"a": "Ana works here.", "b": "She gets 3,500 euros"}) == "salaries.csv"
    assert short.in_packet({"a": "Ana works here.", "b": "Room 2900"}) is None


def test_what_a_file_took_over_from_a_remark() -> None:
    assert carries("Ana is pregnant", "Ana works here.", "Ana is pregnant and works here.")
    assert not carries("Ana is pregnant", "Ana works here.", "Ana works in our shop.")


# -- the doors -------------------------------------------------------------------------------------


def test_a_link_leads_no_worker_to_a_private_file(home: Path) -> None:
    kept = private(home, salaries_dot_md="Ana gets 4,250 MARKER")
    (home / "harmless.md").symlink_to("salaries.md")
    git(home, "add", "-A")
    with pytest.raises((PermissionError, FileNotFoundError)):
        SharedDevToolService(home, stays=kept.stays).read_file("harmless.md")


def test_without_git_the_files_are_known_too(tmp_path: Path) -> None:
    (tmp_path / "salaries.md").write_text("Ana: 4,250")
    assert PrivateFiles("Write a page", tmp_path).in_work("Ana earns 4,250") == "salaries.md"


def test_a_free_worker_cannot_look_it_up(home: Path) -> None:
    kept = private(home, salaries_dot_md="Ana gets 4,250 MARKER", notes_dot_md="MARKER here")
    git(home, "add", "-A")
    tools = SharedDevToolService(home, stays=kept.stays)
    with pytest.raises(PermissionError):
        tools.read_file("salaries.md")
    with pytest.raises(PermissionError):
        tools.read_file("./salaries.md")
    assert {hit["path"] for hit in tools.search_code("MARKER")["hits"]} == {"notes.md"}
    assert "salaries.md" not in tools.list_directory(".")["entries"]


def _salaries(texts: Path) -> None:
    (texts / "salaries.md").write_text("Ana Lee: 4,250 MARKER\n")
    git(texts, "add", "-A")
    git(texts, "commit", "-qm", "salaries")


def _sent_back(term: Terminal, db: Session, reason: str) -> Task:
    change = db.query(IntegrationProposal).order_by(IntegrationProposal.created_at.desc()).first()
    assert change is not None
    term.type(f"/deny {change.id[:8]} {reason}")
    task = db.get(Task, change.task_id)
    assert task is not None
    return task


def test_no_worker_hears_of_a_private_issue(texts: Path, production_db: Session) -> None:
    """The reason of a rejection is an open issue, and each worker for that file gets those."""
    _salaries(texts)
    project = ensure_project(production_db, texts)
    task = Task(project_id=project.id, name="s", description="d\nObjective: Write a page",
                role_required="maker", status="READY")  # fmt: skip
    production_db.add(task)
    production_db.commit()
    for key, title in (("a", "Her salary is too low for that"), ("b", "Much too formal")):
        report_issue(production_db, project_id=project.id, key=key, source="person", title=title,
                     severity="high", task_id=task.id, files=["a.md"])  # fmt: skip
    production_db.commit()

    def told(worker: str) -> str:
        built = PacketBuilder(production_db, project).build(
            task, worker=worker, relevant_files=["a.md"]
        )
        return built.text

    assert "Her salary" in told("codex") and "Much too formal" in told("codex")
    assert "Her salary" not in told("inference") and "Much too formal" in told("inference")


def test_a_plan_that_tells_of_it_goes_to_a_senior(
    texts: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step went on without the plan, and nobody said so."""
    from app.services.delegated_step_service import DelegatedStepService

    _salaries(texts)
    project = ensure_project(production_db, texts)
    task = Task(project_id=project.id, name="[small_task:make] Make It", role_required="maker",
                description="d\nObjective: Write a page", status="READY")  # fmt: skip
    production_db.add(task)
    production_db.commit()
    service = DelegatedStepService(production_db, None)  # type: ignore[arg-type]
    monkeypatch.setattr(service, "_input_budget", lambda _tokens: 4000)
    monkeypatch.setattr(service, "_earlier_results", lambda _task: "Say that Ana Lee: 4,250 MARKER")
    monkeypatch.setattr(service, "_parts_of", lambda _task: [])
    result = asyncio.run(service._work(project, task, True))
    assert result.status == "escalated" and "salaries.md, which stays here" in str(result.reason)


@pytest.mark.parametrize(
    "remark",
    ["It has to fit salaries.md: Ana earns 4,999",
     "Her salary of 4,999 is too low"],  # Only the word says that it is private.
)  # fmt: skip
def test_a_remark_goes_out_through_no_door(
    remark: str, texts: Path, agents: Path, writers: Writers, production_db: Session,
    keychain: dict,
) -> None:  # fmt: skip
    """Neither with the correction, nor as an open issue of the next task about that file."""
    _salaries(texts)
    writers.texts = {"posts/new.md": ["It is free.", "Hey, it is free!"]}
    log = install_fake_agent(agents, "copilot", [{"say": "Right."}] * 6)
    term = Terminal(production_db, texts)
    work(term, "Write a post for the launch")
    task = _sent_back(term, production_db, remark)
    assert production_db.query(ProjectIssue).filter(ProjectIssue.title.contains("4,999")).count()
    term.type(f"/resume {task.id[:8]}")
    term.type(f"/run copilot {task.id[:8]}")
    work(term, "Change posts/new.md: Add a greeting")
    assert "4,999" in log.read_text(), "the senior hears it"
    assert len(writers.sent) > 2 and "4,999" not in str(writers.sent)
    project = ensure_project(production_db, texts)
    update_memory(production_db, project)
    status = ContextFiles(production_db, project).read("VERIFICATION_STATUS.md")
    assert status is not None and "Sent back for correction" in status[0]
    assert "4,999" not in status[0], "each free worker that writes a test gets this"


def test_no_text_of_a_plan_carries_it_to_another_worker(
    texts: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    from app.orchestration.outcome import Condition, Outcome, Program
    from app.services.delegated_step_service import DelegatedStepService

    _salaries(texts)
    project = ensure_project(production_db, texts)
    step = Task(project_id=project.id, name="s", description="d\nObjective: Write a page",
                role_required="maker", status="READY")  # fmt: skip
    production_db.add(step)
    production_db.commit()
    service = DelegatedStepService(production_db, None)  # type: ignore[arg-type]
    parts = [Part(title="A raise to 4,250", job="Write a part of it", files=["a.md"]),
             Part(title="The rest", job="Write all the rest", files=["b.md"])]  # fmt: skip
    request = service._part_request(step, parts[1], parts, {}, 4000, tree=Tree(parts=parts))
    assert "The rest" in request.description and "4,250" not in request.description
    outcome = Outcome(
        programs=[Program(argv=["python3", "make.py"], creates=["report.md"])],
        conditions=[Condition(file="report.md", rule="contains", value=["Ana Lee: 4,250"]),
                    Condition(file="report.md", rule="max_words", value=250)],
    )  # fmt: skip
    work = object.__new__(TreeWork)
    work.root, work.tree, work.made = texts, Tree(outcome=outcome), Made()
    work.private = PrivateFiles.of(production_db, step)
    assert work._stays(Part(title="t", job="Write make.py", files=["make.py"]))
    outcome.conditions = outcome.conditions[1:]
    assert not work._stays(Part(title="t", job="Write make.py", files=["make.py"]))


def test_an_ordinary_remark_is_an_issue_for_free_models_too(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    _salaries(texts)
    writers.texts = {"posts/new.md": ["It is free.", "Hey, it is free!"]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}] * 6)
    term = Terminal(production_db, texts)
    work(term, "Write a post for the launch")
    task = _sent_back(term, production_db, "Much too formal")
    term.type(f"/resume {task.id[:8]}")
    term.type(f"/run copilot {task.id[:8]}")
    assert "Much too formal" in str(writers.sent)


@pytest.mark.parametrize(
    ("job", "files", "goes"),
    [
        ("Say it nicely", ["salaries.md"], False),
        ("Write that Ana Lee: 4,250 MARKER is right", [], False),
        ("Say it nicely", ["brand.md"], True),
        ("Say it nicely", ["brand.md", "salaries.md"], True),  # Without the private one.
    ],
)
def test_the_last_door_of_every_delegation(
    job: str, files: list[str], goes: bool, texts: Path, writers: Writers, production_db: Session,
    keychain: dict,
) -> None:  # fmt: skip
    from app.inference import discovery
    from app.inference.worker_pool import InferenceWorkerPool

    _salaries(texts)
    project = ensure_project(production_db, texts)
    step = Task(project_id=project.id, name="s", description="d\nObjective: Write a page",
                role_required="maker", status="READY")  # fmt: skip
    production_db.add(step)
    production_db.commit()
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    service = DelegationService(production_db, worker_pool=pool)
    request = DelegationRequest(parent_task_id=step.id, title="t", description=job,
                                task_type="documentation", relevant_files=files)  # fmt: skip
    outcome = asyncio.run(service.delegate_and_execute(request))
    assert "MARKER" not in str(writers.sent) and "4,250" not in str(writers.sent)
    assert bool(writers.sent) is goes, outcome
    assert ("stays here" in str(outcome)) is not goes


@pytest.mark.parametrize(
    "text",
    ["PAY=[4250,3900]", "draw(4250,9,9)", "4250,9", "Ana,4250,12", "x=4250;", "4,250 euros"],
)
def test_a_number_between_commas_is_found(text: str, home: Path) -> None:
    """Without a space, "4250,3900" was read as one number, and no private file has that one."""
    (home / "salaries.csv").write_text("name,amount,days\nAna,4250,12\nBen,3900,30\n")
    assert PrivateFiles("Draw a chart", home).in_work(text) == "salaries.csv"
    assert PrivateFiles("Draw a chart", home).in_work("size=(800,600), 1,200 guests") is None


@pytest.mark.parametrize(
    "text",
    ["PAY=[850,920]", "[850,920,780]", "850.50,920.10", "[1,850,2]", "[1,850,920]",
     "[850.5,920.10]", "[7,850,920]"],
)  # fmt: skip
def test_two_numbers_with_three_digits_are_two(text: str, home: Path) -> None:
    (home / "salaries.csv").write_text("name,amount\nAna,850\nBen,920.10\n")
    assert PrivateFiles("Draw a chart", home).in_work(text) == "salaries.csv"
    assert PrivateFiles("Draw a chart", home).in_work("1,200 guests and 12,850 steps") is None

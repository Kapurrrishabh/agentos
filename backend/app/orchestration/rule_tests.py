"""One test for each rule that a person wrote down, so that none of them is forgotten.

Free models wrote eight tests for a program with twenty-six rules. All of them passed, a senior read
the code, and nobody noticed that a damaged file ended in a crash. Here the rules are numbered, each
test says which one it is about, and AgentOS counts. The tests are written side by side, by workers
that did not write the code, and they run before a senior reads anything.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import PurePosixPath

from app.orchestration.outcome import Condition
from app.orchestration.parts import Part
from app.orchestration.tree import Tree

FEWEST = 5  # With fewer rules, the tests of the plan are enough.
MOST = 48
EACH = 10  # Items for one worker: its answer has to fit into one request of a free plan.
MOST_FAILED = 6
LONGEST = 300  # Characters of a rule. An example below a point can be a whole file.
_BULLET = re.compile(r"^(\s*)(?:[-*\u2022]|\d+[.)])\s+(.*)$")
_ASKS = re.compile(
    r"\b(?:must|never|always|only|cannot|can(?:'|\u2019)t|at (?:most|least)|exactly|every|each|"
    r"returns?|exits?|prints?|rejects?|skips?|shows?|sorts?|accepts?|starts?|ends?|between|"
    r"without|unless|no more than|not|"
    r"(?:is|are) (?:kept|stored|saved|sent|read|written|made))\b",
    re.I,
)
_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z\u00c4\u00d6\u00dc])")
# "POST /rooms with a name. Returns 201." The second sentence is about the first.
_GOES_ON = re.compile(r"(?:returns?|prints?|shows?|sorts?|gives?|answers?|creates?)\b", re.I)
_HEADING = re.compile(r"(?=.*(?:/|\bat\b))(?:\S+ ){2,7}\S+:$")
_ENGLISH = re.compile(r"\b(?:the|and|with|must|is|are)\b", re.I)
_TEST = re.compile(r"(?:^|/)test_[^/]*\.py$")
# About how the work is done, and nothing that a program does.
_ABOUT_THE_WORK = re.compile(
    r"\b(?:the work is complete|finish with|summary|readme|do not add|dependenc|standard library|"
    r"put the (?:package|code)|include pyproject|tests? (?:pass|you ran)|python 3)\b",
    re.I,
)


def rules_of(request: str) -> list[str]:
    """What the request says that the program has to do, sentence by sentence.

    A sentence below a point of a list keeps the beginning of that point: "Import all rows or none"
    says nothing without the command that it belongs to.
    """
    points: list[tuple[str, list[str]]] = []
    inside = False
    for line in request.splitlines():
        if not line.strip():
            inside = False
        elif found := _BULLET.match(line):
            points.append((found[2].strip(), []))
            inside = True
        elif inside and line[:1].isspace():
            points[-1][1].append(line.strip())
        elif _HEADING.match(line.strip()):
            # "Web page at /:" asks for something. A server without that page passed all tests.
            inside = False
            points.append((line.strip().rstrip(":"), []))
        else:
            inside = False
            points.append(("", [line.strip()]))
    rules: list[str] = []
    for head, below in points:
        if not head:
            text = " ".join(below)
            rules += [said for said in _END.split(text) if _ASKS.search(said) and said[-1:] != ":"]
            continue
        if below:
            first = head.rstrip(".:")
            rules += [f"{first}: {said}" for said in _END.split(" ".join(below))]
        else:
            first, *more = _END.split(head)
            told = [f"{first.rstrip('.')}: {said}" if _GOES_ON.match(said) else said
                    for said in more]  # fmt: skip
            rules += told if told and told[0] != more[0] else [first, *told]
    kept = [rule.strip() for rule in rules if len(rule.split()) > 2]
    short = [rule if len(rule) <= LONGEST else f"{rule[:LONGEST]} ..." for rule in kept]
    return [rule for rule in dict.fromkeys(short) if not _ABOUT_THE_WORK.search(rule)][:MOST]


def _all_of_it(request: str, rules: list[str]) -> bool:
    """Whether the rules stand for the whole request. Prose in another language is not read."""
    if len(rules) < MOST and len(_ENGLISH.findall(request)) > 3:
        return True
    prose = [
        said
        for line in request.splitlines()
        if line.strip() and not _BULLET.match(line) and not line[:1].isspace()
        for said in _END.split(line.strip())
        if len(said.split()) > 3 and not _ABOUT_THE_WORK.search(said)
    ]
    return len(rules) < MOST and (len(prose) < 3 or any(_ASKS.search(said) for said in prose))


# "add --front TEXT", "list [--tag TAG]", "import FILE.csv": what a person types, and nothing else.
_COMMAND = re.compile(
    r"`?([a-z][a-z0-9-]*)((?:\s+(?:\[[^\]]*\]|<[^>]*>|--?\w[\w-]*|[A-Z][A-Z_]*(?:\.\w+)?|"
    r"\w[\w-]*(?:\|[\w-]+)+))*)`?:?"
)
_GUIDE = re.compile(r"(?:^|/)readme\.(?:md|rst|txt)$", re.I)


def commands_of(request: str) -> list[str]:
    """The commands of a list of commands, or nothing if the request has no such list."""
    points = [_BULLET.match(line) for line in request.splitlines()]
    found = [_COMMAND.fullmatch(point[2].strip()) for point in points if point is not None]
    names = list(dict.fromkeys(item[1] for item in found if item is not None and item[2]))
    # "print JSON" can be a wish. An option or a bracket is only written for a command.
    typed = any(re.search(r"[\[<|]|--", item[2]) for item in found if item is not None)
    return names if typed and len(names) > 1 else []


def the_rules_of(tree: Tree) -> dict[str, str]:
    """The words of the person by their number, as the jobs of the tests name them."""
    jobs = [part.job for part in tree.parts if is_rule_test(part.files[0])]
    lines = [line.partition(": ") for job in jobs for line in job.splitlines()]
    return {n: rule for n, _colon, rule in lines if re.fullmatch(r"R\d+[b-f]?", n)}


def numbers_of(text: str) -> list[tuple[str, str]]:
    """Each test with the number of its rule. Some models write the line into the test."""
    found: list[tuple[str, str]] = []
    above, number, depth = "", "", 0
    for line in text.splitlines():
        if mark := re.match(r"(\s*)#\s*(R\d+[b-f]?):", line):
            # Deeper than the last test, so inside of it. In a class, all of them are indented.
            if found and len(mark[1]) > depth and not above and found[-1][1] == number:
                found[-1] = found[-1][0], mark[2]
                number = mark[2]
            else:
                above = mark[2]
        elif test := re.match(r"(\s*)(?:async )?def (test_\w+)\(", line):
            # Several tests below one line belong to the same rule.
            number, depth = above or number, len(test[1])
            found.append((test[2], number))
            above = ""
    return found


def rules_that_failed(tree: Tree, said: str, read: Callable[[str], str | None]) -> str:
    """What the person asked for where a test failed, in their words.

    A free model wrote a wrong date into a test, right below the rule. A senior bent the program to
    fit the test, bent it back, and corrected the test in a third session.
    """
    rules, found = the_rules_of(tree), []
    for name in [part.files[0] for part in tree.parts if is_rule_test(part.files[0])]:
        if name not in said:
            continue
        for test, number in numbers_of(read(name) or ""):
            if re.search(rf"\b{test}\b", said) and (rule := rules.get(number)):
                found.append(f"{name}, {test}: {rule}")
    if not found:
        return ""
    return (
        "What the person asked for there. Work out by hand what has to come out, and then correct "
        "what differs from it, the test or the program:\n" + "\n".join(found[:MOST_FAILED])
    )


# What free and dear models alike get wrong about such a rule, so that its test looks there.
_TRAPS = (
    (re.compile(r"\b(?:web ?)?page at\b", re.I),
     "it is answered with 200 and is the page that stands in the files of the program, so compare "
     "a heading and a field with that file. Each script, style and picture that it names is "
     "answered with 200 as well, at the address that a browser asks for"),
    (re.compile(r"\bline numbers?\b", re.I),
     "count the lines of the file, also after a row whose value holds a line break"),
    (re.compile(r"^(?!.*\bprints?\b).*\b(?:whole number|integer)s?\b", re.I | re.S),
     "in JSON, true, 2.5 and \"3\" are none"),
    (re.compile(r"\bat (?:most|least) \d|\b\d+ to \d+\b|\bup to \d|\bno more than \d", re.I),
     "exactly at each limit it is accepted, and one step beyond it is refused"),
    # Not for "deleting a room that has bookings returns 409": there none of them succeeds.
    (re.compile(r"^(?!.*\b(?:delet|remov|cancel)\w*).*"
                r"(?=.*\b409\b).*\b(?:duplicate|already|exists|is there|taken|same|unique|"
                r"overlap\w*)\b",
                re.I | re.S),
     "ten of the same at the same moment, from threads: exactly one succeeds. The database has to "
     "refuse the others, since a look beforehand comes too early"),
    (re.compile(r"\boverlap\w*\b", re.I),
     "what ends exactly when the other begins does not overlap, and the same goes for the edges of "
     "a day, such as an end or a start at 00:00:00"),
    (re.compile(r"\b(?:invalid|wrong) (?:input|values?|arguments?|requests?)\b|\bdamaged\b", re.I),
     "one for each option, argument and field that can be wrong, among them a day that does not "
     "exist such as 2027-02-30, and for a file that is read: empty, and valid JSON of another "
     "form"),
    (re.compile(r"\bunknown\b", re.I),
     "one for each command or address that takes such an id or name, also where it only filters "
     "a list"),
    (re.compile(r"\bignor\w+ (?:upper |lower )?case\b", re.I), "also with \u00c4 and \u00e4"),
)  # fmt: skip


def _marked(number: str, rule: str) -> list[tuple[str, str]]:
    """A rule with its number, and an item more for each thing that is easily overlooked about it.

    As a hint beside the rule it was passed over in every second program. An item is counted.
    """
    more = [f"{rule} Test here: {hint}." for hint in _easily_overlooked(rule)]
    return [(number, rule), *zip([f"{number}{letter}" for letter in "bcdef"], more, strict=False)]


def _easily_overlooked(rule: str) -> list[str]:
    return [hint for sign, hint in _TRAPS if sign.search(rule)]


def _pages_of_others(part: Part, files: list[str]) -> str:
    """What the writer of the program hears about pages that somebody else writes.

    One worker wrote the page and another one a server with an empty page of its own. All tests
    passed. It is said and not measured: a server can deliver a folder without naming a file.
    """
    pages = [n for n in files if n.endswith(".html") and n not in part.files]
    if not pages or not any(name.startswith("src/") for name in pages):
        return ""
    return (
        f"\nSomebody else writes {', '.join(pages)} at the same time. If your program shows a "
        "page, it is that file, never one of your own."
    )


def is_rule_test(name: str) -> bool:
    return re.fullmatch(r"test_rules_\d+\.py", PurePosixPath(name).name) is not None


def add_rule_tests(tree: Tree, request: str) -> None:
    """Put the tests of the rules in the place of the tests that the plan names in general.

    Only for a program in Python with tests, and never for a test file that the person named.
    """
    files = [name for part in tree.parts for name in part.files]
    if commands := commands_of(request):
        # A README explained five of six commands, and nobody noticed.
        tree.outcome.conditions += [
            Condition(file=name, rule="contains", value=commands, because="it explains each one")
            for name in files
            if _GUIDE.search(name)
        ]
    planned = [name for name in files if _TEST.search(name)]
    code = [name for name in files if name.endswith(".py") and name not in planned]
    if not planned or not code or any(PurePosixPath(name).name in request for name in planned):
        return
    rules = rules_of(request)
    if len(rules) < FEWEST:
        return
    if not _all_of_it(request, rules):
        planned = []  # They stay, for what the rules do not cover.
    kept: list[Part] = []
    dropped: set[str] = set()
    for part in tree.parts:
        rest = [name for name in part.files if name not in planned]
        if rest:
            kept.append(part.model_copy(update={"files": rest}) if rest != part.files else part)
        else:
            dropped.add(part.title)
    # Only what they import. They need not wait for a page or a style sheet.
    makers = [part.title for part in kept if any(name.endswith(".py") for name in part.files)]
    folder = PurePosixPath(next(name for name in files if _TEST.search(name))).parent
    groups: list[list[tuple[str, str]]] = [[]]
    for number, rule in enumerate(rules, 1):
        items = _marked(f"R{number}", rule)
        if groups[-1] and len(groups[-1]) + len(items) > EACH:
            groups.append([])
        groups[-1] += items
    asked = []
    for count, marked in enumerate(groups, 1):
        name = (folder / f"test_rules_{count}.py").as_posix()
        listed = "\n".join(f"{mark}: {rule}" for mark, rule in marked)
        last = marked[-1][0].rstrip("bcdef")
        asked.append(Part(title=f"Tests of the rules {marked[0][0]} to {last}",
                          files=[name], job=f"{_JOB}\n{listed}", after=makers))  # fmt: skip
        tree.outcome.conditions.append(
            Condition(file=name, rule="contains", value=[f"# {mark}:" for mark, _rule in marked],
                      because="one test for each rule")  # fmt: skip
        )
        # A senior once wrote the lines and no test below them, and all of it was counted as there.
        tree.outcome.conditions.append(
            Condition(file=name, rule="min_tests", value=max(1, len(marked) * 2 // 3),
                      because="one test for each rule")  # fmt: skip
        )
    # Whoever writes the program hears it as well. That is cheaper than a repair.
    hints = [f"- {rule} {hint}." for rule in rules for hint in _easily_overlooked(rule)]
    told = "\nEasily overlooked, and tested afterwards:\n" + "\n".join(hints) if hints else ""
    still = [
        part.model_copy(
            update={
                "after": [title for title in part.after if title not in dropped],
                "job": part.job
                + (
                    told + _pages_of_others(part, files)
                    if any(name in code for name in part.files)
                    else ""
                ),
            }
        )
        for part in kept
    ]
    tree.parts = [*still, *asked]
    gone = set(planned)
    tree.outcome.conditions = [c for c in tree.outcome.conditions if c.file not in gone]
    tree.questions = [q for q in tree.questions if q.file not in gone]


_JOB = (
    "Write pytest tests for the rules of the person that stand below, one short test for each, "
    "and one for each case if a rule names several, such as three kinds of invalid input. In "
    "the line above each test stands its rule, such as `# R4: rejects an empty title`. An item "
    "such as R4b is a case of its own that is easily overlooked: it gets its own line and its own "
    "test. The name of each test begins with test_, such as `def test_r4_empty_title(tmp_path):`, "
    "or it never runs. Use the "
    "program from outside, as a person would, with the names, messages and exit codes that the "
    "rule gives, and test the limits on both sides. Work out each value that you expect from the "
    "words of the rule, not from what a program would do. Where a number is asked for, also try "
    "a text, a fraction and true. For a rule about a file that is read, also try a value with the "
    "separator, with quotes, and with a line break in it, and if the rule names a line or a place, "
    "test that this is still right after such a value. Demand nothing that no rule says, such as "
    "the wording of a message or the form of a list. Where the exact output is not given, test it "
    "through the form whose fields are given, such as JSON, or only whether it succeeds. Each "
    "test makes its own files in tmp_path and needs no other test. If a program is started, use "
    "sys.executable, and set PYTHONPATH to the absolute path of the folder src beside the folder "
    "of the tests. What cannot be tested without a browser gets only the line, such as "
    "`# R4: not tested, needs a browser`.\nThe rules:"
)

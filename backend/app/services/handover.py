"""What a senior gets to read of a draft, and of the repairs after its notes.

Program code is shown from the first to the last line. Of tests that passed on exactly this version
it gets the lines with which they check something, word for word, and not how each one builds its
files. Nothing here says whether a test is good. An attempt to find weak ones by their form grew to
1,700 lines, was still wrong in many cases, and would have hidden what a senior sees at a glance.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import NamedTuple

from app.delegation.patch import as_diff
from app.orchestration.rule_tests import is_rule_test, numbers_of
from app.services.outcomes import Tried
from app.services.surroundings import text_of

LONGEST = 200  # Characters of one check. A whole file can stand in an assert.
WORTH_IT = 3000  # Characters. Below that, the file itself is short enough.


class Handover(NamedTuple):
    text: str  # What the tests check, or nothing.
    whole: list[str]  # Files that are shown as they are, the code first.
    in_short: list[str]


def hand_over(root: Path, names: list[str], *, tried: Tried | None) -> Handover:
    """``tried`` is what the tests did with exactly these files, or ``None``."""
    passed = tried is not None and tried.checks and tried.passed and not tried.problems
    told: dict[str, str] = {}
    for name in names if passed else []:
        text = text_of(root, name) if is_rule_test(name) else None
        if text is not None and len(text) >= WORTH_IT and (checks := what_is_checked(text)):
            told[name] = checks
    whole = sorted((n for n in names if n not in told), key=lambda n: not n.endswith(".py"))
    return Handover("\n\n".join(f"--- {n} ---\n{t}" for n, t in told.items()), whole, [*told])


def what_is_checked(text: str) -> str:
    """Each test with the number of its rule and its own checks. Empty if it cannot be told."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return ""
    numbers, lines = dict(numbers_of(text)), []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        # A helper can hold the checks of all tests, so it is shown as well.
        checks = [_in_one_line(text, part) for part in ast.walk(node) if _checks(part)]
        marks = [_in_one_line(text, mark) for mark in node.decorator_list]
        if node.name.startswith("test_") or checks:
            head = f"{numbers.get(node.name, '')} {node.name}".strip()
            head += f" [{', '.join(marks)}]" if marks else ""
            lines.append(f"{head}: {'; '.join(checks) or 'checks nothing itself'}")
    return "\n".join(lines)


def _checks(part: ast.AST) -> bool:
    if isinstance(part, ast.Assert):
        return True
    return isinstance(part, ast.With) and any("raises" in ast.dump(i) for i in part.items)


def _in_one_line(text: str, part: ast.AST) -> str:
    said = ast.get_source_segment(text, part) or ""
    if isinstance(part, ast.With):
        said = said.partition("\n")[0]
    said = re.sub(r"^assert ", "", " ".join(said.split()))
    return said if len(said) <= LONGEST else f"{said[:LONGEST]} ..."


def repairs(before: dict[str, str | None], after: dict[str, str]) -> str:
    """What changed since the senior looked. A file that is nearly new is shown as it is."""
    parts = []
    for name, text in after.items():
        diff = as_diff({name: (before.get(name), text)})
        if before.get(name) is None or len(diff) >= len(text):
            parts.append(f"--- {name}, the whole file, since most of it changed ---\n{text}")
        else:
            parts.append(diff)
    return "\n".join(parts)

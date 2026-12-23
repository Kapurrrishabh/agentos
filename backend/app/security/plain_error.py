"""Turn the error of a program or service into the sentence a person can read."""

from __future__ import annotations

import re
from datetime import datetime

_MESSAGE = re.compile(
    r"""['"]message['"]\s*:\s*(?:'((?:[^'\\]|\\.)+)'|"((?:[^"\\]|\\.)+)")""",
)


# OpenRouter passes on what the company behind a model said, next to a sentence that says nothing.
_PASSED_ON = re.compile(r'''"raw"\s*:\s*"((?:[^"\\]|\\.)+)''')

# What the router writes down about models it left out, in words for a person.
_NOBODY = "no eligible inference model"
_WHY = (
    ("measured_quality_too_low", "their recent results for this kind of work were too weak"),
    ("strict_free_only_blocks", "some cost money or were not allowed by you"),
    ("CONTEXT", "the text is too long for some, or their limit is unknown"),
    ("privacy_local_only", "some do not run on this Mac"),
    ("already_tried", "some were already asked"),
)


def nobody_can(reason: str) -> str:
    """Say why no free model was chosen, or return ``reason`` if it is about something else."""
    if _NOBODY not in reason:
        return reason
    parts = [words for mark, words in _WHY if mark in reason]
    times = re.findall(r"cooldown_until:([\dT:.+-]+)", reason)
    if times:
        until = max(datetime.fromisoformat(item) for item in times).astimezone()
        parts.insert(0, f"busy until {until:%H:%M}")
    detail = f" ({'; '.join(parts)})" if parts else ""
    return f"none is available now{detail}. Details: agentos routing explain <task>."


def plain_error(text: str) -> str:
    """Return the innermost ``message`` of a JSON or Python error object, else ``text``."""
    if "Provider returned error" in text and (passed_on := _PASSED_ON.search(text)):
        return passed_on[1].replace('\\"', '"').replace("\\n", " ").split(", or add your own")[0]
    found = [single or double for single, double in _MESSAGE.findall(text)]
    if not found:
        return text
    said = re.sub(r"\\(['\"])", r"\1", found[-1]).replace("\\n", " ").strip()
    return said or text

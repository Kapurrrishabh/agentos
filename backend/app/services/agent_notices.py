"""Recognise when an agent sent a notice about its account instead of doing the work.

Agents send these as an ordinary, successful answer. Taken as one, a step would count as done
although nothing happened. Words alone cannot tell: "people who are not logged in can read every
note" is a finding. So it also counts whether the agent did anything at all.
"""

from __future__ import annotations

import re

from app.services.security_flag import answered

MAX_NOTICE_CHARS = 700
# Speaks to the person about their own account.
_TO_THE_PERSON = re.compile(
    r"\b(?:upgrade your (?:plan|subscription|account)|"
    r"(?:individual|your)(?: \w+){0,2} (?:quota|allowance|credits?|limit)s?\b.{0,20}"
    r"\b(?:reached|exceeded|exhausted|used up|is empty|ran out)|"
    r"(?<!if )(?<!when )(?<!once )(?<!until )you(?: have|'ve|\u2019ve)? "
    r"(?:reached|hit|exceeded|used up|used all of|exhausted|run out of|ran out of)"
    r"\b.{0,40}\b(?:limit|quota|allowance|credits?|requests)|"
    r"(?<!if )(?<!when )(?<!once )(?<!until )you(?: have|'ve|\u2019ve)? (?:have )?"
    r"no (?:more |remaining )?(?:(?:\w+ ){0,2}(?:quota|credits?)|"
    r"(?:(?:premium|ai|free|chat|model) )*requests)\b|"
    r"(?<!if )(?<!when )(?<!once )(?<!until )you(?: are|'re|\u2019re) out of (?:\w+ ){0,3}"
    r"(?:quota|credits?|requests|allowance)|"
    r"please (?:log|sign) in|please re-?authenticate|you (?:are|need|must)(?: to| not)? "
    r"(?:be )?(?:log|sign|logged|signed) ?in|"
    r"your (?:\w+ )?(?:trial|plan|subscription|license) (?:has |have |is )?(?:ended|expired|over)|"
    r"your (?:organi[sz]ation|admin\w*|company) (?:has )?(?:disabled|blocked|not enabled)|"
    r"^\W*(?:error:? ?)?(?:\d+-hour limit reached|429 too many requests)|"
    r"^\W*(?:something went wrong|an error occurred)\W.{0,40}\btry again|"
    r"run:? .{0,40}\blogin\b.{0,3} to (?:log|sign|authenticate))",
    re.I | re.S,
)
# Could be about an account. Only believed when the agent did no work.
_ABOUT_AN_ACCOUNT = re.compile(
    r"\b(?:quota|(?:rate|usage|message|request|hour|weekly|daily|monthly|session) limit|"
    r"too many requests|429|401|403|unauthori[sz]ed|forbidden|not (?:logged|signed) in|"
    r"not authenticated|authentication|(?:log|sign) in|login|resets?|credits?|subscription|"
    r"billing|payment|overloaded|capacity|expired|temporarily unavailable|"
    r"service unavailable|network error|(?:could not|cannot|can't|unable to|failed to) "
    r"(?:reach|connect)|connection (?:error|refused|reset|failed|timed out)|offline|"
    r"no internet|timed out|50[0234])\b",
    re.I,
)


# An agent that worked for a while and then ran into its limit ends with one of these.
_LIMIT_REACHED = re.compile(
    r"^\W*(?:error:? ?)?(?:you(?: have|'ve|\u2019ve) (?:reached|hit|exceeded|used up|run out of)\b"
    r".{0,40}\b(?:limit|quota|allowance|credits?|requests)|"
    r"(?:individual|your)(?: \w+){0,2} (?:quota|limit|allowance) (?:is |was |has been )?"
    r"(?:reached|exceeded|exhausted|used up)|"
    r"\d+-hour limit reached|(?:usage|weekly|daily|monthly|session) limit reached)"
    r"(?=\s*(?:$|[.!,;:(\u00b7\u2022-]))",
    re.I,
)
# An answer that only quotes such a text, like "It shows 'Please sign in'", is not one.
_QUOTED = re.compile(
    r"(?<!\w)'[^'\n]{1,200}'(?!\w)|\"[^\"\n]{1,200}\"|`[^`\n]{1,200}`|\u201c[^\u201d\n]{1,200}\u201d"
)
# How a notice begins. Used when the agent reported tokens, so that it may have worked.
_BEGINS_AS_NOTICE = re.compile(
    r"^\W*(?:error:? ?)?(?:(?:quota|(?:rate|usage|message|request|hourly|weekly|daily|monthly|"
    r"session) limit) (?:exceeded|reached|exhausted)|too many requests|429\b|401\b|403\b|"
    r"(?:authentication|login|sign-?in) (?:is )?(?:required|failed)|not (?:logged|signed) in|"
    r"unauthori[sz]ed|out of (?:credits?|quota)|no (?:active )?subscription)",
    re.I,
)


_SIGN_IN = re.compile(
    r"\b(?:please (?:log|sign) ?in|re-?authenticate|not (?:logged|signed) in|not authenticated|"
    r"(?:authentication|login|sign-?in|token|session|credentials?) (?:is |has |have )?"
    r"(?:required|failed|expired|invalid)|(?:log|sign) in (?:again|to continue|first)|"
    r"must be (?:logged|signed) in|401|unauthori[sz]ed)\b",
    re.I,
)
_LIMIT = re.compile(
    r"\b(?:quota|limits?|allowance|credits?)\b.{0,40}\b(?:reached|exceeded|exhausted|used up|"
    r"ran out|is empty|hit)\b|"
    r"\b(?:reached|hit)\b.{0,40}\b(?:quota|limits?|allowance)\b|"
    r"\b(?:exceeded|used up|used all|exhausted)\b.{0,40}"
    r"\b(?:quota|limits?|allowance|credits?|requests)\b|"
    # "Logged out ... premium requests" and "no limit" are about something else.
    r"\bout of (?:\w+ ){0,3}(?:quota|allowance|credits?|requests)\b|"
    r"\bno (?:more |remaining )?(?:(?:\w+ ){0,2}(?:quota|allowance|credits?)|"
    r"(?:(?:premium|ai|free|chat|model) )*requests)\b"
    r"(?! (?:information|data|found|set|failed))|"
    r"\bhas used the [\d,.]+ tokens\b|"  # What AgentOS allows an API model in 24 hours.
    r"\b429\b|\btoo many requests\b",
    re.I | re.S,
)


# "The maximum input limit of 200000 tokens for one request" says nothing about the quota.
_OF_ONE_THING = re.compile(
    r"\b(?:input|context|file size|size|upload|attachments?|devices?|sessions? at once|"
    r"(?:per|for one|single|this|each) (?:request|message|file)|tokens? per (?:request|message)|"
    r"\d+ ?[kmg]b)\b",
    re.I,
)


_OF_A_TIME = re.compile(
    r"\b(?:quota|allowance|usage|hourly|daily|weekly|monthly|resets?|renew\w*|again (?:at|in|on)|"
    r"until|per (?:hour|day|week|month))\b",
    re.I,
)


def about_limit(notice: str) -> bool:
    """Whether the agent clearly says that a quota is used up. "Overloaded" says nothing of it."""
    return _LIMIT.search(notice) is not None and not about_one_request(notice)


def about_one_request(notice: str) -> bool:
    """Whether only this one request was too much. The next one can be fine.

    Not if a time is named, or the quota: "Quota exceeded. This request was not processed."
    """
    return (
        _LIMIT.search(notice) is not None
        and _OF_ONE_THING.search(notice) is not None
        and _OF_A_TIME.search(notice) is None
    )


def about_sign_in(notice: str) -> bool:
    """Whether the agent waits for the person to sign in, and not for its quota."""
    return _SIGN_IN.search(notice) is not None and not about_limit(notice)


def stopped_by_limit(output: str) -> str | None:
    """Return the notice if the agent's last words say that its quota ran out during the work."""
    if answered(output):
        return None
    last = output.strip().rsplit("\n\n", 1)[-1].strip()
    return " ".join(last.split()) if len(last) <= 300 and _LIMIT_REACHED.search(last) else None


def account_notice(output: str, *, used_tools: bool, used_tokens: bool) -> str | None:
    """Return the notice if ``output`` is nothing but one, else ``None``.

    An agent that used a tool has worked, whatever its answer says. Every agent is also asked to
    end with a line about security; one that did so has read its task and answered it.
    """
    text = " ".join(output.split())
    if used_tools or not text or len(text) > MAX_NOTICE_CHARS or answered(output):
        return None
    plain = _QUOTED.sub("", text)
    if _TO_THE_PERSON.search(plain) or _BEGINS_AS_NOTICE.search(plain):
        return text
    return text if not used_tokens and _ABOUT_AN_ACCOUNT.search(plain) else None

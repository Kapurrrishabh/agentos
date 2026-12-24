"""Deterministic objective classification using whole words and combined signals.

Security is decided first: a request that touches security must never be downgraded because
it also says "fix" or "add". Matching uses whole words, so ``prefix``, ``author`` and
``dockerize`` do not read as ``fix``, ``auth`` and ``doc``.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class ObjectiveKind(StrEnum):
    SECURITY = "security"
    BUG = "bug"
    REFACTOR = "refactor"
    TESTS = "tests"
    DOCS = "docs"
    RELEASE = "release"
    QUESTION = "question"
    REVIEW = "review"
    RESEARCH = "research"
    FEATURE = "feature"


class ObjectiveIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ObjectiveKind
    # The request asks for changes, not only for an explanation or a review.
    changes_code: bool
    signals: tuple[str, ...] = ()


# One of these is enough on its own.
_SECURITY_STRONG = re.compile(
    r"\b(security|insecure|vulnerabilit(?:y|ies)|vulnerable|vulns?|cve(?:-\d+)*|ssrf|xss|csrf|sqli|"
    r"rce|exploit(?:s|able|ation)?|pentest|penetration test(?:ing)?|"
    r"(?:sql|command|code|shell|prompt|template|header) injections?|(?:path|directory) traversal|"
    r"privilege escalation|auth|authn|authz|oauth2?|oidc|saml|authenticat(?:e|es|ed|ion|or)|"
    r"unauthenticated|authoriz(?:e|es|ed|ation)|unauthorized|authoris(?:e|es|ed|ation)|jwts?|"
    r"log(?:ged|ging)?[ -]?in|sign(?:ed|ing)?[ -]?in|saniti[sz]\w+|"
    r"escap\w+ (?:user|html|input|output)|other (?:users?|customers?|people|accounts?)['\u2019]?s?|"
    r"restrict\w*(?:\W+\w+){1,6}\W+to|only (?:admins?|staff|owners?|members?)|"
    r"(?:any(?:one|body)|every(?:one|body)|guests?|strangers|(?:normal|regular|ordinary) users?)"
    r"\W+(?:can|could|cannot|can['\u2019]?t|may|is able|are able|should not|shouldn['\u2019]?t)|"
    r"hid(?:e|ing)(?:\W+\w+){1,6}\W+from|mask(?:ing)?(?:\W+\w+){1,3}\W+(?:in|from)|"
    r"leak\w*(?:\W+\w+){0,4}\W+to|debug mode|personal data|pii|"
    r"passwords?|passphrases?|credentials?|secrets?(?!\W+santa)|private keys?|api[ -]?keys?|"
    r"(?:access|auth|bearer|refresh|session|api|capability|security) tokens?|"
    r"encrypt(?:s|ed|ion)?|decrypt(?:s|ed|ion)?|cryptograph(?:y|ic)|"
    r"access control|permission checks?|someone else['\u2019]?s|shell commands?|"
    r"(?:keeps?|kept|still ha(?:ve|s)|retains?) access|still (?:see|open|access|read)|"
    r"(?:sql|quer(?:y|ies)|commands?)\W+(?:\w+\W+){0,3}(?:string (?:formatting|concatenation)|"
    r"f-strings?)|card numbers?|credit cards?|"
    r"(?:wrong|incorrect|failed|invalid) (?:pins?|passwords?|logins?)|"
    r"pin (?:codes?|attempts?|entry)|brute[ -]?forc\w+|"
    r"guess\w*(?:\W+\w+){0,3}\W+(?:link|code|id|url)s?|"
    r"(?:never|not|n['\u2019]t) expires?|without (?:signing|logging|being (?:signed|logged)|"
    r"permission|asking|checking)|outside (?:of )?(?:the|its|their) (?:\w+ ){0,2}"
    r"(?:folder|directory|root|sandbox))\b",
    re.I,
)
# "People can ..." in a report says that something is possible which should not be.
_UNWANTED_ABILITY = re.compile(
    r"\b(?:any(?:one|body)|some(?:one|body)|every(?:one|body)|people|users?|customers?|visitors?|"
    r"guests?|strangers?|attackers?|hackers?|others|outsiders?|members?|staff)\b[^.!?]{0,40}?"
    r"\b(?:can|could|may|is able to|are able to)\b(?! ?not\b|['\u2019]t)|"
    r"\bcan be (?:accessed|bypassed|changed|deleted|downloaded|edited|forged|guessed|opened|read|"
    r"reused|seen|viewed)\b",
    re.I,
)
# Everyday words that suggest security only in combination.
_SECURITY_WEAK = re.compile(
    r"\b((?<!count )(?<!counting )tokens?|logout|sessions?|permissions?|roles?|sandbox(?:ed|ing)?|"
    r"sanitiz(?:e|es|ed|ation|er)|escap(?:e|ing)|untrusted|certificates?|tls|hash(?:ed|ing)?|"
    r"admins?|expiry|expired|lockout|uploads?|uploaded|validat(?:e|es|ed|ion))\b",
    re.I,
)
# Said before the actual request.
_POLITE = re.compile(
    r"^\W*(?:(?:please|can you|could you|would you|can we|could we|let['\u2019]?s|let us|how about|"
    r"i want to|i want you to|i['\u2019]?d like (?:you )?to|we (?:need|want|have) to|you should|"
    r"if so|if not|then|also|now|just|and|do|quickly|kindly)\b\W*)+",
    re.I,
)
# How a sentence starts that describes something instead of asking for it.
_DESCRIBES = re.compile(
    r"^\W*(?:the|an?|our|my|your|their|its|this|that|these|those|it|there|he|she|they|we have|"
    r"we get|i get|i see|i have|some\w*|any\w*|every\w*|all|no|nobody|nothing|users?|people|"
    r"customers?|visitors?|guests?|members?|files?|after|before|when|whenever|if|while|on|in|"
    r"(?!adding|building|creating|using|making|moving|splitting|replacing)[a-z]+ing)\b",
    re.I,
)
_PLEASE_DO = re.compile(
    r"\bplease\b(?! (?:tell|explain|show|describe|review|look|check))", re.I
)
_WRITE_DOWN = re.compile(
    r"^\W*(?:please )?(?:explain|describe|list|summari[sz]e)\b.*\bin (?:the )?"
    r"(?:readme|docs|guide|manual|[\w./-]+\.(?:md|rst|txt))\b",
    re.I,
)
# "When a user signs up, send an email" asks for what comes after the comma.
_CONDITION = re.compile(r"^\W*(?:when(?:ever)?|if|after|before|while|where)\b[^,]*,\s*", re.I)
_ASKS = re.compile(
    r"\b(?:should|shall|must|needs? to|need|wants?|would like|['\u2019]d like|wish|please|"
    r"has to|have to|ought to)\b",
    re.I,
)
# A clause that starts with one of these asks for a change.
_CHANGE_VERB = re.compile(
    r"^\W*(?:add|adjust|allow|apply|block|break|build|bump|cache|change|clean|combine|convert|"
    r"correct|creat|cut|dedup|delet|deprecat|develop|disabl|dockeri|document|draft|drop|enabl|"
    r"encrypt|enforc|escap|expand|expos|extend|extract|fix|format|generat|get rid|handl|harden|"
    r"hid|implement|improv|increas|inlin|insert|integrat|introduc|let|limit|lint|log|lower|mak|"
    r"mask|merg|migrat|moderni|modulari|mov|optimi|port|prepar|prevent|protect|publish|pull|put|rais|"
    r"reduc|refactor|releas|remov|renam|reorgani|repair|replac|requir|resolv|restrict|restructur|"
    r"return|revert|rewrit|rotat|saniti|send|separat|set|ship|show|simplif|split|stop|stor|"
    r"support|switch|tidy|translat|turn|undo|unif|updat|upgrad|us(?:e|ing)\b|validat|wrap|writ)\w*",
    re.I,
)
_QUESTION = re.compile(
    r"^\W*(?:how|what|why|which|who|whose|explain|describe|summari[sz]e|outline|tell me|walk me|"
    r"show me (?:how|where|which|what)|talk me|give me (?:an? )?(?:overview|summary|idea|tour|"
    r"explanation)|help me (?:to )?understand|(?:i want to |i['\u2019]?d like to )?(?:understand|"
    r"know|learn))\b",
    re.I,
)
_REVIEW = re.compile(
    r"^\W*(?:(?:code[ -]?)?review|audit|assess|critique|inspect|check|examine|"
    r"(?:sanity|double)[ -]?check|(?:have|take) a (?:\w+ )?look|"
    r"look (?:at|over|through|into)|go over|go through|"
    r"give (?:me )?feedback)\b",
    re.I,
)
_AUDIT = re.compile(r"^\W*(?:please\s+)?audit\b", re.I)
_CHOICE = re.compile(
    r"\bwhich\b.*\bshould\b|\bshould (?:we|i)\b|\bpros and cons\b|\bversus\b|\bvs\b|"
    r"\bis it (?:better|worth)\b|"
    r"^\W*(?:please\s+)?(?:compare|research|evaluate|investigate options)\b",
    re.I,
)
_BUILD_FIRST = re.compile(
    r"^\W*(?:add|adding|allow|build|create|creating|develop|enable|handle|implement|integrate|"
    r"introduce|let|send|support|show)\w*\b",
    re.I,
)
# Someone who states a fact about the program is reporting a problem with it.
_STATEMENT = re.compile(
    r"^\W*(?!(?:get|be|keep|stop|show|give|return|take|go)\b).*"
    r"\b(is|are|was|were|has|have|does|gets?|shows?|gives?|returns?|takes?|stays?|goes|keeps?|"
    r"disappears?|appears?|becomes?|happens?|loses?|stops?|ends?)\b",
    re.I,
)
_FIX_TEXT = re.compile(
    r"\b(?:fix|correct)\w*\b.*"
    r"\b(?:typos?|spelling|wording|docs?|documentation|readme|comments?)\b",
    re.I,
)
# Things that are wrong now, said without the word "fix".
_SYMPTOM = re.compile(
    r"\b(wrong|does ?n['\u2019]?t|does not|ca ?n['\u2019]?t|cannot|is ?n['\u2019]?t|"
    r"not working|no longer|slow(?:er|ly)?|faster|performance|hangs?|freez\w+|stuck|"
    r"leak\w*|times? out|instead of)\b",
    re.I,
)
_RESHAPE = re.compile(
    r"^\W*(?:rename|split|move|simplify|extract|reorgani[sz]e|convert|deduplicate|inline|tidy|"
    r"separate|combine|unify|moderni[sz]e|modulari[sz]e|port|migrate|(?:the )?migration|"
    r"break\w* (?:up|down|apart)|break\w*(?:\W+[\w.]+){1,6}\W+(?:into|up|apart)|"
    r"replace(?:\W+[\w.]+){1,5}\W+(?:with|by)|"
    r"pull(?:\W+[\w.]+){1,6}\W+(?:out|into)|(?:turn|merge|join|fold)(?:\W+[\w.]+){1,5}\W+into|"
    r"get rid of|"
    r"clean|remove (?:dead|unused|duplicate)|add type (?:hints|annotations)|"
    r"make(?:\W+[\w.]+){1,6}\W+(?:testable|readable|reusable|maintainable|modular|simpler))\b",
    re.I,
)
_BUG = re.compile(
    r"\b(bugs?|fix(?:es|ed|ing)?|hotfix|errors?|broken|breaks|crash(?:es|ed|ing)?|defects?|"
    r"regressions?|tracebacks?|fail(?:s|ing|ure|ures)|incorrect(?:ly)?|repair)\b",
    re.I,
)
_REFACTOR = re.compile(
    r"\b(refactor(?:s|ed|ing)?|re-?architect(?:s|ed|ing)?|restructur(?:e|es|ed|ing)|"
    r"clean-?up|clean up|dead code)\b",
    re.I,
)
# The thing being written, reached without crossing "with", "and" or similar: "add unit
# tests for the parser" is about tests, "add a parser with tests" is a feature.
_GAP = r"(?:\W+(?!with\b|and\b|including\b|plus\b|for\b|to\b|that\b)[\w'-]+){0,3}\W+"
_WRITE = r"\b(?:add|create|draft|expand|extend|generate|improve|increase|update|write)"
_TESTS = re.compile(rf"{_WRITE}{_GAP}(?:tests?|coverage)\b|\btest coverage\b", re.I)
_DOCS = re.compile(
    rf"{_WRITE}{_GAP}(?:docs?|documentation|readme|docstrings?|guide|tutorial|changelog entry)\b"
    r"|^\W*(?:please\s+)?document\b",
    re.I,
)
_MISSING_TESTS = re.compile(
    r"\bno (?:\w+ )?tests?\b|\bcover\w*(?:\W+[\w.]+){1,5}\W+(?:with|by) (?:\w+ )?tests?\b", re.I
)
_WRITTEN_TEXT = re.compile(
    r"^\W*(?:add|write|update|improve|explain|describe|rewrite|expand|extend|put)\w*\b"
    r"(?:\W+[\w.]+){0,6}\W+(?:instructions?|comments?|readme|docs|documentation|manual|"
    r"docstrings?|guide)\b",
    re.I,
)
_TESTS_ANY = re.compile(r"\b(tests?|coverage)\b", re.I)
_DOCS_ANY = re.compile(r"\b(docs?|documentation|readme|guide)\b", re.I)
_RELEASE = re.compile(
    r"\b(release notes?|changelog|bump(?: the)? version|"
    r"(?:publish|release|tag|ship)\W+(?:the\W+)?(?:version\W+)?v?\d[\w.]*|"
    r"(?:prepare|cut|ship)\W+(?:[\w.]+\W+){0,3}release)\b",
    re.I,
)
_FEATURE = re.compile(r"\b(add|build|create|develop|implement|introduce|support)\b", re.I)


def names_security(text: str) -> bool:
    """Whether ``text`` names a matter of security itself, not only words that may hint at one."""
    return _SECURITY_STRONG.search(text) is not None


def security_signals(text: str) -> tuple[str, ...]:
    """Return the signals that make ``text`` security work, or an empty tuple."""
    strong = {m.group(0).lower() for m in _SECURITY_STRONG.finditer(text)}
    for clause in _clauses(text):
        match = _UNWANTED_ABILITY.search(clause)
        if match and (_is_statement(clause) or _describes_ability(clause, match)):
            strong.add(match.group(0).lower())
    if strong:
        return tuple(sorted(strong))
    weak = {m.group(0).lower() for m in _SECURITY_WEAK.finditer(text)}
    enough = 1 if _AUDIT.search(text) else 2
    # "validate" and "validation" are one hint, not two.
    different = {word[:5] for word in weak}
    return tuple(sorted(weak)) if len(different) >= enough else ()


def _clauses(text: str) -> list[str]:
    """Split a request into parts that each could ask for something, without polite openings."""
    parts = re.split(r"(?<=[.?!;])\s+|\n+", text.strip())
    if not text.rstrip().endswith("?"):
        parts = [piece for part in parts for piece in re.split(r",?\s+and\s+(?:then\s+)?", part)]
    asked = []
    for part in parts:
        rest = _CONDITION.sub("", part)
        asked.append(_POLITE.sub("", rest if _CHANGE_VERB.search(rest) else part))
    return [part for part in asked if part.strip()]


def _is_statement(clause: str) -> re.Match[str] | None:
    if _ASKS.search(clause) or _CHANGE_VERB.search(clause) or clause.rstrip().endswith("?"):
        return None
    return _DESCRIBES.search(clause)


def _describes_ability(clause: str, match: re.Match[str]) -> bool:
    """ "Backups can be read by everyone" describes something, whatever word it starts with."""
    return "can be" in match.group(0).lower() and not (
        _ASKS.search(clause) or _CHANGE_VERB.search(clause) or clause.rstrip().endswith("?")
    )


def requests_code_change(text: str) -> bool:
    """A request changes something unless it is clearly only a question, a choice or a review.

    There is no complete list of change verbs, and a missed one would send "Encrypt backups" to
    a workflow that only writes a report.
    """
    clauses = _clauses(text)
    if any(_CHANGE_VERB.search(clause) for clause in clauses):
        return True
    if len(clauses) > 1 and _PLEASE_DO.search(text):
        return True  # "Why is it red? Please get it green again."
    if _WRITE_DOWN.search(text):
        return True  # The explanation is to be written down.
    first = clauses[0] if clauses else ""
    only_asks = (
        _QUESTION.search(first)
        or _REVIEW.search(first)
        or _CHOICE.search(text)
        or text.rstrip().endswith("?")
    )
    return not (only_asks or _only_questions(text))


_WORDS_ONLY = re.compile(
    r"^\W*(?:please\s+)?(?:explain|tell me|(?:say|describe) (?:why|when|how|what|which|where))\b",
    re.I,
)


def _only_questions(text: str) -> bool:
    """ "Can two notes get the same number? Explain when." asks for words and nothing else."""
    parts = [part for part in re.split(r"(?<=[.?!])\s+|\n+", text.strip()) if part.strip()]
    return any(part.endswith("?") for part in parts) and all(
        part.endswith("?") or _WORDS_ONLY.search(part) for part in parts
    )


def _intent(kind: ObjectiveKind, changes: bool, match: re.Match[str]) -> ObjectiveIntent:
    return ObjectiveIntent(kind=kind, changes_code=changes, signals=(match.group(0).lower(),))


_SMALL_TALK = re.compile(
    r"(?:hi|hiya|hello|hey|yo|namaste|good (?:morning|afternoon|evening|night)|there|agentos|"
    r"how(?: is|['\u2019]?s| are|['\u2019]?re)? (?:it going|you doing|you|the day|your day|things|"
    r"everything|life)|what['\u2019]?s up|today|thanks?(?: you| a lot| so much)?|thx|cool|nice|"
    r"great|awesome|well done|good job|bye|goodbye|see you|who are you|what can you do)\b[\s,.!?]*",
    re.I,
)


def is_small_talk(text: str) -> bool:
    """Whether there is nothing in ``text`` but a greeting or thanks. No agent is needed then."""
    rest = text.strip()
    if not rest or len(rest) > 60:
        return False
    while found := _SMALL_TALK.match(rest):
        rest = rest[found.end() :]
    return not rest


def classify_objective(text: str) -> ObjectiveIntent:
    changes = requests_code_change(text)
    clauses = _clauses(text)
    first = clauses[0] if clauses else ""
    signals = security_signals(text)
    review = _REVIEW.search(first)
    if signals and (changes or review):
        return ObjectiveIntent(
            kind=ObjectiveKind.SECURITY, changes_code=changes, signals=signals
        )
    if not changes:
        # These need one cheap step, not a whole workflow.
        if match := _CHOICE.search(text):
            return _intent(ObjectiveKind.RESEARCH, False, match)
        if review:
            return _intent(ObjectiveKind.REVIEW, False, review)
        return ObjectiveIntent(kind=ObjectiveKind.QUESTION, changes_code=False)
    if match := _FIX_TEXT.search(text):
        return _intent(ObjectiveKind.DOCS, True, match)
    asks = [clause for clause in clauses if _CHANGE_VERB.search(clause)] or clauses
    request = asks[0]
    if match := _MISSING_TESTS.search(text):
        return _intent(ObjectiveKind.TESTS, True, match)
    if match := _WRITTEN_TEXT.search(request):
        return _intent(ObjectiveKind.DOCS, True, match)
    if match := _RESHAPE.search(request):
        return _intent(ObjectiveKind.REFACTOR, True, match)
    if not _BUILD_FIRST.search(request) or re.search(r"\bfix\w*\b", text, re.I):
        for kind, pattern in (
            (ObjectiveKind.BUG, _BUG),
            (ObjectiveKind.REFACTOR, _REFACTOR),
            (ObjectiveKind.BUG, _SYMPTOM),
        ):
            if match := pattern.search(text):
                return _intent(kind, True, match)
    if not _CHANGE_VERB.search(request) and (
        match := _STATEMENT.search(request) or _is_statement(request)
    ):
        return _intent(ObjectiveKind.BUG, True, match)
    building = _BUILD_FIRST.search(request)
    if building and not any(p.search(request) for p in (_TESTS, _DOCS, _RELEASE)):
        # "Add X. Include tests and update the docs" is a feature, whatever comes later.
        return _intent(ObjectiveKind.FEATURE, True, building)
    text = ". ".join(asks)
    # What is asked for first is the task: "Add X, with tests, and update the docs" is a
    # feature. On a tie the more specific tests/docs pattern, listed first, wins.
    asked = [
        (match.start(), order, kind, match)
        for order, (kind, pattern) in enumerate(
            (
                (ObjectiveKind.TESTS, _TESTS),
                (ObjectiveKind.DOCS, _DOCS),
                (ObjectiveKind.RELEASE, _RELEASE),
                (ObjectiveKind.FEATURE, _FEATURE),
            )
        )
        if (match := pattern.search(text))
    ]
    if asked:
        _, _, kind, match = min(asked, key=lambda item: item[:2])
        return _intent(kind, True, match)
    for kind, pattern in ((ObjectiveKind.TESTS, _TESTS_ANY), (ObjectiveKind.DOCS, _DOCS_ANY)):
        if match := pattern.search(text):
            return _intent(kind, True, match)
    return ObjectiveIntent(kind=ObjectiveKind.FEATURE, changes_code=True)

"""Deterministic worker output validation, normalization, and senior-escalation policy."""

from __future__ import annotations

import builtins
import json
import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.orchestration.intent import requests_code_change, security_signals

HIGH_RISK_TASK_TYPES: frozenset[str] = frozenset(
    {
        "architecture",
        "security_audit",
        "security_implementation",
        "autonomous_coding",
        "multi_file_refactor",
        "migration",
    }
)

# Types whose result is a draft for review, never a change to security code.
NON_IMPLEMENTING_TASK_TYPES: frozenset[str] = frozenset(
    {
    # A text about passwords protects nothing. Program code has a kind of its own.
    "making",
        "code_explanation",
        "code_review",
        "doc_summary",
        "documentation",
        "simple_research",
        "test_generation",
    }
)

REFUSAL_MARKERS: tuple[str, ...] = (
    "as an ai language model, i cannot",
    "i don't have access to",
    "i do not have access to",
    "unable to access the repository",
)

TEXT_CRITERION = "The answer names at least one specific file, function or fact from the context."
DRAFT_CRITERION = (
    "The draft refers to at least one real file, function or behavior of this project."
)
# AgentOS decides these itself by comparing the answer with the files. What the model says
# about them proves nothing, so a formatting slip there must not throw a good answer away.
CHECKED_AGAINST_FILES = frozenset({TEXT_CRITERION, DRAFT_CRITERION})

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


class Outcome(StrEnum):
    """What happens with an answer. The orchestrator acts on it; a model never decides it."""

    ACCEPTED = "ACCEPTED"
    # Something that another attempt or another model may get right.
    RETRYABLE = "RETRYABLE"
    # The worker cannot do it, so a senior has to.
    ESCALATE = "ESCALATE"
    # No safe way forward without the person.
    BLOCKED = "BLOCKED"


# Asking again does not help when the worker itself says that it cannot do it.
_CANNOT = ("own criterion", "unsure or could not see", "claimed missing access")


class QualityCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    normalized_content: str
    structured_output: dict[str, object] | None = None
    issues: list[str] = Field(default_factory=list)
    requires_escalation: bool = False
    escalation_reason: str | None = None

    @property
    def outcome(self) -> Outcome:
        if self.passed:
            return Outcome.ACCEPTED
        if any(words in issue for issue in self.issues for words in _CANNOT):
            return Outcome.ESCALATE
        return Outcome.RETRYABLE


_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "array": (list,),
    "object": (dict,),
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "null": (type(None),),
}


def _matches_json_type(value: Any, expected: str) -> bool:
    types = _JSON_TYPES.get(expected)
    if types is None:
        return False
    if isinstance(value, bool):
        return expected == "boolean"
    return isinstance(value, types)


def schema_issues(value: Any, schema: dict[str, Any], path: str = "") -> list[str]:
    """Check ``value`` against the JSON Schema subset used for worker contracts.

    Covers type, enum, required, properties, additionalProperties, items, and the common
    size and range limits, at every nesting level.
    """
    label = f"JSON field '{path}'" if path else "JSON output"
    expected = schema.get("type")
    allowed = [expected] if isinstance(expected, str) else expected
    if isinstance(allowed, list) and not any(_matches_json_type(value, str(t)) for t in allowed):
        return [f"{label} expected type '{' or '.join(map(str, allowed))}'."]
    issues: list[str] = []
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        issues.append(f"{label} must be one of {enum}.")
    if isinstance(value, dict):
        prefix = f"{path}." if path else ""
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        for key in schema.get("required") or []:
            if key not in value or value[key] in (None, "", []):
                issues.append(f"Missing or empty required JSON field: '{prefix}{key}'.")
        for key, item in value.items():
            spec = props.get(key)
            if isinstance(spec, dict):
                issues.extend(schema_issues(item, spec, f"{prefix}{key}"))
            elif schema.get("additionalProperties") is False:
                issues.append(f"Unexpected JSON field: '{prefix}{key}'.")
    elif isinstance(value, list):
        item_spec = schema.get("items")
        if isinstance(item_spec, dict):
            for index, item in enumerate(value):
                issues.extend(schema_issues(item, item_spec, f"{path}[{index}]"))
    sized = {"minLength": str, "maxLength": str, "minItems": list, "maxItems": list}
    for keyword, kind in sized.items():
        limit = schema.get(keyword)
        if isinstance(limit, int) and isinstance(value, kind):
            if (len(value) < limit) if keyword.startswith("min") else (len(value) > limit):
                issues.append(f"{label} violates {keyword}={limit}.")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        low, high = schema.get("minimum"), schema.get("maximum")
        if isinstance(low, (int, float)) and value < low:
            issues.append(f"{label} is below minimum={low}.")
        if isinstance(high, (int, float)) and value > high:
            issues.append(f"{label} is above maximum={high}.")
    return issues


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def _flatten_text(value: Any) -> str:
    if isinstance(value, dict):
        return "\n".join(_flatten_text(item) for item in value.values())
    if isinstance(value, list):
        return "\n".join(_flatten_text(item) for item in value)
    return "" if value is None else str(value)


def _deliverable_text(raw: str, parsed: dict[str, object] | None) -> str:
    """Return the work itself, without the worker's own claims about it.

    Evidence has to quote the deliverable. If claims counted, a worker could "prove" a
    criterion by repeating the same invented quote twice.
    """
    if parsed is None:
        return raw
    return _flatten_text({k: v for k, v in parsed.items() if k != "criteria_results"})


_STOP_WORDS = frozenset(
    "about above after again against because before being below between could does doing down "
    "during each from further have having here into itself json make more most only other over "
    "please return same should some such task than that their them then there these they this "
    "those through under until using very want what when where which while will with would write "
    "your".split()
)


def _topic_words(text: str) -> set[str]:
    # Identifiers count by their parts: test_verify and testVerify are about "verify".
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", text)
    words = re.findall(r"[a-z][a-z0-9]{3,}", split.lower())
    # A crude stem lets "summarize" meet "summary" and "tests" meet "test".
    return {word.rstrip("s")[:6] for word in words if word not in _STOP_WORDS}


def criteria_output_schema(
    acceptance_criteria: list[str], expected: dict[str, object] | None = None
) -> dict[str, object]:
    """Build the JSON schema a worker must return so each criterion can be checked."""
    base = dict(expected or {})
    raw_props = base.get("properties")
    props: dict[str, object] = dict(raw_props) if isinstance(raw_props, dict) else {}
    raw_required = base.get("required")
    required = [str(k) for k in raw_required] if isinstance(raw_required, list) else []
    if not expected:
        props["answer"] = {"type": "string"}
        required.append("answer")
    if acceptance_criteria:
        props["criteria_results"] = {
            "type": "array",
            "minItems": len(acceptance_criteria),
            "items": {
                "type": "object",
                "required": ["criterion", "status", "evidence_refs"],
                "properties": {
                    "criterion": {"type": "string"},
                    "status": {"type": "string"},
                    "evidence_refs": {"type": "array", "items": {"type": "string"}},
                },
            },
        }
        required.append("criteria_results")
    return {**base, "type": "object", "properties": props, "required": required}


def extract_json_object(
    content: str, existing: dict[str, object] | None = None
) -> dict[str, object] | None:
    """Return parsed JSON dict from structured output, raw text, or markdown JSON fence."""
    if isinstance(existing, dict):
        return _without_label(existing)
    stripped = content.strip()
    if not stripped:
        return None
    candidates = [stripped]
    for match in _JSON_FENCE_RE.finditer(stripped):
        candidates.append(match.group(1).strip())
    if "{" in stripped and "}" in stripped:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if end > start:
            candidates.append(stripped[start : end + 1])
    # A trailing comma is the most common slip of small models and changes nothing.
    candidates += [re.sub(r",(\s*[}\]])", r"\1", cand) for cand in list(candidates)]
    for cand in candidates:
        try:
            parsed = json.loads(cand)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict):
            return _without_label(parsed)
    return None


# How the instructions name the example of a reply. Some models copy the name as well.
REPLY_LABEL = "reply_with_json_like"


def _without_label(reply: dict[str, object]) -> dict[str, object]:
    inner = reply.get(REPLY_LABEL)
    return inner if len(reply) == 1 and isinstance(inner, dict) else reply


_SOURCE_PATH = re.compile(
    r"[\w./-]*\w\.(?:py|js|jsx|ts|tsx|go|rs|java|rb|c|h|cc|cpp|swift|kt|php|cs|sh|sql|html|css|"
    r"md|json|toml|ya?ml)\b"
)
_DEFINITION = re.compile(
    r"\b(?:def|class|function|func|fn|const|let|var|interface|struct|enum|type)\s+([A-Za-z_]\w{2,})"
)
_UNSURE = (
    "i am not sure",
    "i'm not sure",
    "i cannot see",
    "i can't see",
    "i do not know",
    "i don't know",
    "not enough information",
    "unable to determine",
    "cannot determine",
    "please provide",
    "please share",
    "more information",
    "more context",
    "lacks detail",
    "insufficient",
    "might be relevant",
    "may be relevant",
)
# An idea for the future, or a guess that is marked as one, may use names that do not exist yet.
_SUGGESTS = re.compile(
    r"\b(could|should|would|might|you can|consider|suggest\w*|recommend\w*|such as|for example|"
    r"e\.g|instead of)\b|^\W*(?:add|create|introduce)\b",
    re.I,
)
_GUESSES = re.compile(r"\b(probably|likely|perhaps|maybe|seems?|appears?|judging)\b", re.I)
_DENIES = re.compile(r"\b(no|not|without|missing|lacks?|never|none|neither|isn't|doesn't)\b", re.I)
# Written like file names, but names of products.
_JS_PRODUCTS = frozenset(
    f"{name}.js"
    for name in (
        "alpine angular backbone chart d3 ejs ember express moment next node nuxt p5 react "
        "socket.io three vue"
    ).split()
)
# Storage and network products an answer may only bring up if the project mentions them.
_PRODUCTS = re.compile(
    r"\b(mysql|mariadb|postgres(?:ql)?|sqlite|mongodb|redis|memcached|kafka|rabbitmq|celery|"
    r"elasticsearch|dynamodb|cassandra|sentry|datadog|stripe|twilio|sendgrid|nginx|firebase|supabase|kubernetes|graphql|grpc|websockets?|oauth2?)\b",
    re.I,
)
# Something written as code: a call, or a name with an underscore inside.
_CODE_NAME = re.compile(
    r"\b([A-Za-z_]\w{2,})(?=\((?!s\)))|\b([A-Za-z]\w*_\w+|[A-Za-z]?[a-z]+[A-Z]\w*|"
    r"[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+)\b"
)
# Written like class names, but names of languages, formats and products.
_PROPER_NAMES = frozenset(
    "javascript typescript github gitlab bitbucket openapi pytorch numpy fastapi sqlalchemy macos "
    "ios ipados iphone dataframe powershell youtube linkedin csv2 oauth utf8 datetime".split()
)
_KEYWORDS = frozenset("catch for func function if return switch while with print super".split())
_COMMON_CALLS = frozenset(
    name
    for source in (builtins, str, list, dict, set)
    for name in dir(source)
) | {"json", "map", "filter", "push", "then", "log", "main", "text", "read", "write", "close"}
# Words any answer about code can contain without saying anything.
_EMPTY_WORDS = frozenset(
    {
        word[:6]
        for word in (
            "answer cause change code correct error file files function functions fixed general "
            "issue issues logic needs post probably problem problems program project related root "
            "should software something source step steps system todo work works wrong "
            "application clean contains defined details efficient explain handles implements "
            "implementation later located manner module part relevant responsible scalable see "
            "structured well list lists shown here file folder"
        ).split()
    }
)


class Grounding(BaseModel):
    """What the worker was shown, so an answer can be compared with it."""

    model_config = ConfigDict(extra="forbid")

    names: frozenset[str]
    project_files: frozenset[str] = frozenset()
    # Names of what the files define, and names that can only come from code.
    identifiers: frozenset[str] = frozenset()
    # Every word of the files it was shown, in lower case.
    words: frozenset[str] = frozenset()
    # File names that the text of these files mentions, such as one that a test creates.
    mentioned_files: frozenset[str] = frozenset()
    # The answer is about something outside of the project, with web pages as sources.
    outside: bool = False
    # The answer has to quote real code, which is checked too. Then it may also name something
    # that does not exist yet, such as a variable of the repair it suggests.
    quotes_code: bool = False

    @classmethod
    def from_files(
        cls,
        files: list[dict[str, str]],
        project_files: list[str],
        *,
        outside: bool = False,
        quotes_code: bool = False,
    ) -> Grounding:
        names: set[str] = set()
        identifiers: set[str] = set()
        for item in files:
            path = item.get("path", "")
            names.update({path, path.rsplit("/", 1)[-1]})
            identifiers.update(_DEFINITION.findall(item.get("excerpt", "")))
            for called, written in _CODE_NAME.findall(item.get("excerpt", "")):
                if written:
                    identifiers.add(written)
                elif called not in _KEYWORDS and len(called) > 3:
                    names.add(called)
                    if _CODE_NAME.fullmatch(called):
                        identifiers.add(called)
        return cls(
            names=frozenset(name for name in names | identifiers if name),
            identifiers=frozenset(identifiers),
            outside=outside,
            quotes_code=quotes_code,
            project_files=frozenset(project_files),
            mentioned_files=frozenset(
                name.lstrip("./")
                for item in files
                for name in _paths_in(item.get("excerpt", ""))
            ),
            words=frozenset(
                word.lower()
                for item in files
                for word in re.findall(r"\w+", f"{item.get('path')} {item.get('excerpt')}")
            ),
        )


def _sentences(text: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.!?])\s+|\n+", text) if part.strip()]


def _source_issues(answer: str, sources: list[str]) -> list[str]:
    """An answer from the web has to say where it is from, and only name pages it was given."""
    cited = {url.rstrip(".,;:!?/") for url in re.findall(r"https?://[^\s<>\"'`)\]]+", answer)}
    known = {url.rstrip("/") for url in sources}
    issues = []
    if not cited & known:
        issues.append("The answer names none of the sources it was given.")
    if invented := sorted(cited - known):
        issues.append(f"The answer names pages it was not given: {', '.join(invented[:3])}.")
    return issues


def grounding_issues(answer: str, objective: str, grounding: Grounding) -> list[str]:
    """Check the answer against the files instead of trusting what the worker says about it.

    This finds invented names and answers without content. It cannot find a wrong statement
    about something that exists, so the user is always told that a free model wrote the answer.
    """
    issues: list[str] = []
    # Admitting one gap is honest. What counts is whether anything is left without it.
    sentences = [
        part for part in _sentences(answer) if not any(word in part.lower() for word in _UNSURE)
    ]
    sure = " ".join(sentences)
    if not sentences:
        issues.append("The answer says it is unsure or could not see the files.")
    exact = _mentions(sure, grounding.identifiers)
    if sentences and not exact and not _mentions(sure, grounding.names):
        issues.append("The answer names no file, function or class from the files it was given.")
    if grounding.project_files:
        claims = [
            part for part in sentences if not (_DENIES.search(part) or _SUGGESTS.search(part))
        ]
        certain = [part for part in claims if not _GUESSES.search(part)]
        # A file that the person asks for is no invention, although it does not exist yet.
        wanted = frozenset(name.lstrip("./") for name in _paths_in(objective))
        known_files = grounding.project_files | grounding.mentioned_files | wanted
        if not grounding.outside:
            issues.extend(_unknown_files(" ".join(claims), known_files))
        if not grounding.quotes_code:
            # The names of files were judged above, so "test_x" in "test_x.py" is no function.
            names = re.sub(rf"(?:{_SOURCE_PATH.pattern})(?!\()", " ", " ".join(certain))
            issues.extend(_unknown_names(names, objective, grounding.words))
    # Pointing to a file is not an answer. Naming a function in it says a little more.
    known = _topic_words(objective) | _EMPTY_WORDS | _topic_words(" ".join(_paths_in(sure)))
    # A draft may be short: a senior checks all of it.
    # Code speaks for itself: a draft that defines something new does say something.
    defines = not grounding.project_files and bool(
        set(_DEFINITION.findall(answer)) - grounding.identifiers
    )
    enough = 2 if exact or not grounding.project_files else 4
    if not defines and len(_topic_words(sure) - known) < enough:
        issues.append("The answer says nothing beyond the task and the names of files.")
    return issues


def _mentions(text: str, names: frozenset[str]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) for name in names)


def _paths_in(text: str) -> list[str]:
    return [match.group(0) for match in _SOURCE_PATH.finditer(text)]


def _tests_one_of(name: str, known: frozenset[str]) -> bool:
    """Whether ``name`` is the usual name of a test for a known file. Then it is a proposal."""
    stem = name.rsplit("/", 1)[-1].split(".", 1)[0]
    tested = re.sub(r"^test_|_test$|_spec$", "", stem) if ".test." not in name else stem
    if tested == stem and not re.search(r"\.(?:test|spec)\.", name):
        return False
    return any(file.rsplit("/", 1)[-1].split(".", 1)[0] == tested for file in known)


def _unknown_files(claims: str, project_files: frozenset[str]) -> list[str]:
    mentioned = {
        match.group(0).lstrip("./")
        for match in _SOURCE_PATH.finditer(claims)
        # ``response.json()`` is a call, not a file.
        if claims[match.end() : match.end() + 1] != "("
    }
    return [
        f"The answer mentions '{name}', which is not in the project."
        for name in sorted(mentioned)
        if name.lower() not in _JS_PRODUCTS
        and not _tests_one_of(name, project_files)
        and not any(
            known.lstrip("./") == name or known.endswith(("/" + name, "/." + name))
            for known in project_files
        )
    ]


def _unknown_names(claims: str, objective: str, words: frozenset[str]) -> list[str]:
    allowed = words | {word.lower() for word in re.findall(r"\w+", objective)}
    found = {call or name for call, name in _CODE_NAME.findall(claims)}
    unknown = sorted(
        name
        for name in found
        if name not in _COMMON_CALLS and name.lower() not in allowed | _PROPER_NAMES
    )
    unknown += sorted({m for m in _PRODUCTS.findall(claims) if m.lower() not in allowed})
    return [f"The answer mentions '{name}', which is not in the files." for name in unknown]


def _same_text(text: str) -> str:
    """Compare criteria by their words: small models drop a full stop or change the case."""
    return " ".join(re.findall(r"\w+", text.casefold()))


def _quote(reference: object) -> str:
    text = re.sub(r"^\s*output\s*:\s*", "", str(reference), flags=re.I)
    return _normalize(text.strip().strip("\"'`\u201c\u201d\u2018\u2019"))


# The agent says that it did not do the work, whatever else it says politely.
_REFUSES = re.compile(
    r"\b(?:i(?:['\u2019]m| am) (?:sorry|afraid|unable|not able)\b|"
    r"i (?:can(?:not|['\u2019]t)|won['\u2019]t|could(?: not|n['\u2019]t)|am not able to) "
    r"(?:help|assist|do (?:that|this)|access|read|open|complete|continue|"
    r"(?:see|find) (?:the|your) (?:files?|code|repo\w*|project))\b|"
    r"i (?:do not|don['\u2019]t) have (?:any )?(?:access|permission|enough)\b|"
    r"as an ai\b|(?:please|could you) (?:provide|share|paste|upload|clarify)\b|"
    r"(?:nicht|leider nicht) (?:helfen|zugreifen)\b|kein(?:en)? zugriff\b|"
    r"no (?:puedo ayudar|tengo acceso)|ne peux pas (?:vous )?aider|n['\u2019]ai pas acc\u00e8s)",
    re.I,
)
# The lines that every agent is asked for at the end say nothing about the work itself.
_SECURITY_LINE = re.compile(r"^\W*SECURITY\W*:.*$", re.M)
_FINDING_LINE = re.compile(r"^\W*FINDING\W*:.*\S", re.M)
_YES_OR_NO = re.compile(
    r"\A\W*(?:yes|no|ja|nein|oui|non|s\u00ed|si|sim|n\u00e3o|\u662f|\u5426|\u4e0d|"
    r"\u306f\u3044|\u3044\u3044\u3048)(?!\w)",
    re.I,
)
_SMALL_WORDS = frozenset(
    "all and any are because but can could does for from has have how into its not one only that "
    "the them then there they this two was what when which while who why will with you your".split()
)


def senior_answer_issues(answer: str, about: str | None = None) -> list[str]:
    """What makes a senior agent's text useless as the result of a step.

    Seniors are trusted to be right, and asking another one costs quota, so this is much milder
    than the check for small models. It finds refusals, empty phrases, and longer answers that
    share no word with ``about``: the task and the files it is about, if they are given.
    """
    text = _SECURITY_LINE.sub("", answer).strip()
    words = re.findall(r"\w+", text)
    # Chinese and Japanese have no spaces between words, so there the letters are counted.
    size = max(len(words), sum(ord(letter) > 0x2E7F for letter in text) // 2)
    if _REFUSES.search(text[:400]) and size < 80 and not _SOURCE_PATH.search(text):
        return ["The agent says that it did not do this."]
    if _FINDING_LINE.search(text):
        return []
    if size < 3 and not (_YES_OR_NO.search(text) and "?" in (about or "")):
        return ["The answer says nothing."]
    if about is None or size < 8 or not text.isascii():
        return []
    known = {word.lower() for word in re.findall(r"\w{3,}", about)}
    if {word.lower() for word in words} & known - _STOP_WORDS - _SMALL_WORDS:
        return []
    if _topic_words(text) & _topic_words(about):
        return []
    return ["The answer is about something else."]


class WorkerOutputValidator:
    """Validates bounded inference-worker results before allowing child task completion."""

    def should_escalate_before_execution(
        self,
        *,
        task_type: str,
        complexity: str,
        required_capabilities: list[str] | None = None,
        objective: str = "",
    ) -> tuple[bool, str | None]:
        t = task_type.strip().lower()
        c = complexity.strip().lower()
        caps = {x.strip().lower() for x in (required_capabilities or [])}
        if t in HIGH_RISK_TASK_TYPES:
            return (
                True,
                f"Task type '{task_type}' requires a senior coding agent (not a small worker).",
            )
        signals = security_signals(objective)
        if signals and t not in NON_IMPLEMENTING_TASK_TYPES and requests_code_change(objective):
            return (
                True,
                "HUMAN_REVIEW_REQUIRED: this is security implementation work "
                f"({', '.join(signals[:3])}) and needs a senior coding agent.",
            )
        if c == "high":
            return (
                True,
                "High-complexity tasks must escalate to a senior coding agent.",
            )
        if "autonomous_coding" in caps:
            return (
                True,
                "Autonomous repository coding requires a senior coding agent.",
            )
        return (False, None)

    def validate(
        self,
        content: str,
        *,
        acceptance_criteria: list[str] | None = None,
        expected_output_schema: dict[str, object] | None = None,
        required_terms: list[str] | None = None,
        structured_output: dict[str, object] | None = None,
        context_provided: bool = False,
        objective: str = "",
        grounding: Grounding | None = None,
        cut_off: bool = False,
        sources: list[str] | None = None,
    ) -> QualityCheckResult:
        normalized = content.strip()
        issues: list[str] = []
        parsed_obj = extract_json_object(normalized, existing=structured_output)

        if not normalized and parsed_obj is None:
            issues.append("Empty worker output.")
            return QualityCheckResult(
                passed=False,
                normalized_content="",
                structured_output=None,
                issues=issues,
                requires_escalation=True,
                escalation_reason="Worker returned empty output.",
            )

        if cut_off:
            # Everything after the cut is missing, so complaining about each part would mislead.
            issues.append("The reply was cut off at the length limit. Answer in fewer words.")
            return QualityCheckResult(
                passed=False,
                normalized_content=normalized,
                structured_output=parsed_obj,
                issues=issues,
                requires_escalation=True,
                escalation_reason=issues[0],
            )

        lowered = normalized.lower()
        if context_provided and any(marker in lowered for marker in REFUSAL_MARKERS):
            issues.append("Worker claimed missing access despite supplied context packet.")

        if expected_output_schema is not None:
            if parsed_obj is None:
                issues.append("Expected valid JSON object matching output schema.")
            else:
                issues.extend(schema_issues(parsed_obj, expected_output_schema))

        deliverable = _deliverable_text(normalized, parsed_obj)
        topic = _topic_words(objective)
        # Comparing with the files, where possible, says more than shared words.
        if grounding is None and topic and not topic & _topic_words(deliverable):
            issues.append("Output is off-topic: it shares no key term with the task.")

        if grounding is not None and expected_output_schema is None:
            reply = parsed_obj.get("answer") if parsed_obj else None
            if not isinstance(reply, str) or not reply.strip():
                issues.append("The reply has no 'answer', which was asked for.")

        if grounding is not None:
            issues.extend(grounding_issues(deliverable, objective, grounding))

        if sources:
            issues.extend(_source_issues(deliverable, sources))

        if required_terms:
            searchable = deliverable.lower()
            missing_terms = [t for t in required_terms if t.strip() and t.lower() not in searchable]
            if missing_terms:
                issues.append(
                    f"Output missing required context terms: {', '.join(missing_terms)}."
                )

        if grounding is not None and acceptance_criteria:
            claimed = parsed_obj.get("criteria_results") if parsed_obj else None
            for item in claimed if isinstance(claimed, list) else []:
                status = str(item.get("status")).strip().upper() if isinstance(item, dict) else ""
                if status in {"FAIL", "FAILED", "UNKNOWN"}:
                    issues.append(f"The worker says it did not meet its own criterion: {status}.")
            acceptance_criteria = [
                item for item in acceptance_criteria if item not in CHECKED_AGAINST_FILES
            ]

        if acceptance_criteria and len(normalized) < 12 and parsed_obj is None:
            issues.append("Output is too short to satisfy acceptance criteria.")

        if acceptance_criteria:
            criteria_results = parsed_obj.get("criteria_results") if parsed_obj else None
            if not isinstance(criteria_results, list):
                issues.append("Missing criteria_results array for acceptance-criteria validation.")
            else:
                evidence_text = _normalize(deliverable)
                expected = [criterion.strip() for criterion in acceptance_criteria]
                by_words = {_same_text(criterion): criterion for criterion in expected}
                observed: dict[str, dict[str, object]] = {}
                for index, item in enumerate(criteria_results):
                    if not isinstance(item, dict):
                        issues.append(f"criteria_results[{index}] must be an object.")
                        continue
                    criterion = item.get("criterion")
                    status = item.get("status")
                    if not isinstance(criterion, str) or not criterion.strip():
                        issues.append(
                            f"criteria_results[{index}].criterion must be non-empty text."
                        )
                        continue
                    key = by_words.get(_same_text(criterion), criterion.strip())
                    status = str(status).strip().upper()
                    item = {**item, "status": status}
                    if key in observed:
                        issues.append(f"Duplicate acceptance-criteria result: '{key}'.")
                    if status not in {"PASS", "FAIL", "UNKNOWN"}:
                        issues.append(
                            f"Criterion '{key}' has invalid status; expected "
                            "PASS, FAIL, or UNKNOWN."
                        )
                    observed[key] = item

                missing = [criterion for criterion in expected if criterion not in observed]
                extra = [criterion for criterion in observed if criterion not in expected]
                if missing:
                    issues.append("Missing result for acceptance criteria: " + "; ".join(missing))
                if extra:
                    issues.append(
                        "Results include undeclared acceptance criteria: " + "; ".join(extra)
                    )
                for criterion in expected:
                    item = observed.get(criterion)
                    if item is None:
                        continue
                    status = item.get("status")
                    if status != "PASS":
                        issues.append(f"Acceptance criterion '{criterion}' is {status}.")
                        continue
                    refs = item.get("evidence_refs")
                    if not isinstance(refs, list) or not refs:
                        issues.append(f"Passing criterion '{criterion}' requires evidence_refs.")
                        continue
                    quotes = [_quote(ref) for ref in refs if isinstance(ref, str)]
                    verified_ref = any(
                        len(quote) >= 8 and quote in evidence_text for quote in quotes
                    )
                    if not verified_ref:
                        issues.append(
                            f"Passing criterion '{criterion}' has no evidence reference "
                            "anchored in the worker output."
                        )

        passed = not issues
        return QualityCheckResult(
            passed=passed,
            normalized_content=normalized,
            structured_output=parsed_obj,
            issues=issues,
            requires_escalation=not passed,
            escalation_reason="; ".join(issues) if not passed else None,
        )

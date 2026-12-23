"""Stage 3: usage accounting, untruncated provider events, and explicit turn outcomes."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models.provider import (
    ProviderExecutionResult,
    ProviderUsage,
    QuotaConfidence,
    extract_token_counts,
    observed_provider_usage,
    serialize_provider_usage,
    turn_succeeded,
)
from app.providers.acp_client import (
    MAX_BUFFERED_PROVIDER_EVENTS,
    ACPError,
    ACPTransport,
    acp_allow_once,
    acp_turn_status,
)
from app.providers.antigravity.adapter import AntigravityACPProvider
from app.providers.codex.adapter import CodexSDKProvider


def test_usage_uses_the_last_turn_not_the_thread_total() -> None:
    counts = extract_token_counts(
        {
            "last": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
            "total": {"inputTokens": 900, "outputTokens": 100, "totalTokens": 1000},
        }
    )
    assert counts is not None
    assert (counts.input_tokens, counts.output_tokens, counts.total_tokens) == (10, 5, 15)
    assert counts.cached_input_tokens is None


@pytest.mark.parametrize("raw", [None, {}, {"note": "n/a"}, {"totalTokens": None}, "42", True])
def test_unrecognized_usage_is_unknown_never_observed_or_zero(raw: object) -> None:
    usage = observed_provider_usage("x", raw)
    assert usage.quota_confidence is QuotaConfidence.UNKNOWN
    assert usage.tokens is None
    stored = serialize_provider_usage(raw)
    assert stored["quota_confidence"] == "UNKNOWN"
    assert stored["tokens"] is None


def test_real_codex_sdk_usage_object_round_trips() -> None:
    v2 = pytest.importorskip("openai_codex.generated.v2_all")
    breakdown = {
        "cachedInputTokens": 3,
        "inputTokens": 100,
        "outputTokens": 20,
        "reasoningOutputTokens": 7,
        "totalTokens": 120,
    }
    raw = v2.ThreadTokenUsage.model_validate({"last": breakdown, "total": breakdown})
    stored = json.loads(json.dumps(serialize_provider_usage(observed_provider_usage("c", raw))))
    assert stored["quota_confidence"] == "OBSERVED"
    assert stored["tokens"]["reasoning_output_tokens"] == 7
    assert json.loads(stored["usage_value"])["last"]["totalTokens"] == 120


def test_estimated_usage_keeps_its_label() -> None:
    stored = serialize_provider_usage(
        ProviderUsage(usage_source="local", quota_confidence=QuotaConfidence.ESTIMATED)
    )
    assert stored["quota_confidence"] == "ESTIMATED"


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"turn_status": "completed"}, True),
        ({"turn_status": "completed", "exit_code": 0}, True),
        ({"exit_code": 0}, True),
        ({}, False),
        ({"turn_status": "completed", "exit_code": 1}, False),
        ({"turn_status": "cancelled"}, False),
        ({"turn_status": "refused", "exit_code": 0}, False),
        ({"turn_status": "limit_reached"}, False),
        ({"turn_status": "failed"}, False),
    ],
)
def test_turn_success_requires_a_reported_completion(fields: dict, expected: bool) -> None:
    assert turn_succeeded(ProviderExecutionResult(output="x", **fields)) is expected


def test_boolean_exit_code_is_not_success() -> None:
    assert turn_succeeded(SimpleNamespace(exit_code=False)) is False


def test_allow_once_uses_the_agents_own_option_id() -> None:
    always = {"optionId": "a", "kind": "allow_always"}
    once = {"optionId": "proceed-7", "kind": "allow_once"}
    assert acp_allow_once({"options": [always, once]}) == {
        "outcome": "selected",
        "optionId": "proceed-7",
    }
    assert acp_allow_once({"options": [always]}) == {"outcome": "cancelled"}
    assert acp_allow_once({}) == {"outcome": "cancelled"}


def test_unfamiliar_stop_reason_is_unknown() -> None:
    assert acp_turn_status({"stopReason": "end_turn"}) == "completed"
    assert acp_turn_status({"stopReason": "brand_new"}) == "unknown"
    assert acp_turn_status({}) == "unknown"


FAKE_AGENT = r'''
import json, sys
mode = sys.argv[1]
def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n"); sys.stdout.flush()
def chunk(text):
    send({"method": "session/update", "params": {"sessionId": "s", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})
for line in sys.stdin:
    msg = json.loads(line)
    if msg["method"] == "initialize":
        send({"id": msg["id"], "result": {}})
    elif msg["method"] == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "s"}})
    elif msg["method"] == "session/prompt":
        if mode == "die":
            sys.stderr.write("fatal: model quota used up\n"); sys.exit(3)
        if mode == "many":
            for i in range(int(sys.argv[2])): chunk(f"{i},")
        if mode == "big":
            sys.stderr.write("noise " * 50000); sys.stderr.flush()
            chunk("B" * 300000)
        send({"id": msg["id"], "result": {"stopReason": "end_turn",
              "usage": {"inputTokens": 11, "outputTokens": 4, "totalTokens": 15}}})
'''


def _agent(tmp_path: Path, *args: str) -> AntigravityACPProvider:
    script = tmp_path / "agent.py"
    script.write_text(FAKE_AGENT, encoding="utf-8")
    launcher = tmp_path / "agy"
    quoted = " ".join(args)
    launcher.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{script}" {quoted}\n', encoding="utf-8"
    )
    launcher.chmod(0o755)
    return AntigravityACPProvider(executable=str(launcher))


async def _turn(provider: AntigravityACPProvider, cwd: Path) -> ProviderExecutionResult:
    session = await provider.create_session(
        {
            "agentos_session_id": "a",
            "cwd": str(cwd),
            "permission_mode": "READ_ONLY",
            "request_timeout_seconds": 20,
        }
    )
    assert session.provider_session_id is not None
    try:
        return await provider.send_message(session.provider_session_id, "go")
    finally:
        await provider.close_session(session.provider_session_id)


async def test_answer_longer_than_the_event_buffer_is_complete(tmp_path: Path) -> None:
    count = MAX_BUFFERED_PROVIDER_EVENTS + 500
    result = await _turn(_agent(tmp_path, "many", str(count)), tmp_path)
    assert result.output == "".join(f"{i}," for i in range(count))
    assert result.events[-1].event_type == "agentos/events_dropped"
    assert result.events[-1].payload["count"] == 500
    assert turn_succeeded(result)
    assert result.usage is not None and result.usage.tokens is not None
    assert result.usage.tokens.total_tokens == 15


async def test_large_message_and_noisy_stderr_do_not_stall_the_turn(tmp_path: Path) -> None:
    result = await _turn(_agent(tmp_path, "big"), tmp_path)
    assert result.output == "B" * 300_000
    assert result.events[0].payload["truncated"] is True


async def test_agent_that_dies_mid_turn_fails_at_once_with_its_error(tmp_path: Path) -> None:
    with pytest.raises(ACPError, match="model quota used up"):
        await _turn(_agent(tmp_path, "die"), tmp_path)


async def test_transport_text_resets_between_turns() -> None:
    transport = ACPTransport("unused", ())
    update = {"sessionUpdate": "agent_message_chunk", "content": {"text": "one"}}
    await transport._handle_message({"method": "session/update", "params": {"update": update}})
    assert transport.turn_text() == "one"
    with pytest.raises(FileNotFoundError):
        await transport.prompt("s", "next")
    assert transport.turn_text() == ""


async def _codex_result(notifications: list[SimpleNamespace]) -> ProviderExecutionResult:
    class _Handle:
        id = "turn"
        thread_id = "thread"

        async def stream(self):
            for item in notifications:
                yield item

    class _Thread:
        async def turn(self, _message: str, source: str = "ci"):
            return _Handle()

    provider = CodexSDKProvider()
    provider._threads["thread"] = _Thread()
    result = await provider.send_message("thread", "task")
    assert await provider.get_events("thread") == result.events
    return result


async def test_codex_event_payload_is_not_cut_at_512_characters() -> None:
    body = "x" * 5000
    result = await _codex_result(
        [SimpleNamespace(method="future/event", payload={"text": body})]
    )
    assert result.events[0].payload["text"] == body
    assert result.events[0].payload["normalized_type"] == "unknown"
    assert result.turn_status == "unknown"
    assert not turn_succeeded(result)


async def test_codex_oversized_payload_says_it_was_cut() -> None:
    result = await _codex_result([SimpleNamespace(method="e", payload={"t": "y" * 100_000})])
    payload = result.events[0].payload
    assert payload["truncated"] is True
    assert payload["original_chars"] > 100_000


async def test_codex_failed_turn_is_not_success() -> None:
    turn = SimpleNamespace(status="failed", error=SimpleNamespace(message="limit"), usage=None)
    result = await _codex_result(
        [SimpleNamespace(method="turn/completed", payload=SimpleNamespace(turn=turn))]
    )
    assert result.turn_status == "failed"
    assert result.error == "limit"
    assert not turn_succeeded(result)


async def test_codex_does_not_claim_write_support() -> None:
    caps = await CodexSDKProvider().get_capabilities()
    assert caps.supports_file_edits is False
    assert caps.capability_matrix is not None
    assert caps.capability_matrix.file_write.value in {"BLOCKED_BY_POLICY", "UNSUPPORTED"}


def test_a_refusal_answers_one_request_and_does_not_end_the_turn() -> None:
    """Found with the real Copilot: after "cancelled" it stopped without any answer."""
    from app.providers.acp_client import acp_refuse

    no = {"kind": "reject_once", "optionId": "n1"}
    always = {"kind": "reject_always", "optionId": "n2"}
    yes = {"kind": "allow_once", "optionId": "y"}
    assert acp_refuse({"options": [yes, always, no]}) == {"outcome": "selected", "optionId": "n1"}
    for unclear in ({}, {"options": [yes]}, {"options": [yes, always]}, {"options": "no"}):
        assert acp_refuse(unclear) == {"outcome": "cancelled"}

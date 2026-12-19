from app.providers.acp_client import (
    MAX_BUFFERED_PROVIDER_EVENTS,
    ACPTransport,
    acp_event_text,
    normalize_acp_event,
)


def test_normalize_acp_event_preserves_session_update():
    event = normalize_acp_event(
        {
            "method": "session/update",
            "params": {
                "sessionId": "provider-123",
                "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "hello"}},
            },
        }
    )
    assert event["event_id"]
    assert event["event_type"] == "agent_message_chunk"
    assert event["payload"]["sessionId"] == "provider-123"


def test_normalize_acp_event_has_stable_type():
    event = normalize_acp_event({"method": "session/status", "params": {}})
    assert event["event_type"] == "session/status"


def test_extract_acp_assistant_text_from_streamed_chunk():
    event = {
        "method": "session/update",
        "params": {
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "Finished the task."},
            }
        },
    }

    assert acp_event_text(event) == "Finished the task."


async def test_acp_event_buffer_is_bounded_and_keeps_recent_events():
    transport = ACPTransport("unused", ())
    for event_number in range(MAX_BUFFERED_PROVIDER_EVENTS + 1):
        await transport._handle_message(
            {
                "method": "session/update",
                "params": {"event_number": event_number},
            }
        )

    assert transport.events.qsize() == MAX_BUFFERED_PROVIDER_EVENTS
    assert transport.events.get_nowait()["params"]["event_number"] == 1

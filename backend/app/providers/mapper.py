from app.models.provider import ProviderEvent


def normalize_provider_event(
    event_id: str, event_type: str, payload: dict[str, object]
) -> ProviderEvent:
    return ProviderEvent(event_id=event_id, event_type=event_type, payload=payload)

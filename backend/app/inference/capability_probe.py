"""Check on request whether a model really supports tool calls or structured output.

A probe sends one harmless request and records the answer for a day, or for a month if it is about
seeing pictures. Routing never starts one:
until a person runs `agentos models probe`, an undeclared capability stays unknown and unused.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.core.pictures import COLOURS, some_colours, striped_picture
from app.inference.base import InferenceError, InferenceProvider
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ChatMessage, InferenceRequest, ToolDefinition

PROBE_TIMEOUT_SECONDS = 10.0
VISION_TIMEOUT_SECONDS = 25.0  # Some models think about a picture first.
PROBE_LIFETIME = timedelta(hours=24)
# As long as a model is allowed. Nobody shall have to ask again each day whether it can see.
VISION_LIFETIME = timedelta(days=30)
ProbeCapability = Literal["tool_calling", "structured_output", "vision"]
PROBE_CAPABILITIES: tuple[ProbeCapability, ...] = ("tool_calling", "structured_output", "vision")


class ProbeRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: ProbeCapability
    # True or False only when the model answered; a timeout or an error proves nothing.
    supported: bool | None
    evidence: str
    model_identity: str
    checked_at: datetime
    expires_at: datetime

    def verdict_for(self, model: ModelProfileInfo, now: datetime | None = None) -> bool | None:
        """Return the stored answer while it is recent and about this exact model build."""
        if (now or datetime.now(UTC)) >= self.expires_at:
            return None
        return self.supported if self.model_identity == model_identity(model) else None


def model_identity(model: ModelProfileInfo) -> str:
    parts: tuple[Any, ...] = (
        model.provider_type,
        model.model_id,
        model.size_bytes,
        model.quantization,
        model.parameter_size,
    )
    return "|".join("" if part is None else str(part) for part in parts)


def _request(
    model_id: str, capability: ProbeCapability, colours: list[str] | None = None
) -> InferenceRequest:
    if capability == "vision":
        question = (
            "The picture shows upright stripes. Name their colours from left to right, one word "
            f"for each. Choose from: {', '.join(COLOURS)}. Reply only with the colours."
        )
        shown = [striped_picture(colours or some_colours())]
        return InferenceRequest(
            model_id=model_id,
            messages=[ChatMessage(role="user", content=question, pictures=shown)],
            max_output_tokens=1024,  # Some think first, and that counts.
            temperature=0.0,
            timeout_seconds=VISION_TIMEOUT_SECONDS,
        )
    if capability == "tool_calling":
        return InferenceRequest(
            model_id=model_id,
            messages=[ChatMessage(role="user", content="Call report_number with the number 7.")],
            tools=[
                ToolDefinition(
                    name="report_number",
                    description="Report a number.",
                    parameters_schema={
                        "type": "object",
                        "properties": {"number": {"type": "integer"}},
                        "required": ["number"],
                    },
                )
            ],
            tool_calling_verified=True,  # Otherwise the adapter would drop the tool.
            max_output_tokens=64,
            temperature=0.0,
            timeout_seconds=PROBE_TIMEOUT_SECONDS,
        )
    return InferenceRequest(
        model_id=model_id,
        messages=[ChatMessage(role="user", content='Reply with the JSON object {"number": 7}.')],
        response_format={
            "type": "object",
            "properties": {"number": {"type": "integer"}},
            "required": ["number"],
        },
        max_output_tokens=64,
        temperature=0.0,
        timeout_seconds=PROBE_TIMEOUT_SECONDS,
    )


async def probe_capability(
    adapter: InferenceProvider, model: ModelProfileInfo, capability: ProbeCapability
) -> ProbeRecord:
    """Send exactly one request, without retries."""
    supported: bool | None = None
    colours = some_colours()
    seconds = VISION_TIMEOUT_SECONDS if capability == "vision" else PROBE_TIMEOUT_SECONDS
    try:
        async with asyncio.timeout(seconds):
            response = await adapter.generate(_request(model.model_id, capability, colours))
    except TimeoutError:
        evidence = f"no answer within {seconds:.0f} seconds"
    except InferenceError as exc:
        evidence = f"request failed: {exc.info.code}"
    except Exception as exc:  # Such as no network. It says nothing about the model.
        evidence = f"request failed: {type(exc).__name__}"
    else:
        if capability == "vision":
            # The last ones: before them it may repeat the question or think aloud.
            words = re.findall("|".join(COLOURS), response.content.lower())
            supported = words[-len(colours) :] == colours
            evidence = "it named the colours" if supported else "it did not see the test picture"
        elif capability == "tool_calling":
            call = next((c for c in response.tool_calls if c.name == "report_number"), None)
            supported = call is not None and str(call.arguments.get("number")) == "7"
            evidence = f"tool calls returned: {len(response.tool_calls)}"
        else:
            data = response.structured_output
            supported = isinstance(data, dict) and isinstance(data.get("number"), int)
            evidence = "valid JSON returned" if supported else "reply was not the asked JSON"
    now = datetime.now(UTC)
    return ProbeRecord(
        capability=capability,
        supported=supported,
        evidence=evidence,
        model_identity=model_identity(model),
        checked_at=now,
        expires_at=now + (VISION_LIFETIME if capability == "vision" else PROBE_LIFETIME),
    )

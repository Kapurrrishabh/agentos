"""Which hosted models a person has allowed as free, one by one and for a limited time.

Most model lists give no price, and none says whether an account has billing turned on. So a hosted
model is blocked until a person, who has looked at the provider's free plan, allows exactly that
model. An account being free proves nothing about its models: a model with a price stays blocked
whatever was allowed, and an allowed model that ever reports a cost is blocked again at once.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.database.models import AuditLog, ModelEligibility
from app.inference.schemas.capability import CostClassification
from app.inference.schemas.model import ModelProfileInfo

APPROVAL = "approval"  # Key in ``ModelEligibility.conditions_json``.
APPROVAL_DAYS = 30
HOSTED_PROVIDERS = ("groq", "gemini", "sambanova", "openrouter", "cloudflare", "nvidia_nim")
# Who may get a picture. Google may let people read what a free plan sends, so Gemini never does.
SEES_PICTURES = frozenset({"groq", "cloudflare"})
# Lists a price for every model, so a missing one is a reason not to use the model.
_LISTS_PRICES = frozenset({"openrouter"})


def _environment_key(provider_type: str) -> str:
    """Recognise the key that the environment gives for a provider, without storing it.

    A key kept in the Keychain ends the approvals when it is changed. One in the environment can
    change at any time, and then belongs to an account that nobody has looked at.
    """
    from app.credentials.registry import ProviderConnectionRegistry

    values = [
        os.environ.get(name, "")
        for field in ProviderConnectionRegistry().require(provider_type).credential_fields
        for name in (field.env_var, *field.fallback_env_vars)
    ]
    if not any(values):
        return ""
    text = "\0".join(["agentos", provider_type, *values])
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _ends(row: ModelEligibility) -> datetime | None:
    approval = (row.conditions_json or {}).get(APPROVAL)
    try:
        ends = datetime.fromisoformat(str(approval["expires_at"]))  # type: ignore[index]
        same_key = approval["environment_key"] == _environment_key(row.provider_type)  # type: ignore[index]
    except (KeyError, TypeError, ValueError):
        return None
    return ends if same_key and ends > datetime.now(UTC) else None


def approved_models(db: Session) -> dict[tuple[str, str], datetime]:
    """The models allowed now, by provider and model, with the time each approval ends."""
    found = {(row.provider_type, row.model_id): _ends(row) for row in db.query(ModelEligibility)}
    return {key: ends for key, ends in found.items() if ends is not None}


def senior_models(db: Session) -> dict[tuple[str, str], datetime]:
    """The allowed models that a person also trusts with the work of a senior agent."""
    marked = {
        (row.provider_type, row.model_id)
        for row in db.query(ModelEligibility)
        if ((row.conditions_json or {}).get(APPROVAL) or {}).get("senior")
    }
    return {key: ends for key, ends in approved_models(db).items() if key in marked}


def senior_names(db: Session) -> list[str]:
    """How they are called where a senior agent is named, such as ``gemini:gemini-2.5-pro``."""
    return sorted(":".join(key).lower() for key in senior_models(db))


class StaysHereError(RuntimeError):
    """Something that a hosted model on a free plan may not get. Another senior does the step."""


def may_see(provider_type: str, model_id: str) -> bool:
    """Cloudflare also passes requests on to others. Only what it runs itself begins with @cf/."""
    return provider_type in SEES_PICTURES and (
        provider_type != "cloudflare" or model_id.startswith("@cf/")
    )


def may_hear_of_photos(agent: str) -> bool:
    """Whether a senior agent may be told what stands in a photo of the person.

    By name, so that an agent that is added later has to be thought about first.
    """
    provider, _, model = agent.partition(":")
    return may_see(provider, model) if model else provider in {"codex", "copilot"}


def is_api_senior(agent: str) -> bool:
    return ":" in agent


def can_be_approved(info: ModelProfileInfo) -> bool:
    """Whether a person may allow ``info``. Never for a model with a price."""
    if info.execution_location != "hosted":
        return False
    return info.cost_classification == CostClassification.FREE_TIER_UNVERIFIED or (
        info.cost_classification == CostClassification.UNKNOWN
        and info.provider_type not in _LISTS_PRICES
    )


def effective_cost(info: ModelProfileInfo, approved: bool) -> CostClassification:
    if approved and can_be_approved(info):
        return CostClassification.FREE_TIER_VERIFIED
    return info.cost_classification


def approve_models(
    db: Session, models: Iterable[ModelProfileInfo], *, terms_url: str, senior: bool = False
) -> datetime:
    """Record what a person just confirmed at a terminal. Callers must have asked them.

    ``senior`` also lets them plan, review and change files. Allowing a model again keeps it.
    """
    now = datetime.now(UTC)
    ends = now + timedelta(days=APPROVAL_DAYS)
    for info in models:
        # An approved model looks like a free one, and may be approved again for longer.
        again = info.cost_classification == CostClassification.FREE_TIER_VERIFIED
        if not again and not can_be_approved(info):
            raise ValueError(f"{info.model_id} has a price or is not a hosted model")
        row = (
            db.query(ModelEligibility)
            .filter_by(provider_type=info.provider_type, model_id=info.model_id)
            .one_or_none()
        )
        if row is None:
            row = ModelEligibility(provider_type=info.provider_type, model_id=info.model_id)
            db.add(row)
        listed_free = info.cost_classification == CostClassification.FREE_TIER_UNVERIFIED
        price = "listed as free, conditions apply" if listed_free else "not published"
        earlier = (row.conditions_json or {}).get(APPROVAL)
        if again and isinstance(earlier, dict):
            price = str(earlier.get("price", price))
        was_senior = again and isinstance(earlier, dict) and bool(earlier.get("senior"))
        approval = {
            "classified_at": now.isoformat(),
            "expires_at": ends.isoformat(),
            "basis": "a person checked the free plan of this model",
            "price": price,
            "quota": "not published",
            "terms_url": terms_url,
            "environment_key": _environment_key(info.provider_type),
            "senior": senior or was_senior,
        }
        row.conditions_json = {**(row.conditions_json or {}), APPROVAL: approval}
        row.evidence_url = terms_url
        action = "senior_model_allowed" if senior else "free_model_allowed"
        _audit(db, info.provider_type, info.model_id, action)
    db.commit()
    return ends


def approve_search(db: Session, provider_type: str, *, terms_url: str) -> datetime:
    """Allow the web search of a provider on its free plan, under the same rules as a model."""
    info = ModelProfileInfo(provider_type=provider_type, model_id="search", display_name="search")
    return approve_models(db, [info], terms_url=terms_url)


def withdraw_approvals(
    db: Session, provider_type: str, model_id: str | None = None, *, reason: str = "asked for"
) -> list[str]:
    """End the approval of one model, or of all models of a provider. Returns their names."""
    query = db.query(ModelEligibility).filter_by(provider_type=provider_type)
    if model_id is not None:
        query = query.filter_by(model_id=model_id)
    ended = []
    for row in query:
        if APPROVAL not in (row.conditions_json or {}):
            continue
        row.conditions_json = {k: v for k, v in row.conditions_json.items() if k != APPROVAL}
        _audit(db, provider_type, row.model_id, "free_model_withdrawn", reason)
        ended.append(row.model_id)
    db.commit()
    return ended


def _audit(db: Session, provider: str, model: str, action: str, reason: str = "") -> None:
    db.add(
        AuditLog(
            actor_type="human_cli" if action.endswith("_allowed") else "system",
            action=action,
            resource_type="inference_model",
            resource_id=provider,
            result="success",
            metadata_json={"model_id": model, "reason": reason},
        )
    )

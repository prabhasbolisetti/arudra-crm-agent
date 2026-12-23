
import asyncio
import logging
from datetime import datetime, timezone

from app.db.supabase_client import get_supabase


logger = logging.getLogger(__name__)


async def _run(operation):
    """Run synchronous Supabase operations outside the event loop."""
    return await asyncio.to_thread(operation)


def _get_profile_value(profile: dict, key: str):
    """Return a non-empty profile value or None."""

    value = profile.get(key)

    if value is None or value == "" or value == []:
        return None

    return value


async def save_lead_from_agent(
    customer_id: str,
    conversation_id: str,
    agent_result: dict,
) -> dict:
    """
    Create or update the customer's active lead.

    Existing converted/lost leads are not modified.
    Existing non-empty product and budget values are preserved
    when the agent does not provide new values.
    """

    profile = agent_result.get("customer_profile") or {}

    score = int(agent_result.get("lead_score") or 0)
    score = max(0, min(score, 100))

    model = _get_profile_value(profile, "model")
    brand = _get_profile_value(profile, "brand")

    budget_max = _get_profile_value(
        profile,
        "budget_max_inr",
    )

    budget_min = _get_profile_value(
        profile,
        "budget_min_inr",
    )

    budget = budget_max if budget_max is not None else budget_min

    now = datetime.now(timezone.utc).isoformat()

    def operation():
        client = get_supabase()

        # Find the customer's latest active lead.
        existing_result = (
            client.table("leads")
            .select("*")
            .eq("customer_id", customer_id)
            .not_.in_("status", ["converted", "lost"])
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )

        existing = (
            existing_result.data[0]
            if existing_result.data
            else None
        )

        payload = {
            "customer_id": customer_id,
            "source": "whatsapp",
            "intent_score": score,
            "last_message_at": now,
        }

        # Do not erase stored product details with empty AI values.
        if brand is not None:
            payload["interested_product"] = brand

        if model is not None:
            payload["product_model"] = model

        if budget is not None:
            payload["budget"] = budget

        if existing:
            # One message ("ok", "bye") must not erase the interest the
            # customer already showed, so keep the highest score.
            payload["intent_score"] = max(
                score,
                int(existing.get("intent_score") or 0),
            )

            # Staff own the status, except moving a new lead forward.
            payload["status"] = existing["status"]

            if existing["status"] == "new" and payload["intent_score"] >= 30:
                payload["status"] = "interested"

            result = (
                client.table("leads")
                .update(payload)
                .eq("id", existing["id"])
                .execute()
            )

        else:
            payload["status"] = (
                "interested" if score >= 30 else "new"
            )

            result = (
                client.table("leads")
                .insert(payload)
                .execute()
            )

        if not result.data:
            raise RuntimeError(
                "Lead could not be saved"
            )

        lead = result.data[0]

        # Tells the caller to send new-lead notifications.
        lead["is_new_lead"] = existing is None

        # Associate the lead with this conversation.
        conversation_result = (
            client.table("conversations")
            .update({
                "lead_id": lead["id"],
            })
            .eq("id", conversation_id)
            .execute()
        )

        logger.info(
            "Lead saved | customer_suffix=%s | "
            "lead_id=%s | message_score=%s | lead_score=%s",
            customer_id[-4:],
            lead["id"],
            score,
            lead.get("intent_score"),
        )

        return lead

    return await _run(operation)

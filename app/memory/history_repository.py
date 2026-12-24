
import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.db.supabase_client import get_supabase
from app.services.whatsapp_service import normalize_phone_number


logger = logging.getLogger(__name__)


async def _run(operation):
    """Run synchronous Supabase operations outside the event loop."""
    return await asyncio.to_thread(operation)


async def get_or_create_customer(
    phone: str,
    profile_name: str | None = None,
) -> dict:
    """Find an existing customer or create one using their WhatsApp number.

    The WhatsApp profile name is stored when Meta sends it.
    """
    phone = normalize_phone_number(phone)

    if not phone:
        raise ValueError("Customer phone number is required")

    customer_data = {"phone_e164": f"+{phone}"}

    name = (profile_name or "").strip()[:100]
    if name:
        customer_data["whatsapp_profile_name"] = name

    def operation():
        client = get_supabase()

        result = (
            client.table("customers")
            .upsert(
                customer_data,
                on_conflict="phone_e164",
            )
            .execute()
        )

        if not result.data:
            raise RuntimeError(
                "Could not create or retrieve customer"
            )

        return result.data[0]

    return await _run(operation)


async def update_customer_name(customer_id: str, name: str) -> None:
    """Save the name the customer gave in the chat."""

    def operation():
        (
            get_supabase()
            .table("customers")
            .update({"name": name[:100]})
            .eq("id", customer_id)
            .execute()
        )

    await _run(operation)


OFFERS_FIELDS = "offers_opt_in, offers_asked_at, offers_opt_in_at"


async def get_customer_offers(customer_id: str) -> dict | None:
    """The customer's offers consent fields (see offers_consent)."""

    def operation():
        result = (
            get_supabase()
            .table("customers")
            .select(OFFERS_FIELDS)
            .eq("id", customer_id)
            .limit(1)
            .execute()
        )
        return result.data[0] if result.data else None

    return await _run(operation)


async def mark_offers_asked(customer_id: str) -> None:
    def operation():
        (
            get_supabase()
            .table("customers")
            .update({"offers_asked_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", customer_id)
            .execute()
        )

    await _run(operation)


async def set_offers_opt_in(customer_id: str, opted_in: bool) -> None:
    """Save the customer's answer: True = wants offers, False = no / STOP."""

    def operation():
        (
            get_supabase()
            .table("customers")
            .update({
                "offers_opt_in": opted_in,
                "offers_opt_in_at": datetime.now(timezone.utc).isoformat(),
            })
            .eq("id", customer_id)
            .execute()
        )

    await _run(operation)


def _to_utc_text(value) -> str:
    """Format a datetime or ISO string as UTC text for filters."""

    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    return (
        value.astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


async def get_or_create_conversation(customer_id: str) -> dict:
    """Retrieve the latest open WhatsApp conversation or create one."""

    def operation():
        client = get_supabase()

        existing = (
            client.table("conversations")
            .select("*")
            .eq("customer_id", customer_id)
            .eq("channel", "whatsapp")
            .eq("status", "open")
            .order("last_message_at", desc=True)
            .limit(1)
            .execute()
        )

        if existing.data:
            return existing.data[0]

        created = (
            client.table("conversations")
            .insert({
                "customer_id": customer_id,
                "channel": "whatsapp",
                "status": "open",
            })
            .execute()
        )

        if not created.data:
            raise RuntimeError("Could not create conversation")

        return created.data[0]

    return await _run(operation)


async def get_conversation_history(
    conversation_id: str,
    limit: int = 24,
    exclude_provider_message_id: str | None = None,
    before=None,
) -> list[dict]:
    """
    Load recent conversation messages chronologically.

    Optionally excludes the current incoming message because the sales
    agent receives that message separately as its current user input.
    """

    def operation():
        client = get_supabase()

        query = (
            client.table("messages")
            .select(
                "direction, body, created_at, provider_message_id"
            )
            .eq("conversation_id", conversation_id)
        )

        if exclude_provider_message_id:
            query = query.neq(
                "provider_message_id",
                exclude_provider_message_id,
            )

        if before:
            query = query.lt("created_at", _to_utc_text(before))

        result = (
            query
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )

        rows = list(reversed(result.data or []))

        history = []

        for row in rows:
            body = row.get("body")

            if not body:
                continue

            role = (
                "user"
                if row.get("direction") == "inbound"
                else "assistant"
            )

            history.append({
                "role": role,
                "content": body,
            })

        return history

    return await _run(operation)


async def get_inbound_messages(
    conversation_id: str,
    after,
    limit: int = 10,
) -> list[dict]:
    """
    Return the newest inbound messages created after a time,
    oldest first.
    """

    def operation():
        client = get_supabase()

        result = (
            client.table("messages")
            .select(
                "id, body, provider_message_id, created_at, "
                "button_id:metadata->>button_id"
            )
            .eq("conversation_id", conversation_id)
            .eq("direction", "inbound")
            .gt("created_at", _to_utc_text(after))
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )

        return list(reversed(result.data or []))

    return await _run(operation)


async def get_latest_outbound_message(
    conversation_id: str,
) -> dict | None:
    """Return the most recent outbound message of a conversation."""

    def operation():
        client = get_supabase()

        result = (
            client.table("messages")
            .select("created_at, metadata")
            .eq("conversation_id", conversation_id)
            .eq("direction", "outbound")
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )

        return result.data[0] if result.data else None

    return await _run(operation)


async def get_conversation_state(conversation_id: str) -> dict | None:
    """
    Restore the customer state saved with the latest agent reply.

    The webhook stores the complete agent result in the metadata of
    every outbound message, including the full customer profile.
    """

    def operation():
        client = get_supabase()

        result = (
            client.table("messages")
            .select("metadata")
            .eq("conversation_id", conversation_id)
            .eq("sender_type", "agent")
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )

        if not result.data:
            return None

        metadata = result.data[0].get("metadata") or {}
        agent_result = metadata.get("agent_response") or {}

        if not agent_result:
            return None

        return {
            "profile": agent_result.get("customer_profile") or {},
            "latest_intent": agent_result.get("intent"),
            "next_best_action": agent_result.get("next_best_action"),
        }

    return await _run(operation)


async def get_latest_lead_profile(customer_id: str) -> dict:
    """
    Restore product preferences saved in the customer's latest lead.

    The current leads schema stores brand, model and budget, but not
    the complete AI customer profile.
    """

    def operation():
        client = get_supabase()

        result = (
            client.table("leads")
            .select(
                "interested_product, product_model, budget, intent_score"
            )
            .eq("customer_id", customer_id)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )

        if not result.data:
            return {}

        lead = result.data[0]
        profile = {}

        if lead.get("interested_product"):
            profile["brand"] = lead["interested_product"]

        if lead.get("product_model"):
            profile["model"] = lead["product_model"]

        if lead.get("budget") is not None:
            profile["budget_max_inr"] = lead["budget"]

        return profile

    return await _run(operation)


async def save_message(
    conversation_id: str,
    customer_id: str,
    direction: str,
    sender_type: str,
    body: str,
    provider_message_id: str | None = None,
    message_type: str = "text",
    delivery_status: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict:
    """
    Persist a WhatsApp message.

    The unique provider message ID constraint prevents duplicate
    records, including concurrent webhook deliveries.

    Returns the database record with a local-only `_inserted` flag.
    """

    if direction not in {"inbound", "outbound"}:
        raise ValueError("Invalid message direction")

    if not body or not body.strip():
        raise ValueError("Message body cannot be empty")

    payload = {
        "conversation_id": conversation_id,
        "customer_id": customer_id,
        "direction": direction,
        "sender_type": sender_type,
        "message_type": message_type,
        "body": body.strip(),
        "provider_message_id": provider_message_id,
        "delivery_status": delivery_status,
        "metadata": metadata or {},
    }

    def operation():
        client = get_supabase()

        if provider_message_id:
            result = (
                client.table("messages")
                .upsert(
                    payload,
                    on_conflict="provider_message_id",
                    ignore_duplicates=True,
                )
                .execute()
            )

            if result.data:
                record = dict(result.data[0])
                record["_inserted"] = True
                return record

            # Existing provider ID: return the original record.
            existing = (
                client.table("messages")
                .select("*")
                .eq("provider_message_id", provider_message_id)
                .limit(1)
                .execute()
            )

            if existing.data:
                record = dict(existing.data[0])
                record["_inserted"] = False
                return record

            raise RuntimeError(
                "Message persistence failed: existing record not found"
            )

        # No provider ID: insert without deduplication.
        result = (
            client.table("messages")
            .insert(payload)
            .execute()
        )

        if not result.data:
            raise RuntimeError("Message persistence failed")

        record = dict(result.data[0])
        record["_inserted"] = True
        return record

    return await _run(operation)


async def update_conversation_timestamp(
    conversation_id: str,
) -> None:
    """Update the last activity timestamp of a conversation."""

    def operation():
        client = get_supabase()

        return (
            client.table("conversations")
            .update({
                "last_message_at": datetime.now(
                    timezone.utc
                ).isoformat()
            })
            .eq("id", conversation_id)
            .execute()
        )

    await _run(operation)


async def update_message_delivery_status(
    provider_message_id: str,
    delivery_status: str,
) -> None:
    """Update the delivery status of an outgoing WhatsApp message."""

    allowed = {"sent", "delivered", "read", "failed"}

    if delivery_status not in allowed:
        logger.warning(
            "Ignoring unknown WhatsApp delivery status: %s",
            delivery_status,
        )
        return

    if not provider_message_id:
        logger.warning(
            "Cannot update delivery status without provider message ID"
        )
        return

    def operation():
        client = get_supabase()

        return (
            client.table("messages")
            .update({"delivery_status": delivery_status})
            .eq("provider_message_id", provider_message_id)
            .execute()
        )

    await _run(operation)

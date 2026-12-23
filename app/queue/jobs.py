
"""
Background processing of incoming WhatsApp messages.

The webhook saves each message in Supabase and queues one job per
message. A job locks the conversation, collects every inbound message
not answered yet, and sends one reply. This gives:

- Order: one conversation is processed by one job at a time.
- No duplicate replies: each reply records the newest inbound message
  it answered (the watermark) in Redis and Supabase.
- Retries: Gemini and temporary WhatsApp failures are retried before
  the customer gets the fallback message.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
from arq import Retry
from arq.connections import ArqRedis
from redis.exceptions import LockError

from app.agent.sales_agent import handle_message, is_greeting
from app.chains.intent_chain import _is_rate_limit
from app.config import settings
from app.memory.conversation_manager import (
    clear_conversation,
    load_persisted_context,
)
from app.memory.history_repository import (
    get_conversation_history,
    get_conversation_state,
    get_inbound_messages,
    get_latest_outbound_message,
    save_message,
    update_conversation_timestamp,
    update_customer_name,
)
from app.services.email_notifications import notify_new_lead
from app.services.lead_service import save_lead_from_agent
from app.services.whatsapp_service import (
    send_typing_indicator,
    send_whatsapp_message,
)


logger = logging.getLogger(__name__)


JOB_NAME = "process_conversation"

FALLBACK_REPLY = (
    "Kshaminchandi, mee message receive ayyindi. "
    "Konchem sepatlo malli try cheyyandi."
)

MAX_MESSAGE_LENGTH = 2000

# Messages answered together in one reply.
MAX_BATCH_MESSAGES = 10

# Older unanswered messages are not answered automatically.
# WhatsApp also allows free-form replies only within 24 hours.
MAX_MESSAGE_AGE = timedelta(hours=24)

# Seconds a job waits for a conversation that is being processed.
LOCK_WAIT_SECONDS = 10

# The webhook shows blue ticks as soon as a message arrives. A fast
# reply arrives without "typing..."; once a reply takes longer than
# settings.TYPING_DELAY_SECONDS, "typing..." is shown. WhatsApp hides
# it after about 25 seconds, so it is shown again this often.
TYPING_REFRESH_SECONDS = 20.0

# Before sending the reply, wait at most this long for a typing
# request in flight to finish, so it never arrives after the reply.
TYPING_WAIT_SECONDS = 1.0

# Rounds one job processes before releasing the lock.
MAX_ROUNDS = 3

WATERMARK_TTL_SECONDS = 7 * 24 * 3600

# Wait before retrying after a Gemini rate-limit (quota per minute).
RATE_LIMIT_RETRY_SECONDS = 20


def _lock_key(conversation_id: str) -> str:
    return f"arudra:lock:conversation:{conversation_id}"


def _watermark_key(conversation_id: str) -> str:
    return f"arudra:watermark:{conversation_id}"


def _parse_time(value) -> datetime | None:
    if not value:
        return None

    if isinstance(value, bytes):
        value = value.decode()

    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed


def _retry_delay(job_try: int) -> int:
    # First retry almost at once, later ones wait longer.
    return min(1 + (job_try - 1) * 5, 30)


# --------------------------------------------------
# PRODUCER: called by the webhook
# --------------------------------------------------

async def enqueue_conversation_job(
    redis: ArqRedis,
    conversation_id: str,
    customer_id: str,
    phone: str,
    message_id: str,
    received_at: float | None = None,
):
    """
    Queue processing for one incoming message.

    The WhatsApp message ID is the job ID, so a repeated webhook
    delivery does not queue a second job. Returns None in that case.

    received_at (time.monotonic() when the webhook arrived): the wait
    for quick follow-up messages counts from arrival, so time spent
    saving the message is not added on top of it.
    """

    defer = settings.QUEUE_DEBOUNCE_SECONDS

    if received_at is not None:
        defer = max(defer - (time.monotonic() - received_at), 0)

    return await redis.enqueue_job(
        JOB_NAME,
        conversation_id,
        customer_id,
        phone,
        _job_id=f"msg:{message_id}",
        _defer_by=defer,
    )


# --------------------------------------------------
# CONSUMER: executed by the ARQ worker
# --------------------------------------------------

async def _get_watermark(
    redis: ArqRedis,
    conversation_id: str,
) -> datetime | None:
    """Return the time of the newest inbound message already answered."""

    candidates = []

    try:
        candidates.append(
            _parse_time(await redis.get(_watermark_key(conversation_id)))
        )
    except Exception:
        logger.exception("Could not read watermark from Redis")

    latest = await get_latest_outbound_message(conversation_id)

    if latest:
        metadata = latest.get("metadata") or {}

        # Replies created by this queue store the watermark.
        # Older replies and manual replies use their own send time.
        candidates.append(
            _parse_time(metadata.get("reply_to_until"))
            or _parse_time(latest.get("created_at"))
        )

    candidates = [value for value in candidates if value]

    return max(candidates) if candidates else None


async def _get_pending_messages(
    redis: ArqRedis,
    conversation_id: str,
) -> list[dict]:
    watermark = await _get_watermark(redis, conversation_id)
    since = datetime.now(timezone.utc) - MAX_MESSAGE_AGE

    after = max(watermark, since) if watermark else since

    return await get_inbound_messages(
        conversation_id,
        after=after,
        limit=MAX_BATCH_MESSAGES,
    )


async def _load_state(conversation_id: str) -> dict | Exception | None:
    """Saved customer profile, or the error (raised later, inside the retry handling)."""

    try:
        return await get_conversation_state(conversation_id)
    except Exception as exc:
        return exc


def _combine_messages(messages: list[dict]) -> str:
    text = "\n".join(
        (item.get("body") or "").strip()
        for item in messages
        if (item.get("body") or "").strip()
    )

    # Keep the newest text if the combined message is too long.
    return text[-MAX_MESSAGE_LENGTH:].strip()


async def _generate_reply(
    conversation_id: str,
    phone: str,
    text: str,
    first_pending_at: str,
    job_try: int,
    state: dict | Exception | None = None,
) -> tuple[str, str, dict]:
    """Return reply, sender type and metadata. Raises Retry to retry."""

    try:
        if not text:
            raise ValueError("Pending messages have no text")

        # Loaded alongside the pending messages; a failed load is
        # raised here so the job is retried like any other failure.
        if isinstance(state, Exception):
            raise state

        history = None

        if settings.CHAT_HISTORY_MESSAGES:
            history = await get_conversation_history(
                conversation_id,
                limit=settings.CHAT_HISTORY_MESSAGES,
                before=first_pending_at,
            )

        # Supabase is the source of truth. Start from a clean state so
        # another worker's old in-memory data is never used.
        clear_conversation(phone)
        load_persisted_context(
            session_id=phone,
            state=state,
            history=history,
        )

        result = await handle_message(session_id=phone, message=text)

        reply = result.get("reply") if isinstance(result, dict) else None

        if not isinstance(reply, str) or not reply.strip():
            raise RuntimeError("Sales agent returned an empty reply")

        return reply.strip(), "agent", {"agent_response": result}

    except ValueError:
        # Invalid input will not succeed on retry.
        logger.exception("Message cannot be processed")

    except Exception as exc:
        if job_try < settings.QUEUE_MAX_TRIES:
            # Gemini quota is per minute: retrying sooner fails again.
            delay = (
                RATE_LIMIT_RETRY_SECONDS
                if _is_rate_limit(exc)
                else _retry_delay(job_try)
            )
            logger.warning(
                "AI reply failed, retrying in %ss | try=%s",
                delay,
                job_try,
                exc_info=True,
            )
            raise Retry(defer=delay)

        logger.exception("AI reply failed on the final try")

    return FALLBACK_REPLY, "system", {}


async def _send_reply(phone: str, reply: str, job_try: int) -> dict:
    """Send a WhatsApp reply. Retries temporary failures."""

    try:
        return await send_whatsapp_message(recipient=phone, message=reply)

    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        temporary = status == 429 or status >= 500

        if temporary and job_try < settings.QUEUE_MAX_TRIES:
            logger.warning("WhatsApp send failed (%s), retrying", status)
            raise Retry(defer=_retry_delay(job_try))

        raise

    except httpx.TransportError:
        if job_try < settings.QUEUE_MAX_TRIES:
            logger.warning("WhatsApp unreachable, retrying", exc_info=True)
            raise Retry(defer=_retry_delay(job_try))

        raise


async def _keep_typing(
    message_id: str | None,
    received_at: datetime,
    stop: asyncio.Event,
    first_after: float | None = None,
) -> None:
    """
    Show "typing..." only while a reply is slow to prepare. Best effort.

    First shown settings.TYPING_DELAY_SECONDS after the message arrived
    (right away if the queue was busy), then refreshed until the reply.
    It is never sent after stop is set.
    """

    if first_after is None:
        first_after = settings.TYPING_DELAY_SECONDS

    show_at = received_at + timedelta(seconds=first_after)

    try:
        while True:
            wait = (show_at - datetime.now(timezone.utc)).total_seconds()

            try:
                await asyncio.wait_for(stop.wait(), timeout=max(wait, 0))
                return
            except asyncio.TimeoutError:
                pass

            await send_typing_indicator(message_id)
            show_at = datetime.now(timezone.utc) + timedelta(
                seconds=TYPING_REFRESH_SECONDS
            )

    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("Typing indicator failed")


async def _stop_typing(task: asyncio.Task, stop: asyncio.Event) -> None:
    stop.set()

    # A typing request already in flight must finish before the reply,
    # or WhatsApp may show typing again after the reply.
    if not task.done():
        await asyncio.wait({task}, timeout=TYPING_WAIT_SECONDS)
        task.cancel()


async def _reply_to_messages(
    redis: ArqRedis,
    conversation_id: str,
    customer_id: str,
    phone: str,
    pending: list[dict],
    job_try: int,
    state: dict | None = None,
) -> None:
    newest = pending[-1]

    # The webhook already showed "typing..." with the blue ticks (except
    # for a greeting, answered instantly). Here it is only kept alive for
    # slow replies, and never sent after the reply.
    webhook_showed_typing = not is_greeting(newest.get("body") or "")
    stop_typing = asyncio.Event()
    typing = asyncio.create_task(
        _keep_typing(
            newest.get("provider_message_id"),
            _parse_time(newest.get("created_at")) or datetime.now(timezone.utc),
            stop_typing,
            first_after=(
                TYPING_REFRESH_SECONDS
                if webhook_showed_typing
                else settings.TYPING_DELAY_SECONDS
            ),
        )
    )

    try:
        reply, sender_type, metadata = await _generate_reply(
            conversation_id=conversation_id,
            phone=phone,
            text=_combine_messages(pending),
            first_pending_at=pending[0]["created_at"],
            job_try=job_try,
            state=state,
        )
    except BaseException:
        stop_typing.set()
        typing.cancel()
        raise

    await _stop_typing(typing, stop_typing)

    response = await _send_reply(phone, reply, job_try)

    # The reply has been sent. Nothing below may send it again,
    # so failures are logged, not retried.
    reply_to_until = newest["created_at"]

    try:
        await redis.set(
            _watermark_key(conversation_id),
            reply_to_until,
            ex=WATERMARK_TTL_SECONDS,
        )
    except Exception:
        logger.exception("Could not save watermark in Redis")

    sent = response.get("messages") or []
    outgoing_id = sent[0].get("id") if sent else None

    metadata.update({
        "reply_to_ids": [
            item.get("provider_message_id") for item in pending
        ],
        "reply_to_until": reply_to_until,
    })

    try:
        await save_message(
            conversation_id=conversation_id,
            customer_id=customer_id,
            direction="outbound",
            sender_type=sender_type,
            body=reply,
            provider_message_id=outgoing_id,
            message_type="text",
            delivery_status="sent",
            metadata=metadata,
        )
    except Exception:
        logger.exception("Reply sent but not saved")

    if sender_type == "agent":
        lead = None

        try:
            lead = await save_lead_from_agent(
                customer_id=customer_id,
                conversation_id=conversation_id,
                agent_result=metadata["agent_response"],
            )
        except Exception:
            logger.exception("Reply sent but lead not saved")

        # Email alerts never affect the reply or the lead.
        if lead and lead.get("is_new_lead"):
            try:
                await notify_new_lead(redis, lead)
            except Exception:
                logger.exception("New-lead notification failed")

        name = metadata["agent_response"].get("customer_name_update")

        if name:
            try:
                await update_customer_name(customer_id, name)
            except Exception:
                logger.exception("Reply sent but customer name not saved")

    try:
        await update_conversation_timestamp(conversation_id)
    except Exception:
        logger.exception("Conversation timestamp not updated")

    logger.info(
        "Reply sent | conversation=%s | messages=%s | sender=%s | outgoing_id=%s",
        conversation_id,
        len(pending),
        sender_type,
        outgoing_id,
    )


async def process_conversation(
    ctx: dict,
    conversation_id: str,
    customer_id: str,
    phone: str,
) -> dict:
    """ARQ job: answer every unanswered message of one conversation."""

    redis: ArqRedis = ctx["redis"]
    job_try = ctx.get("job_try") or 1

    lock = redis.lock(
        _lock_key(conversation_id),
        timeout=settings.WORKER_JOB_TIMEOUT + 60,
        blocking_timeout=LOCK_WAIT_SECONDS,
    )

    if not await lock.acquire():
        # Another job is answering this conversation. Its final
        # check usually covers this message; retry to make sure.
        raise Retry(defer=_retry_delay(job_try))

    answered = 0

    try:
        for _ in range(MAX_ROUNDS):
            # The saved customer profile is loaded at the same time.
            pending, state = await asyncio.gather(
                _get_pending_messages(redis, conversation_id),
                _load_state(conversation_id),
            )

            if not pending:
                break

            await _reply_to_messages(
                redis=redis,
                conversation_id=conversation_id,
                customer_id=customer_id,
                phone=phone,
                pending=pending,
                job_try=job_try,
                state=state,
            )

            answered += len(pending)

    finally:
        clear_conversation(phone)

        try:
            await lock.release()
        except LockError:
            logger.warning("Conversation lock expired before release")

    return {"answered_messages": answered}

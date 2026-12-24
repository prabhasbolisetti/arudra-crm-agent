
import asyncio
import hashlib
import hmac
import json
import logging
import time

from typing import Any

from arq.connections import ArqRedis
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import settings
from app.memory.history_repository import (
    get_or_create_customer,
    get_or_create_conversation,
    save_message,
    update_conversation_timestamp,
)
from app.queue.jobs import enqueue_conversation_job
from app.agent.sales_agent import is_greeting
from app.services.whatsapp_service import (
    normalize_phone_number,
    send_read_receipt,
    send_typing_indicator,
)


# --------------------------------------------------
# LOGGING CONFIGURATION
# --------------------------------------------------

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Ensure this module's logs appear in the terminal.
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)s | WHATSAPP | %(message)s"
        )
    )
    logger.addHandler(handler)

logger.propagate = False


# --------------------------------------------------
# ROUTER
# --------------------------------------------------

router = APIRouter(
    prefix="/api/v1/whatsapp",
    tags=["WhatsApp Integration"],
)


# --------------------------------------------------
# WEBHOOK SIGNATURE VERIFICATION
# --------------------------------------------------

def verify_webhook_signature(
    raw_body: bytes,
    signature: str | None,
) -> bool:

    if not signature:
        logger.error("Webhook signature header is missing")
        return False

    signature = signature.strip()

    if not signature.startswith("sha256="):
        logger.error("Invalid webhook signature prefix")
        return False

    provided_hash = signature[len("sha256="):]

    if len(provided_hash) != 64:
        logger.error(
            "Invalid webhook signature length: %s",
            len(provided_hash),
        )
        return False

    app_secret = settings.WHATSAPP_APP_SECRET.get_secret_value()

    expected_hash = hmac.new(
        app_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()

    is_valid = hmac.compare_digest(
        expected_hash,
        provided_hash.lower(),
    )

    if is_valid:
        logger.info("Webhook signature verified successfully")
    else:
        logger.error(
            "Webhook signature mismatch | body_bytes=%s",
            len(raw_body),
        )

    return is_valid


# --------------------------------------------------
# BLUE TICKS, AS SOON AS A MESSAGE ARRIVES
# --------------------------------------------------

# Running background requests, kept so they are not garbage collected.
_read_tasks: set[asyncio.Task] = set()


async def _mark_read(message_id: str, typing: bool) -> None:
    try:
        if typing:
            # One request: blue ticks and "typing..." together.
            await send_typing_indicator(message_id)
        else:
            await send_read_receipt(message_id)
    except Exception:
        logger.exception("Read receipt request failed")


def show_read(message_id: str, typing: bool = True) -> None:
    """
    Blue ticks, followed straight away by "typing..." while the reply
    is prepared. A plain greeting is answered instantly, so it gets only
    the blue ticks.

    Runs in the background, so saving and queueing the message
    (and the reply to Meta) never wait for it.
    """
    task = asyncio.create_task(_mark_read(message_id, typing))
    _read_tasks.add(task)
    task.add_done_callback(_read_tasks.discard)


# --------------------------------------------------
# SAVE AND QUEUE INCOMING WHATSAPP MESSAGE
# --------------------------------------------------

# Customer and conversation IDs per phone, so follow-up messages skip
# two database lookups. Conversations are never closed by the app.
IDS_CACHE_SECONDS = 3600


async def _customer_and_conversation(
    redis: ArqRedis,
    sender: str,
    phone: str,
    profile_name: str | None,
) -> tuple[dict, dict]:
    cache_key = f"arudra:ids:{phone}"

    try:
        cached = await redis.get(cache_key)
    except Exception:
        cached = None

    if cached:
        customer_id, conversation_id = cached.decode().split(":", 1)
        return {"id": customer_id}, {"id": conversation_id}

    # Prevent two simultaneous first messages from creating
    # two customers or two open conversations.
    async with redis.lock(
        f"arudra:lock:customer:{phone}",
        timeout=30,
        blocking_timeout=15,
    ):
        customer = await get_or_create_customer(sender, profile_name)
        conversation = await get_or_create_conversation(customer["id"])

    try:
        await redis.set(
            cache_key,
            f"{customer['id']}:{conversation['id']}",
            ex=IDS_CACHE_SECONDS,
        )
    except Exception:
        logger.warning("Could not cache customer IDs", exc_info=True)

    return customer, conversation


def message_text_and_button(
    message: dict[str, Any],
) -> tuple[str | None, str | None]:
    """
    The text of a supported message, and the button id for a button tap.

    text                      -> (body, None)
    interactive button_reply  -> (button title, button id)   reply buttons
    button                    -> (button text, payload)      template buttons
    other types               -> (None, None)                not supported
    """

    message_type = message.get("type")

    if message_type == "text":
        return ((message.get("text") or {}).get("body") or "").strip(), None

    if message_type == "interactive":
        reply = (message.get("interactive") or {}).get("button_reply") or {}
        if reply.get("id"):
            return (reply.get("title") or reply["id"]).strip(), reply["id"]

    if message_type == "button":
        button = message.get("button") or {}
        if button.get("payload") or button.get("text"):
            text = (button.get("text") or button.get("payload")).strip()
            return text, button.get("payload") or text

    return None, None


async def save_and_enqueue_message(
    redis: ArqRedis,
    message: dict[str, Any],
    profile_name: str | None = None,
    received_at: float | None = None,
) -> bool:
    """
    Save an incoming text message and queue its AI reply.

    Returns False when the message is skipped. Raises when saving or
    queueing fails, so the webhook can ask Meta to resend it.
    """

    sender = message.get("from")
    message_id = message.get("id")
    message_type = message.get("type")

    if not sender or not message_id:
        logger.error("Sender or message ID missing")
        return False

    customer_text, button_id = message_text_and_button(message)

    if customer_text is None:
        logger.warning("Unsupported WhatsApp message type: %s", message_type)
        return False

    if not customer_text:
        logger.warning("Incoming customer message is empty")
        return False

    # The customer sees blue ticks and "typing..." straight away.
    show_read(message_id, typing=not is_greeting(customer_text))

    # Prevent two simultaneous first messages from creating
    # two customers or two open conversations.
    phone = normalize_phone_number(sender)

    customer, conversation = await _customer_and_conversation(
        redis, sender, phone, profile_name
    )

    # The unique provider message ID makes repeated deliveries safe.
    await save_message(
        conversation_id=conversation["id"],
        customer_id=customer["id"],
        direction="inbound",
        sender_type="customer",
        body=customer_text,
        provider_message_id=message_id,
        message_type="interactive" if button_id else "text",
        delivery_status="received",
        metadata=(
            {"whatsapp_message": message, "button_id": button_id}
            if button_id
            else {"whatsapp_message": message}
        ),
    )

    job = await enqueue_conversation_job(
        redis,
        conversation_id=conversation["id"],
        customer_id=customer["id"],
        phone=sender,
        message_id=message_id,
        received_at=received_at,
    )

    # Only used for sorting in the dashboard, so it never holds up
    # the reply and a failure does not make Meta resend the message.
    try:
        await update_conversation_timestamp(conversation["id"])
    except Exception:
        logger.exception("Conversation timestamp not updated")

    logger.info(
        "Message queued | id=%s | new_job=%s",
        message_id,
        job is not None,
    )

    return True


# --------------------------------------------------
# META WEBHOOK VERIFICATION - GET
# --------------------------------------------------

@router.get("/webhook")
async def verify_whatsapp_webhook(request: Request):

    logger.info("META WEBHOOK GET VERIFICATION REQUEST RECEIVED")

    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")

    expected_token = (
        settings.WHATSAPP_VERIFY_TOKEN.get_secret_value()
    )

    if (
        mode == "subscribe"
        and token
        and challenge
        and hmac.compare_digest(token, expected_token)
    ):

        logger.info("META WEBHOOK GET VERIFICATION SUCCESSFUL")

        return PlainTextResponse(
            challenge,
            status_code=200,
        )

    logger.error("META WEBHOOK GET VERIFICATION FAILED")

    return PlainTextResponse(
        "Verification failed",
        status_code=403,
    )


# --------------------------------------------------
# RECEIVE WHATSAPP WEBHOOK - POST
# --------------------------------------------------

@router.post("/webhook")
async def receive_whatsapp_webhook(request: Request):

    received_at = time.monotonic()

    logger.info("")
    logger.info("========================================")
    logger.info("META WHATSAPP POST REQUEST RECEIVED")
    logger.info("========================================")

    # ------------------------------------------
    # STEP 1: READ REQUEST
    # ------------------------------------------

    try:
        raw_body = await request.body()

    except Exception:
        logger.exception("Failed to read webhook request body")

        return JSONResponse(
            status_code=400,
            content={"error": "Unable to read request body"},
        )

    signature = request.headers.get("X-Hub-Signature-256")

    logger.info(
        "Request body received | bytes=%s | signature_present=%s",
        len(raw_body),
        bool(signature),
    )

    # ------------------------------------------
    # STEP 2: VERIFY SIGNATURE
    # ------------------------------------------

    if not verify_webhook_signature(raw_body, signature):

        logger.error("Webhook rejected due to invalid signature")

        return JSONResponse(
            status_code=401,
            content={"error": "Invalid webhook signature"},
        )

    logger.info("Webhook authentication successful")

    # ------------------------------------------
    # STEP 3: PARSE JSON
    # ------------------------------------------

    try:
        payload = json.loads(raw_body)

    except (json.JSONDecodeError, UnicodeDecodeError):

        logger.exception("Invalid JSON in webhook request")

        return JSONResponse(
            status_code=400,
            content={"error": "Invalid JSON payload"},
        )

    if not isinstance(payload, dict):
        logger.error("Webhook payload is not a JSON object")

        return JSONResponse(
            status_code=400,
            content={"error": "Invalid webhook payload"},
        )

    # ------------------------------------------
    # STEP 4: VALIDATE WEBHOOK OBJECT
    # ------------------------------------------

    webhook_object = payload.get("object")

    logger.info("Webhook object received: %s", webhook_object)

    if webhook_object != "whatsapp_business_account":

        logger.warning(
            "Ignoring unrelated webhook object: %s",
            webhook_object,
        )

        return {
            "status": "ignored",
        }

    entries = payload.get("entry", [])

    if not isinstance(entries, list):
        logger.error("Webhook entry field is not a list")

        return JSONResponse(
            status_code=400,
            content={"error": "Invalid entry structure"},
        )

    logger.info("Webhook entries received: %s", len(entries))

    scheduled_count = 0
    failed_count = 0
    status_count = 0

    # ------------------------------------------
    # STEP 5: EXTRACT EVENTS
    # ------------------------------------------

    for entry in entries:

        if not isinstance(entry, dict):
            logger.warning("Ignoring invalid webhook entry")
            continue

        changes = entry.get("changes", [])

        if not isinstance(changes, list):
            logger.warning("Invalid changes field")
            continue

        for change in changes:

            if not isinstance(change, dict):
                continue

            field = change.get("field")

            logger.info("Webhook field received: %s", field)

            if field != "messages":
                logger.info("Ignoring unrelated webhook field")
                continue

            value = change.get("value") or {}

            if not isinstance(value, dict):
                logger.warning("Invalid webhook value structure")
                continue

            metadata = value.get("metadata") or {}

            logger.info(
                "WhatsApp account event | phone_number_id=%s",
                metadata.get("phone_number_id", "unknown"),
            )

            messages = value.get("messages") or []
            statuses = value.get("statuses") or []

            if not isinstance(messages, list):
                logger.warning("Messages field is not a list")
                messages = []

            if not isinstance(statuses, list):
                logger.warning("Statuses field is not a list")
                statuses = []

            logger.info(
                "Event contents | incoming_messages=%s | statuses=%s",
                len(messages),
                len(statuses),
            )

            # ----------------------------------
            # DELIVERY STATUS EVENTS
            # ----------------------------------

            for status in statuses:

                if not isinstance(status, dict):
                    continue
                status_count += 1
                logger.info(
                    "WhatsApp delivery status | status=%s | recipient ending=%s",
                    status.get("status", "unknown"),
                    str(status.get("recipient_id", ""))[-4:],
                )

            # ----------------------------------
            # INCOMING CUSTOMER MESSAGES
            # ----------------------------------

            if not messages:

                logger.info(
                    "No incoming customer message in this event. "
                    "This may be a delivery status notification."
                )

                continue

            # WhatsApp profile names, by sender number.
            profile_names = {
                contact.get("wa_id"): (contact.get("profile") or {}).get("name")
                for contact in value.get("contacts") or []
                if isinstance(contact, dict)
            }

            for message in messages:

                if not isinstance(message, dict):
                    logger.warning("Ignoring invalid message object")
                    continue

                # ----------------------------------
                # STEP 6: SAVE AND QUEUE MESSAGE
                # ----------------------------------

                try:
                    if await save_and_enqueue_message(
                        request.app.state.redis,
                        message,
                        profile_names.get(message.get("from")),
                        received_at,
                    ):
                        scheduled_count += 1

                except Exception:
                    failed_count += 1
                    logger.exception(
                        "Could not save or queue message | id=%s",
                        message.get("id"),
                    )

    # Meta resends the whole event when it receives an error.
    # Messages already saved and queued are skipped on resend.
    if failed_count:
        return JSONResponse(
            status_code=500,
            content={"error": "Message could not be queued"},
        )

    # ------------------------------------------
    # STEP 7: ACKNOWLEDGE META
    # ------------------------------------------

    logger.info("========================================")
    logger.info(
        "WEBHOOK REQUEST PROCESSED | scheduled_messages=%s | statuses=%s",
        scheduled_count,
        status_count,
    )
    logger.info("Returning HTTP 200 to Meta")
    logger.info("========================================")

    return {
        "status": "received",
        "scheduled_messages": scheduled_count,
    }

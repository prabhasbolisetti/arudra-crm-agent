
import asyncio
import logging
import re

import httpx

from app.config import live_env, settings

logger = logging.getLogger(__name__)

# One shared connection pool, so each send skips a new TLS handshake.
_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


def _get_client() -> httpx.AsyncClient:
    global _client, _client_loop

    loop = asyncio.get_running_loop()

    if _client is None or _client.is_closed or _client_loop is not loop:
        # Idle connections stay open for 2 minutes (httpx default: 5 s),
        # so a reply after a customer's pause skips a new TLS handshake.
        _client = httpx.AsyncClient(
            timeout=20,
            limits=httpx.Limits(keepalive_expiry=120),
        )
        _client_loop = loop

    return _client


async def close_client() -> None:
    global _client, _client_loop

    if _client is not None and not _client.is_closed:
        await _client.aclose()

    _client = None
    _client_loop = None


def get_whatsapp_url() -> str:
    return (
        f"https://graph.facebook.com/"
        f"{settings.WHATSAPP_API_VERSION}/"
        f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )


def get_access_token() -> str:
    """
    The WhatsApp access token. A new token saved in .env is used on the
    next message, without restarting the server or the worker.
    """
    return (
        live_env("WHATSAPP_ACCESS_TOKEN")
        or settings.WHATSAPP_ACCESS_TOKEN.get_secret_value()
    )


def get_headers() -> dict:
    return {
        "Authorization": f"Bearer {get_access_token()}",
        "Content-Type": "application/json",
    }


def normalize_phone_number(phone: str) -> str:
    """
    Convert a phone number to digits-only international format.

    Example:
        +91 98765 43210 -> 919876543210
    """
    return re.sub(r"\D", "", phone or "")


async def send_whatsapp_message(
    recipient: str,
    message: str,
) -> dict:
    recipient = normalize_phone_number(recipient)
    message = (message or "").strip()

    if not recipient:
        raise ValueError("WhatsApp recipient number is empty")

    if not message:
        raise ValueError("WhatsApp message cannot be empty")

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": recipient,
        "type": "text",
        "text": {
            "preview_url": False,
            "body": message,
        },
    }

    client = _get_client()
    response = await client.post(
        get_whatsapp_url(),
        headers=get_headers(),
        json=payload,
    )

    if response.is_error:
        logger.error(
            "WhatsApp send failed | status=%s | recipient=%s | response=%s",
            response.status_code,
            recipient,
            response.text,
        )

    response.raise_for_status()

    result = response.json()

    logger.info(
        "WhatsApp message accepted | recipient=%s | response=%s",
        recipient,
        result,
    )

    return result


async def send_whatsapp_buttons(
    recipient: str,
    body: str,
    buttons: list[dict],
) -> dict:
    """
    Send a message with reply buttons (up to 3; each {"id", "title"},
    title at most 20 characters). The tap arrives at the webhook as an
    "interactive" message with the button's id.
    """

    recipient = normalize_phone_number(recipient)
    body = (body or "").strip()

    if not recipient:
        raise ValueError("WhatsApp recipient number is empty")

    if not body or not buttons:
        raise ValueError("Button message needs a body and buttons")

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": recipient,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body[:1024]},
            "action": {
                "buttons": [
                    {
                        "type": "reply",
                        "reply": {
                            "id": button["id"][:256],
                            "title": button["title"][:20],
                        },
                    }
                    for button in buttons[:3]
                ],
            },
        },
    }

    client = _get_client()
    response = await client.post(
        get_whatsapp_url(),
        headers=get_headers(),
        json=payload,
    )

    if response.is_error:
        logger.error(
            "WhatsApp button message failed | status=%s | recipient=%s | response=%s",
            response.status_code,
            recipient,
            response.text,
        )

    response.raise_for_status()
    return response.json()


async def _send_status(message_id: str, typing: bool) -> dict:
    """
    Mark an incoming message as read, optionally with "typing...".

    Best effort: a failure must never stop the reply.
    """

    message_id = (message_id or "").strip()

    if not message_id.startswith("wamid."):
        logger.warning("Read/typing skipped: invalid WhatsApp message ID")
        return {"success": False, "reason": "invalid_message_id"}

    payload = {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": message_id,
    }

    if typing:
        payload["typing_indicator"] = {"type": "text"}

    label = "Typing indicator" if typing else "Read receipt"

    try:
        client = _get_client()
        response = await client.post(
            get_whatsapp_url(),
            headers=get_headers(),
            json=payload,
            timeout=10,
        )

        if response.is_error:
            logger.warning(
                "%s rejected | status=%s | response=%s",
                label,
                response.status_code,
                response.text,
            )
            return {"success": False, "status_code": response.status_code}

        logger.info("%s accepted", label)
        return response.json()

    except httpx.HTTPError:
        logger.exception("%s request failed", label)
        return {"success": False, "reason": "http_error"}


async def send_read_receipt(message_id: str) -> dict:
    """Show blue ticks for an incoming message, without typing."""
    return await _send_status(message_id, typing=False)


async def send_typing_indicator(message_id: str) -> dict:
    """Show "typing..." (WhatsApp also marks the message read)."""
    return await _send_status(message_id, typing=True)

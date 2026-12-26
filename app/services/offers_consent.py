"""
Offers consent, asked once with WhatsApp reply buttons at the end of the
sales chat (the thank-you or enquiry close), and STOP to opt out later.

The answer is saved on the customer (customers.offers_opt_in), so future
follow-up templates go only to customers who said yes.
"""

import re
from datetime import datetime, timedelta, timezone

OFFERS_YES = "offers_yes"
OFFERS_NO = "offers_no"
OFFERS_STOP = "offers_stop"

# WhatsApp limits: up to 3 buttons, 20 characters per title,
# 1024 characters of body text.
BUTTON_TITLES = {
    OFFERS_YES: "Haa, cheppandi 👍",
    OFFERS_NO: "Vaddu",
}
BODY_LIMIT = 1024

# Ask again only if the customer never answered and a week has passed.
ASK_AGAIN_AFTER = timedelta(days=7)

ACK = {
    OFFERS_YES: (
        "Super andi! 👍 Mee phone ki manchi offer leda price update "
        "vachinappudu WhatsApp lo cheptham. Vaddu anipiste eppudaina "
        "STOP ani pampandi."
    ),
    OFFERS_NO: (
        "Parledu andi 🙏 Offers messages pampamu. Inka emaina help "
        "kavalante eppudaina message cheyyandi."
    ),
    OFFERS_STOP: (
        "Sare andi 🙏 Inka offers messages pampamu. Mobiles gurinchi "
        "emaina kavalante eppudaina message cheyyandi."
    ),
}

# Whole message only, so "stop" inside a normal sentence is not an opt-out.
_STOP = re.compile(
    r"^\s*(stop|stop offers|offers stop|unsubscribe|offers vaddu|"
    r"offers vadhu|no offers)\s*[.!]*\s*$",
    re.IGNORECASE,
)


def buttons() -> list[dict]:
    return [{"id": key, "title": title} for key, title in BUTTON_TITLES.items()]


def _product_name(profile: dict) -> str:
    """'Redmi Note 17 Pro', without repeating a brand the model already has."""

    brand = (profile.get("brand") or "").strip()
    model = (profile.get("model") or "").strip()

    if brand and model.lower().startswith(brand.lower()):
        return model

    return " ".join(part for part in (brand, model) if part)


def question(profile: dict | None) -> str:
    product = _product_name(profile or {})
    target = f"mee {product} ki" if product else "mee phone ki"

    return (
        f"Arudra Mobiles nunchi {target} vache offers, price drop "
        "updates WhatsApp lo pampamantara?"
    )


def with_question(reply: str, profile: dict | None) -> str:
    """The thank-you reply plus the offers question, within WhatsApp's limit."""

    ask = question(profile)
    room = BODY_LIMIT - len(ask) - 2
    reply = (reply or "").strip()

    if len(reply) > room:
        reply = reply[: room - 1].rstrip() + "…"

    return f"{reply}\n\n{ask}" if reply else ask


def should_ask(customer: dict | None, now: datetime | None = None) -> bool:
    """Ask only customers who never answered; repeat at most once a week."""

    if not customer or customer.get("offers_opt_in") is not None:
        return False

    asked = customer.get("offers_asked_at")
    if not asked:
        return True

    if isinstance(asked, str):
        try:
            asked = datetime.fromisoformat(asked.replace("Z", "+00:00"))
        except ValueError:
            return True

    now = now or datetime.now(timezone.utc)
    return now - asked >= ASK_AGAIN_AFTER


def choice_of(message: dict) -> str | None:
    """offers_yes / offers_no for a button tap, offers_stop for STOP, else None."""

    button = message.get("button_id")
    if button in (OFFERS_YES, OFFERS_NO):
        return button

    if _STOP.match(message.get("body") or ""):
        return OFFERS_STOP

    return None

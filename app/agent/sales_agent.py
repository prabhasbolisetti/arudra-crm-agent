
import asyncio
import logging
import re
import unicodedata

from app.chains.intent_chain import analyze_sales_conversation
from app.config import settings
from app.memory.conversation_manager import (
    build_customer_context,
    get_conversation,
    next_step,
    save_turn,
)
from app.qualification.scoring import calculate_lead_score, timeline_bucket
from app.repositories.product_repository import variants_of_model
from app.services.catalogue_context import (
    brands_from_message,
    budget_from_message,
    build_catalogue_context,
    category_from_message,
)


logger = logging.getLogger(__name__)


OUT_OF_SCOPE_REPLY = (
    "Aa topic lo nenu help cheyyalenu andi. "
    "Kani Arudra Mobiles lo mobiles, prices and offers "
    "gurinchi help chesthanu. Meeku ye phone kavali?"
)


# Profile key set once the thank-you (or enquiry close) has been sent.
FLOW_CLOSED = "flow_closed"

CLOSING_STEPS = {"close_thank_you", "close_enquiry"}


def _merge_profile(current: dict, updates: dict) -> dict:
    """Merge only non-empty extracted customer information."""

    # A new brand makes the old model, storage and colour invalid.
    old_brand = (current.get("brand") or "").strip().lower()
    new_brand = (updates.get("brand") or "").strip().lower()

    if old_brand and new_brand and old_brand != new_brand:
        for key in ("model", "storage", "color"):
            current.pop(key, None)

    # A different model makes the old variant and colour invalid.
    old_model = (current.get("model") or "").strip().lower()
    new_model = (updates.get("model") or "").strip().lower()

    if old_model and new_model and old_model != new_model:
        for key in ("storage", "color"):
            current.pop(key, None)

    # A new product choice restarts the flow, so it gets its own
    # thank-you at the end.
    for key in ("brand", "model", "storage"):
        new_value = (updates.get(key) or "").strip().lower()
        if new_value and new_value != (current.get(key) or "").strip().lower():
            current.pop(FLOW_CLOSED, None)
            break

    for key, value in updates.items():
        if value is None or value == "" or value == []:
            continue

        if isinstance(value, list):
            existing = current.get(key) or []

            current[key] = list(
                dict.fromkeys(existing + value)
            )
        else:
            current[key] = value

    return current


# Words a pure greeting may contain ("hi", "hello sir", "namaskaram andi").
_GREETING_WORDS = {
    "hi", "hii", "hiii", "hiiii", "hai", "hey", "heyy", "hello", "helo",
    "hlo", "hloo", "namaste", "namasthe", "namaskaram", "namaskar",
    "namaskaaram", "good", "morning", "afternoon", "evening", "gm", "ge",
}
_GREETING_FILLER = {
    "andi", "sir", "madam", "garu", "anna", "bro", "there", "team",
    "arudra", "mobiles", "mobile", "shop", "store", "ji",
}
_GREETING_STARTS = {w for w in _GREETING_WORDS if w not in {"good", "morning", "afternoon", "evening"}} | {"good"}


def is_greeting(message: str) -> bool:
    """True when the message is only a greeting, nothing to answer."""

    words = re.findall(r"[a-z]+", (message or "").lower())

    if not words or len(words) > 5 or re.search(r"\d", message or ""):
        return False

    if words[0] == "good" and (len(words) < 2 or words[1] not in {"morning", "afternoon", "evening"}):
        return False

    allowed = _GREETING_WORDS | _GREETING_FILLER
    return words[0] in _GREETING_STARTS and all(word in allowed for word in words)


_PAYMENT_WORDS = [
    ("phonepe", r"phone\s?pe"),
    ("credit_card", r"credit"),
    ("debit_card", r"debit"),
    ("emi", r"\bemi\b"),
    ("upi", r"\bupi\b|g\s?pay|google\s?pay|paytm"),
    ("cash", r"\bcash\b|nagadu"),
]


# "8/256", "8+256", "8 gb / 256 gb", "256gb", "1tb".
_VARIANT = re.compile(
    r"\b(\d{1,2})\s*(?:gb)?\s*[/+]\s*(\d{2,4})\s*(?:gb)?\b|\b(64|128|256|512)\s*gb\b|\b(1|2)\s*tb\b",
    re.IGNORECASE,
)


def variant_from_message(message: str) -> str | None:
    match = _VARIANT.search(message or "")

    if not match:
        return None

    ram, storage, only_storage, terabytes = match.groups()

    if ram and storage:
        return f"{ram}GB/{storage}GB"
    if only_storage:
        return f"{only_storage}GB"
    return f"{terabytes}TB"


async def _nothing(value=None):
    return value


# A price picks a variant when it is this close to the variant's price.
VARIANT_PRICE_TOLERANCE = 0.03


async def variant_by_price(brand: str | None, model: str | None, message: str) -> str | None:
    """
    The variant the customer picked by price ("41k dhi kavali" ->
    the ₹40,999 variant), from the catalogue, not the AI's guess.
    """

    amount = budget_from_message(message)

    if not amount or not model:
        return None

    try:
        rows = await asyncio.to_thread(variants_of_model, brand, model)
    except Exception:
        logger.warning("Variant lookup by price failed", exc_info=True)
        return None

    close = [
        row for row in rows
        if row.get("price_inr")
        and abs(row["price_inr"] - amount) <= row["price_inr"] * VARIANT_PRICE_TOLERANCE
    ]

    if not close:
        return None

    best = min(close, key=lambda row: abs(row["price_inr"] - amount))
    return variant_from_message(best.get("variant") or "")


def message_hints(message: str) -> dict:
    """
    Clear facts in the latest message, found without the AI: timeline,
    budget and payment method. Used only to pick next_step, so the AI
    moves on as soon as the customer answers.
    """

    hints = {}
    text = (message or "").lower()

    timeline = timeline_bucket(text)
    if timeline and timeline != "unknown":
        hints["purchase_timeline"] = timeline

    budget = budget_from_message(message)
    if budget:
        hints["budget_max_inr"] = budget

    variant = variant_from_message(message)
    if variant:
        hints["storage"] = variant

    for method, pattern in _PAYMENT_WORDS:
        if re.search(pattern, text):
            hints["payment_method"] = method
            break

    return hints


# Words that mean the customer wants product facts, so the catalogue
# must be searched.
_PRODUCT_QUESTION = re.compile(
    r"price|rate|entha|cost|spec|camera|battery|display|processor|5g|ram|"
    r"\d+\s*gb|storage|model|variant|colou?r|compare|vs|better|undha|unda|"
    r"available|stock|offer|discount|emi|exchange|warranty|\?",
    re.IGNORECASE,
)

FLOW_ONLY_CONTEXT = (
    "Catalogue not searched: the customer is only answering the buying "
    "flow (timeline, budget or payment). Use CUSTOMER CONTEXT for the "
    "chosen product. Do not quote any new price."
)


def needs_catalogue(message: str, hints: dict) -> bool:
    """
    False only for a pure buying-flow answer ("cash", "eeroju, 66k",
    "repu"), which needs no product facts. Saves the search time.
    """
    # A variant answer still needs the catalogue, to check the variant
    # exists and quote its real price.
    if not hints or "storage" in hints:
        return True

    return bool(
        brands_from_message(message)
        or category_from_message(message)
        or _PRODUCT_QUESTION.search(message)
    )


def _is_new_customer(conversation: dict) -> bool:
    """No earlier reply and nothing known about the customer."""

    profile = conversation.get("profile") or {}
    known = {key: value for key, value in profile.items() if value not in (None, "", [], {})}
    return not conversation.get("latest_intent") and not known


def greeting_reply(profile: dict) -> str:
    name = profile.get("customer_name")
    who = f"{name} garu" if name else "andi"

    return (
        f"Namaskaram {who}! 🙏 Arudra Mobiles ki swagatham. "
        "Meeru ye brand mobile purchase cheyalanukuntunnaru?"
    )


def clean_customer_name(value) -> str | None:
    """
    A plausible person name from the AI, or None.

    1-4 words of letters in any script (Telugu vowel signs included),
    with . ' - allowed. Digits or other symbols mean it is not a name.
    """

    name = " ".join(str(value or "").split())

    if not name or len(name) > 60 or len(name.split()) > 4:
        return None

    for char in name:
        if char in " .'-":
            continue
        if unicodedata.category(char)[0] not in "LM":
            return None

    if not unicodedata.category(name[0]).startswith("L"):
        return None

    return name


def _normalise_reply(reply: str) -> str:
    """Clean whitespace and enforce a safe message length."""

    reply = " ".join((reply or "").split())

    if not reply:
        raise RuntimeError(
            "AI returned an empty customer reply"
        )

    return reply[:1500]


async def handle_message(
    session_id: str,
    message: str,
) -> dict:

    session_id = (session_id or "").strip()
    message = (message or "").strip()

    if not session_id:
        raise ValueError("session_id cannot be empty")

    if not message:
        raise ValueError("message cannot be empty")

    if len(message) > 2000:
        raise ValueError(
            "message cannot exceed 2000 characters"
        )

    conversation = get_conversation(session_id)
    profile = conversation["profile"]

    # A plain greeting from a customer with no known preference gets
    # the standard welcome instantly: no AI call, no product search.
    # Only a brand-new customer's first greeting gets the instant
    # welcome. Anyone who chatted before is answered from their history.
    if is_greeting(message) and _is_new_customer(conversation):
        return _greeting_result(session_id, message, conversation)

    hints = message_hints(message)

    # Closest products from the Supabase catalogue for this message
    # and the customer's known preferences and budget. Skipped for a
    # pure buying-flow answer once a product is chosen.
    returning_greeting = is_greeting(message) and profile.get("model")
    search_catalogue = not returning_greeting and (
        needs_catalogue(message, hints) or not profile.get("model")
    )

    # A variant picked by price ("41k dhi kavali") is looked up before
    # the AI writes its reply, so the reply names the right variant.
    look_up_variant = bool(profile.get("model") and not profile.get("storage"))

    # Both lookups run at the same time.
    price_variant, catalogue_context = await asyncio.gather(
        variant_by_price(profile.get("brand"), profile.get("model"), message)
        if look_up_variant
        else _nothing(),
        build_catalogue_context(message=message, profile=dict(profile))
        if search_catalogue
        else _nothing(FLOW_ONLY_CONTEXT),
    )

    if price_variant:
        profile["storage"] = price_variant

    # next_step also counts clear answers in this message ("eeroju",
    # "66k", "cash"), so the reply moves straight to the next step.
    customer_context = build_customer_context(conversation)
    step = next_step({**profile, **hints})

    # Already thanked: never repeat the closing message. A phone or
    # brand named after that starts a fresh enquiry instead.
    # This also covers a chat the AI closed before every step was done.
    if profile.get(FLOW_CLOSED):
        step = "new_enquiry" if brands_from_message(message) else "after_close"

    customer_context["next_step"] = step
    customer_context["customer_greeted"] = is_greeting(message)

    # Previous messages are not sent unless enabled in settings.
    history_limit = settings.CHAT_HISTORY_MESSAGES
    history = (
        conversation["history"][-history_limit:]
        if history_limit
        else []
    )

    # Gemini structured analysis.
    analysis = await analyze_sales_conversation(
        message=message,
        customer_context=customer_context,
        business_context=catalogue_context,
        history=history,
    )

    # Out of scope: the AI's friendly redirect, or the standard one if
    # it gave none.
    if (
        analysis.business_scope == "out_of_scope"
        or analysis.intent == "out_of_scope"
    ):
        reply = (
            _normalise_reply(analysis.reply)
            if (analysis.reply or "").strip()
            else OUT_OF_SCOPE_REPLY
        )
        analysis.handoff_required = False
    else:
        reply = _normalise_reply(analysis.reply)

    # Update customer profile without deleting old values.
    profile_updates = (
        analysis.profile_update.model_dump(
            exclude_none=True
        )
    )

    # The AI sometimes skips an amount like "66k"; the same parser used
    # for product search fills it in.
    if not profile_updates.get("budget_max_inr"):
        budget = budget_from_message(message)

        if budget:
            profile_updates["budget_max_inr"] = budget

    # The variant is kept only as a real variant ("8GB/128GB"), never
    # the customer's words such as "41k dhi".
    if profile_updates.get("storage"):
        variant = variant_from_message(profile_updates["storage"])

        if variant:
            profile_updates["storage"] = variant
        else:
            profile_updates.pop("storage")

    # A new model and its price in one message ("Note 17 Pro 41k dhi"):
    # the variant comes from the catalogue too.
    model_update = profile_updates.get("model")
    model_changed = bool(model_update) and (
        model_update.strip().lower() != (profile.get("model") or "").strip().lower()
    )

    if model_changed:
        by_price = await variant_by_price(
            profile_updates.get("brand") or profile.get("brand"),
            model_update,
            message,
        )

        if by_price:
            profile_updates["storage"] = by_price
    elif price_variant:
        # This message's price match beats the AI's guess.
        profile_updates["storage"] = price_variant

    # A name the customer typed; dropped if it does not look like one.
    name_update = clean_customer_name(profile_updates.pop("customer_name", None))

    if name_update:
        profile_updates["customer_name"] = name_update

    _merge_profile(
        conversation["profile"],
        profile_updates,
    )

    # This reply ends the chat when the buying flow is complete (the
    # thank-you or enquiry close), or when the AI says its reply wraps
    # the chat up, e.g. a thank-you before every detail was collected
    # or the customer signing off. Never again once the chat has
    # closed (a new product clears FLOW_CLOSED), and only for a
    # customer who talked about a phone.
    checklist_closed = (
        step in CLOSING_STEPS
        and next_step(conversation["profile"]) in CLOSING_STEPS
    )
    ai_closed = (
        bool(getattr(analysis, "ends_conversation", False))
        and analysis.business_scope != "out_of_scope"
        and step != "after_close"
        and not conversation["profile"].get(FLOW_CLOSED)
        and bool(
            conversation["profile"].get("brand")
            or conversation["profile"].get("model")
        )
    )
    flow_closed_now = checklist_closed or ai_closed
    if flow_closed_now:
        conversation["profile"][FLOW_CLOSED] = True

    # Calculate lead score.
    score_result = calculate_lead_score(
        conversation["profile"],
        analysis.buying_signals,
    )

    conversation["latest_intent"] = analysis.intent
    conversation["next_best_action"] = analysis.next_best_action
    conversation["lead_score"] = score_result["score"]
    conversation["lead_level"] = score_result["level"]

    # Persist the in-memory conversation turn.
    # Supabase message persistence is handled by the webhook.
    save_turn(
        session_id=session_id,
        user_message=message,
        assistant_reply=reply,
    )

    logger.info(
        "Sales message processed | session_suffix=%s "
        "| intent=%s | scope=%s | lead_score=%s "
        "| handoff=%s",
        session_id[-4:],
        analysis.intent,
        analysis.business_scope,
        score_result["score"],
        analysis.handoff_required,
    )

    return {
        "session_id": session_id,
        "reply": reply,
        "intent": analysis.intent,
        "business_scope": analysis.business_scope,
        "customer_profile": conversation["profile"],
        "next_best_action": analysis.next_best_action,
        "buying_signals": analysis.buying_signals.model_dump(),
        "lead_score": score_result["score"],
        "lead_level": score_result["level"],
        "score_breakdown": score_result["signal_breakdown"],
        "handoff_required": analysis.handoff_required,
        "customer_name_update": name_update,
        "next_step": step,
        # True only for the thank-you / enquiry-close reply, which ends
        # with the offers buttons (see queue.jobs).
        "flow_closed_now": flow_closed_now,
    }


def _greeting_result(session_id: str, message: str, conversation: dict) -> dict:
    reply = greeting_reply(conversation["profile"])
    score_result = calculate_lead_score(conversation["profile"])
    next_action = "Greeted and asked which brand of mobile the customer wants to buy."

    conversation["latest_intent"] = "greeting"
    conversation["next_best_action"] = next_action
    conversation["lead_score"] = score_result["score"]
    conversation["lead_level"] = score_result["level"]

    save_turn(
        session_id=session_id,
        user_message=message,
        assistant_reply=reply,
    )

    logger.info(
        "Greeting answered without AI | session_suffix=%s",
        session_id[-4:],
    )

    return {
        "session_id": session_id,
        "reply": reply,
        "intent": "greeting",
        "business_scope": "in_scope",
        "customer_profile": conversation["profile"],
        "next_best_action": next_action,
        "buying_signals": {},
        "lead_score": score_result["score"],
        "lead_level": score_result["level"],
        "score_breakdown": score_result["signal_breakdown"],
        "handoff_required": False,
        "customer_name_update": None,
    }

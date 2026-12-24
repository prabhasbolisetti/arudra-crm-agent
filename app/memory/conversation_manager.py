
from typing import Any


_conversations: dict[str, dict[str, Any]] = {}


def get_conversation(session_id: str) -> dict:
    if session_id not in _conversations:
        _conversations[session_id] = {
            "profile": {},
            "history": [],
            "latest_intent": None,
            "next_best_action": None,
            "lead_score": 0,
            "lead_level": "cold",
        }

    return _conversations[session_id]


def clear_conversation(session_id: str) -> None:
    """Remove a session from memory."""
    _conversations.pop(session_id, None)


def load_persisted_context(
    session_id: str,
    state: dict | None = None,
    history: list[dict] | None = None,
) -> dict:
    """
    Load saved context into memory.

    Saved state replaces the in-memory state, because the database is
    the source of truth. Missing values leave memory unchanged.
    """
    conversation = get_conversation(session_id)

    if state:
        conversation["profile"] = dict(state.get("profile") or {})
        conversation["latest_intent"] = state.get("latest_intent")
        conversation["next_best_action"] = state.get("next_best_action")

    if history is not None:
        conversation["history"] = history[-24:]

    return conversation


def _known(profile: dict, *keys: str) -> bool:
    return any(profile.get(key) not in (None, "", [], {}) for key in keys)


def next_step(profile: dict | None) -> str:
    """
    The next step of the buying flow, from what is already known.

    A guide for the AI, not a script: it still answers the customer's
    question first and skips steps the customer has already covered.
    """
    from app.qualification.scoring import timeline_bucket

    profile = profile or {}
    has_budget = _known(profile, "budget_max_inr", "budget_min_inr")
    has_timeline = _known(profile, "purchase_timeline")

    if not _known(profile, "brand", "model"):
        return "ask_brand"
    if not _known(profile, "model"):
        return "ask_model"
    if not _known(profile, "storage"):
        return "ask_variant"
    # "Just enquiry" ends the chat: such customers rarely give a budget.
    if timeline_bucket(profile.get("purchase_timeline")) == "just_enquiry":
        return "close_enquiry"
    if not (has_timeline and has_budget):
        return "ask_timeline_and_budget"
    if not _known(profile, "payment_method"):
        return "ask_payment"
    return "close_thank_you"


def build_customer_context(conversation: dict) -> dict:
    """
    Build the compact customer context sent to Gemini.

    Replaces previous chat messages. Empty values are omitted.
    """
    profile = conversation.get("profile") or {}

    context = {
        "customer_name": profile.get("customer_name"),
        "preferences": {
            key: profile.get(key)
            for key in (
                "brand",
                "model",
                "storage",
                "color",
                "customer_need",
                "usage_pattern",
            )
        },
        "budget": {
            "min_inr": profile.get("budget_min_inr"),
            "max_inr": profile.get("budget_max_inr"),
        },
        "purchase_timeline": profile.get("purchase_timeline"),
        "payment_method": profile.get("payment_method"),
        "objections": (profile.get("objections") or [])[-5:],
        "last_turn": {
            "intent": conversation.get("latest_intent"),
            "action": (conversation.get("next_best_action") or "")[:200],
        },
    }

    def is_empty(value) -> bool:
        return value is None or value == "" or value == [] or value == {}

    compact = {}

    for key, value in context.items():
        if isinstance(value, dict):
            value = {k: v for k, v in value.items() if not is_empty(v)}

        if not is_empty(value):
            compact[key] = value

    compact["next_step"] = next_step(profile)
    return compact


def save_turn(
    session_id: str,
    user_message: str,
    assistant_reply: str,
) -> None:
    conversation = get_conversation(session_id)

    conversation["history"].extend([
        {"role": "user", "content": user_message},
        {"role": "assistant", "content": assistant_reply},
    ])

    conversation["history"] = conversation["history"][-24:]

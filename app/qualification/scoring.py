"""
Lead score (0-100) from how far the customer is in the buying flow.

Most of the score comes from facts in the customer profile, so it is
predictable for staff: brand, model, variant, budget, how soon they
plan to buy, and payment method. A small part comes from the AI's
judgement of readiness and engagement in the conversation.
"""

import re


POINTS = {
    "brand": 10,
    "model": 15,
    "variant": 10,
    "budget": 10,
    "payment": 15,
}

# Up to 25 points for how soon the customer plans to buy.
TIMELINE_POINTS = {
    "today": 25,
    "tomorrow": 22,
    "this_week": 18,
    "date": 18,
    "this_month": 10,
    "later": 5,
    "just_enquiry": 0,
    "unknown": 8,
}

# Up to 15 points from the AI's buying signals.
SIGNAL_POINTS = {
    "transaction_readiness": 10,
    "engagement": 5,
}

_TIMELINE_WORDS = [
    ("just_enquiry", r"enquiry|inquiry|just\s+(asking|checking)|chusthunna|chustunna|telusukovadaniki"),
    ("today", r"today|eeroju|ee\s?roju|ivala|ivvala|ippude|right\s+now|tonight"),
    ("tomorrow", r"tomorrow|repu|reppu"),
    ("this_week", r"week|vaaram|weekend|\d\s*days?"),
    ("this_month", r"month|nela"),
    ("later", r"later|taruvatha|tarvata|not\s+sure|telidu"),
    ("date", r"\d{4}-\d{2}-\d{2}|\d{1,2}(st|nd|rd|th)\b"),
]


def timeline_bucket(value) -> str | None:
    """Normalise purchase_timeline to a TIMELINE_POINTS key."""

    text = str(value or "").strip().lower()

    if not text:
        return None

    if text in TIMELINE_POINTS:
        return text

    for bucket, pattern in _TIMELINE_WORDS:
        if re.search(pattern, text):
            return bucket

    return "unknown"


def _has(profile: dict, key: str) -> bool:
    value = profile.get(key)
    return value not in (None, "", [], {})


def calculate_lead_score(profile: dict | None, signals=None) -> dict:
    profile = profile or {}
    values = signals.model_dump() if signals is not None else {}

    timeline = timeline_bucket(profile.get("purchase_timeline"))

    breakdown = {
        "brand": POINTS["brand"] if _has(profile, "brand") else 0,
        "model": POINTS["model"] if _has(profile, "model") else 0,
        "variant": POINTS["variant"] if _has(profile, "storage") else 0,
        "budget": POINTS["budget"] if (
            _has(profile, "budget_max_inr") or _has(profile, "budget_min_inr")
        ) else 0,
        "timeline": TIMELINE_POINTS[timeline] if timeline else 0,
        "payment": POINTS["payment"] if _has(profile, "payment_method") else 0,
    }

    for name, weight in SIGNAL_POINTS.items():
        value = float(values.get(name) or 0)
        breakdown[name] = round(max(0.0, min(value, 1.0)) * weight)

    score = min(sum(breakdown.values()), 100)

    return {
        "score": score,
        "level": (
            "high" if score >= 80 else
            "hot" if score >= 60 else
            "warm" if score >= 30 else
            "cold"
        ),
        "signal_breakdown": breakdown,
    }

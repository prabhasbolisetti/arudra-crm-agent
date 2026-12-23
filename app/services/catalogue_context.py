"""
Product facts for the WhatsApp sales agent, from the Supabase catalogue.

Every customer message is searched with pgvector (gemini-embedding-2) and
the closest products are given to Gemini as the only allowed price and
product facts. A budget in the message, or the customer's saved budget,
limits the results by price.
"""

import asyncio
import logging
import re
import time

from app.db.supabase_client import get_supabase
from app.repositories.product_repository import search_products
from app.services.embedding_service import embed_query
from app.services.product_rag_service import format_product


logger = logging.getLogger(__name__)

MATCH_COUNT = 6

# A budget may be slightly exceeded ("20k" still shows a ₹20,999 phone).
BUDGET_TOLERANCE = 1.05

UNAVAILABLE = (
    "The product catalogue could not be searched right now. "
    "Do not quote any price, stock, specification or offer. "
    "Tell the customer the details will be confirmed shortly."
)

# "20k", "20 k", "1.5 lakh", "20,000", "15000". Not "5000 mAh", "50MP".
_AMOUNT = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+|\d+(?:\.\d+)?)\s*"
    r"(k|thousand|lakhs|lakh|lac|l)?\b(?!\s*(?:mah|mp|gb|tb|hz|w\b|inch|\"))",
    re.IGNORECASE,
)


def budget_from_message(message: str) -> int | None:
    """Highest rupee amount in the message, or None."""

    amounts = []

    for number, unit in _AMOUNT.findall(message or ""):
        value = float(number.replace(",", ""))
        unit = (unit or "").lower()

        if unit in {"k", "thousand"}:
            value *= 1_000
        elif unit in {"l", "lakh", "lakhs", "lac"}:
            value *= 100_000

        # Plain small numbers are model numbers or quantities, not money.
        if 1_000 <= value <= 1_000_000:
            amounts.append(int(value))

    return max(amounts) if amounts else None


# Product type words (English and common Telugu-English) → catalogue category.
_CATEGORIES = [
    ("tablet", re.compile(r"\b(tab|tabs|tablet|tablets|ipad)\b", re.I)),
    ("wearable", re.compile(r"\b(watch|watches|smartwatch|buds|earbuds|band|earphones?)\b", re.I)),
    ("phone", re.compile(r"\b(phone|phones|mobile|mobiles|smartphone|fone)\b", re.I)),
]


def category_from_message(message: str) -> str | None:
    """The product type the customer named, if exactly one."""

    found = {name for name, pattern in _CATEGORIES if pattern.search(message or "")}
    return found.pop() if len(found) == 1 else None


# Brand words a customer may use → brand name. Used to tell the agent
# plainly when a brand is not in the store's price list.
_BRANDS = [
    ("Apple", re.compile(r"\b(apple|iphones?|ipads?)\b", re.I)),
    ("Samsung", re.compile(r"\b(samsung|galaxy)\b", re.I)),
    ("OnePlus", re.compile(r"\bone\s?plus\b", re.I)),
    ("Google Pixel", re.compile(r"\b(google\s+pixel|pixel)\b", re.I)),
    ("Motorola", re.compile(r"\b(motorola|moto)\b", re.I)),
    ("Nothing", re.compile(r"\b(nothing\s+phone|cmf)\b", re.I)),
    ("POCO", re.compile(r"\bpoco\b", re.I)),
    ("iQOO", re.compile(r"\biqoo\b", re.I)),
    ("Nokia", re.compile(r"\bnokia\b", re.I)),
    ("Honor", re.compile(r"\bhonor\b", re.I)),
    ("Infinix", re.compile(r"\binfinix\b", re.I)),
    ("Tecno", re.compile(r"\btecno\b", re.I)),
    ("Lava", re.compile(r"\blava\b", re.I)),
    ("OPPO", re.compile(r"\boppo\b", re.I)),
    ("realme", re.compile(r"\brealme\b", re.I)),
    ("Redmi", re.compile(r"\bredmi\b", re.I)),
    ("vivo", re.compile(r"\bvivo\b", re.I)),
    ("Xiaomi", re.compile(r"\b(xiaomi|mi)\b", re.I)),
]


def brands_from_message(message: str) -> list[str]:
    """Brands the customer named, in a fixed order."""

    return [name for name, pattern in _BRANDS if pattern.search(message or "")]


# Brands in the active catalogue, refreshed every few minutes.
BRANDS_CACHE_SECONDS = 600
_stocked_brands: set[str] | None = None
_stocked_brands_at = 0.0


def _load_stocked_brands() -> set[str]:
    brands: set[str] = set()
    start = 0

    while True:
        rows = (
            get_supabase()
            .table("products")
            .select("brand")
            .eq("is_active", True)
            .range(start, start + 999)
            .execute()
            .data
            or []
        )
        brands.update((row.get("brand") or "").strip().lower() for row in rows)

        if len(rows) < 1000:
            break

        start += 1000

    brands.discard("")
    return brands


async def stocked_brands() -> set[str] | None:
    """Lower-case brands in the catalogue, or None if unknown."""

    global _stocked_brands, _stocked_brands_at

    if _stocked_brands is None or time.monotonic() - _stocked_brands_at > BRANDS_CACHE_SECONDS:
        try:
            _stocked_brands = await asyncio.to_thread(_load_stocked_brands)
            _stocked_brands_at = time.monotonic()
        except Exception:
            logger.exception("Could not load catalogue brands")

    return _stocked_brands


def _missing_brands_note(missing: list[str]) -> str:
    names = ", ".join(missing)
    return (
        f"NOT IN PRICE LIST: the customer asked about {names}. The store's "
        f"current price list has no {names} products. Tell the customer "
        f"clearly that {names} is not in our current price list. Do not "
        "ask about its variants, storage or colours and do not suggest it "
        "may be available. You may offer the closest listed alternatives."
    )


def _search_text(message: str, profile: dict) -> str:
    known = [
        profile.get("brand"),
        profile.get("model"),
        profile.get("storage"),
        profile.get("customer_need"),
        profile.get("usage_pattern"),
    ]

    extra = " ".join(str(value) for value in known if value)
    return f"{message} {extra}".strip()


async def build_catalogue_context(message: str, profile: dict | None = None) -> str:
    profile = profile or {}

    budget = budget_from_message(message) or profile.get("budget_max_inr")
    max_price = int(budget * BUDGET_TOLERANCE) if budget else None

    asked_brands = brands_from_message(message)

    try:
        # The brand list is cached, so this rarely adds a request.
        embedding, stocked = await asyncio.gather(
            asyncio.to_thread(embed_query, _search_text(message, profile)),
            stocked_brands() if asked_brands else asyncio.sleep(0),
        )

        products = await asyncio.to_thread(
            search_products,
            embedding,
            MATCH_COUNT,
            max_price=max_price,
            category=category_from_message(message),
        )
    except Exception:
        logger.exception("Catalogue search failed")
        return UNAVAILABLE

    # Only brands that are known to be missing; unknown means no note.
    missing = [
        brand for brand in asked_brands
        if stocked is not None and brand.lower() not in stocked
    ]
    note = _missing_brands_note(missing) if missing else None

    context = _products_context(products, max_price)
    return f"{note}\n\n{context}" if note else context


def _products_context(products: list[dict], max_price: int | None) -> str:
    if not products:
        if max_price:
            return (
                f"No catalogue product is priced at or below ₹{max_price:,}. "
                "Say so honestly and ask whether the customer can increase "
                "the budget. Do not invent products or prices."
            )

        return (
            "No matching product was found in the catalogue. "
            "Do not invent product details, prices or availability."
        )

    price_list = (products[0].get("source_data") or {}).get("price_list")
    heading = "CATALOGUE MATCHES (Arudra Mobiles price list"
    heading += f", {price_list}" if price_list else ""
    heading += "; closest products to the customer's message"
    heading += f", priced up to ₹{max_price:,}" if max_price else ""
    heading += "):"

    return "\n\n".join(
        [heading] + [format_product(product) for product in products]
    )


from typing import Optional

from app.repositories.product_repository import search_products
from app.services.embedding_service import embed_query
from app.services.product_intent_service import get_product_intent


# ==================================================
# PRODUCT RETRIEVAL
# ==================================================

def retrieve_products(
    query: str,
    limit: int = 5,
    brand: Optional[str] = None,
    max_price: Optional[float] = None,
    storage: Optional[str] = None,
    only_in_stock: bool = False,
):
    if not query or not query.strip():
        raise ValueError("Search query cannot be empty")

    # ==================================================
    # 1. Extract customer intent using Gemini
    # ==================================================

    intent = get_product_intent(query)

    if not intent.is_product_search:
        return []

    if intent.clarification_needed:
        return []

    # ==================================================
    # 2. Resolve structured filters
    # ==================================================

    # Combine explicit API budget with the customer's
    # extracted budget. Always enforce the stricter limit.

    inferred_max_price = intent.max_price_inr

    if max_price is not None and inferred_max_price is not None:
        max_price = min(
            max_price,
            inferred_max_price,
        )

    elif inferred_max_price is not None:
        max_price = inferred_max_price

    # Explicit API brand takes priority.
    if brand is None:
        brand = intent.brand

    # Explicit API storage takes priority.
    if storage is None:
        storage = intent.storage

    # Stock requirement
    only_in_stock = (
        only_in_stock
        or intent.stock_requirement == "in_stock_only"
    )

    # ==================================================
    # 3. Generate query embedding
    # ==================================================

    query_embedding = embed_query(query)

    # ==================================================
    # 4. Search Supabase
    # ==================================================

    products = search_products(
        embedding=query_embedding,
        match_count=limit,
        brand=brand,
        max_price=max_price,
        storage=storage,
        only_in_stock=only_in_stock,
    )

    return products


# ==================================================
# PRODUCT CONTEXT
# ==================================================

def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def format_product(product: dict) -> str:
    """One product for the AI, without empty fields."""

    colors = product.get("colors") or []
    if isinstance(colors, list):
        colors = ", ".join(str(color) for color in colors if color)

    price = product.get("price_inr")
    mrp = product.get("mrp_inr")
    stock = product.get("stock_status") or "unknown"
    warranty = product.get("warranty_months")

    fields = [
        ("Product ID", product.get("product_id")),
        ("Brand", product.get("brand")),
        ("Model", product.get("model")),
        ("Variant", product.get("variant")),
        ("Category", product.get("category")),
        ("RAM", product.get("ram")),
        ("Storage", product.get("storage")),
        ("Price", f"₹{int(price):,}" if price is not None else None),
        ("MRP", f"₹{int(mrp):,}" if mrp is not None else None),
        (
            "Stock",
            {
                "in_stock": "In stock",
                "out_of_stock": "Out of stock",
            }.get(stock, "Not confirmed - availability must be checked with the store"),
        ),
        ("Condition", product.get("condition")),
        ("Colours", colors),
        ("Display", product.get("display")),
        ("Processor", product.get("processor")),
        ("Camera", product.get("camera")),
        ("Battery", product.get("battery")),
        ("Warranty", f"{warranty} months" if warranty else None),
        ("Notes", product.get("description")),
    ]

    return "\n".join(
        f"{label}: {_clean(value)}"
        for label, value in fields
        if _clean(value)
    )


def build_product_context(products: list[dict]) -> str:
    if not products:
        return "No matching products found in the catalogue."

    return "\n\n--- PRODUCT ---\n\n".join(
        format_product(product) for product in products
    )

from app.db.supabase_client import get_supabase


def search_products(
    embedding: list[float],
    match_count: int = 5,
    min_similarity: float = 0.20,
    brand: str | None = None,
    max_price: float | None = None,
    storage: str | None = None,
    only_in_stock: bool = False,
    category: str | None = None,
) -> list[dict]:

    supabase = get_supabase()

    result = supabase.rpc(
        "match_products",
        {
            "query_embedding": embedding,
            "match_count": match_count,
            "min_similarity": min_similarity,
            "filter_brand": brand,
            # The database function takes a whole-rupee price.
            "max_price": int(max_price) if max_price is not None else None,
            "required_storage": storage,
            "only_in_stock": only_in_stock,
            # Always sent: it selects the current match_products version
            # (the one with a category filter) over the older one.
            "filter_category": category,
        },
    ).execute()

    return result.data or []


def variants_of_model(brand: str | None, model: str) -> list[dict]:
    """
    Variants and prices of one model, e.g. "Note 17 Pro" or
    "Redmi Note 17 Pro 5G" -> the two Note 17 Pro 5G rows (not Pro Max).
    """

    name = (model or "").strip()

    if brand and name.lower().startswith(brand.lower() + " "):
        name = name[len(brand) + 1:].strip()

    if not name:
        return []

    def _key(text: str) -> str:
        return " ".join(text.lower().split()).removesuffix(" 5g")

    # Escape LIKE wildcards in the customer-derived name.
    pattern = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    query = (
        get_supabase()
        .table("products")
        .select("brand, model, variant, price_inr")
        .ilike("model", f"{pattern}%")
    )

    if brand:
        query = query.ilike("brand", brand)

    rows = query.limit(20).execute().data or []
    return [row for row in rows if _key(row.get("model") or "") == _key(name)]

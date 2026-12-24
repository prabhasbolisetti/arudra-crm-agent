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

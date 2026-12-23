
from app.db.supabase_client import get_supabase


def upsert_products(products: list[dict]) -> list[dict]:
    if not products:
        return []

    supabase = get_supabase()

    result = (
        supabase
        .table("products")
        .upsert(products, on_conflict="product_id")
        .execute()
    )

    return result.data or []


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


def get_product_by_id(product_id: str) -> dict | None:
    supabase = get_supabase()

    result = (
        supabase
        .table("products")
        .select("*")
        .eq("product_id", product_id)
        .eq("is_active", True)
        .limit(1)
        .execute()
    )

    return result.data[0] if result.data else None


def get_products_without_embeddings(limit: int = 100) -> list[dict]:
    supabase = get_supabase()

    result = (
        supabase
        .table("products")
        .select("*")
        .is_("embedding", "null")
        .eq("is_active", True)
        .limit(limit)
        .execute()
    )

    return result.data or []

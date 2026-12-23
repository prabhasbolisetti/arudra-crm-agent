"""
Create Gemini embeddings for products already in the Supabase `products`
table, so the RAG product search can find them.

Run from the project root:

    .venv/bin/python -m scripts.embed_products          # only rows without an embedding
    .venv/bin/python -m scripts.embed_products --all    # re-embed every active product

Use it after any import that adds or changes products outside the app
(for example a CSV upload in the Supabase dashboard).

gemini-embedding-2 merges a list of inputs into one vector, so each
product gets its own API call. A few calls run in parallel.
"""

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from app.db.supabase_client import get_supabase
from app.services.embedding_service import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
    build_product_embedding_text,
    generate_embedding,
)


PAGE_SIZE = 1000
PARALLEL_CALLS = 5
ATTEMPTS = 4

COLUMNS = (
    "product_id, brand, model, variant, ram, storage, condition, "
    "colors, battery, display, processor, camera, description, "
    "category, source_data"
)


def load_products(only_missing: bool) -> list[dict]:
    client = get_supabase()
    products = []
    start = 0

    while True:
        query = (
            client.table("products")
            .select(COLUMNS)
            .eq("is_active", True)
            .order("product_id")
            .range(start, start + PAGE_SIZE - 1)
        )

        if only_missing:
            query = query.is_("embedding", "null")

        page = query.execute().data or []
        products.extend(page)

        if len(page) < PAGE_SIZE:
            return products

        start += PAGE_SIZE


def embed_with_retry(text: str) -> list[float]:
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return generate_embedding(text)
        except Exception as exc:
            if attempt == ATTEMPTS:
                raise
            # A 429 is the per-minute quota: wait for it to reset.
            rate_limited = "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc)
            time.sleep(20 * attempt if rate_limited else 2 ** attempt)

    raise RuntimeError("unreachable")


def embed_and_save(product: dict) -> str:
    vector = embed_with_retry(build_product_embedding_text(product))

    if len(vector) != EMBEDDING_DIMENSIONS:
        raise RuntimeError(
            f"expected {EMBEDDING_DIMENSIONS} dimensions, got {len(vector)}"
        )

    (
        get_supabase()
        .table("products")
        .update({
            "embedding": vector,
            "embedding_model": EMBEDDING_MODEL,
            "embedding_updated_at": datetime.now(timezone.utc).isoformat(),
        })
        .eq("product_id", product["product_id"])
        .execute()
    )

    return product["product_id"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--all",
        action="store_true",
        help="re-embed every active product, not only missing ones",
    )
    args = parser.parse_args()

    products = load_products(only_missing=not args.all)

    print(
        f"Model {EMBEDDING_MODEL}, {EMBEDDING_DIMENSIONS} dimensions. "
        f"Products to embed: {len(products)}"
    )

    if not products:
        return 0

    failed = []
    done = 0
    started = time.time()

    with ThreadPoolExecutor(max_workers=PARALLEL_CALLS) as pool:
        futures = {pool.submit(embed_and_save, p): p for p in products}

        for future in as_completed(futures):
            product = futures[future]

            try:
                future.result()
                done += 1
            except Exception as exc:
                failed.append((product["product_id"], str(exc)[:200]))

            finished = done + len(failed)
            if finished % 25 == 0 or finished == len(products):
                print(f"  {finished}/{len(products)} processed")

    print(
        f"\nEmbedded {done} of {len(products)} products "
        f"in {time.time() - started:.0f}s."
    )

    for product_id, error in failed:
        print(f"  FAILED {product_id}: {error}")

    if failed:
        print("Run the script again to retry the failed products.")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())

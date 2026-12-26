
from functools import lru_cache
from typing import List

from google import genai
from google.genai import types

from app.config import ENV_FILE, live_env


# ==================================================
# ENVIRONMENT CONFIGURATION
# ==================================================

# Read with live_env, never load_dotenv(): load_dotenv copies .env into
# os.environ at startup, and that stale copy once kept an expired
# WhatsApp token in use after .env was updated.

EMBEDDING_MODEL = live_env("GEMINI_EMBEDDING_MODEL") or "gemini-embedding-2"

EMBEDDING_DIMENSIONS = int(live_env("GEMINI_EMBEDDING_DIMENSIONS") or "768")


# ==================================================
# GEMINI EMBEDDING CLIENT
# ==================================================

@lru_cache(maxsize=1)
def get_embedding_client():
    api_key = live_env("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError(
            f"GEMINI_API_KEY is not configured. "
            f"Check your environment file: {ENV_FILE}"
        )

    return genai.Client(api_key=api_key)


# ==================================================
# PRODUCT DOCUMENT FORMATTING
# ==================================================

def build_product_embedding_text(product: dict) -> str:
    """
    Convert product information into embedding text.

    Product specifications are indexed semantically.
    Price and stock remain structured database fields.
    """

    title = " ".join(
        str(value).strip()
        for value in [
            product.get("brand"),
            product.get("model"),
            product.get("variant"),
        ]
        if value
    )

    colors = product.get("colors") or []

    if isinstance(colors, list):
        colors_text = ", ".join(str(color) for color in colors)
    else:
        colors_text = str(colors)

    source = product.get("source_data") or {}
    source_label = (
        source.get("source_label") if isinstance(source, dict) else None
    )

    details = {
        "Category": product.get("category"),
        # The name as written in the store's price list, e.g. "A5 3+64".
        "Listed as": source_label,
        "RAM": product.get("ram"),
        "Storage": product.get("storage"),
        "Condition": product.get("condition"),
        "Display": product.get("display"),
        "Processor": product.get("processor"),
        "Camera": product.get("camera"),
        "Battery": product.get("battery"),
        "Colors": colors_text,
        "Description": product.get("description"),
    }

    content = ". ".join(
        f"{key}: {value}"
        for key, value in details.items()
        if value is not None and str(value).strip()
    )

    return (
        f"title: {title or 'Unknown product'} "
        f"| text: {content}"
    )


# ==================================================
# CUSTOMER QUERY FORMATTING
# ==================================================

def build_query_embedding_text(query: str) -> str:
    """
    Format customer query for semantic retrieval.
    """

    if not query or not query.strip():
        raise ValueError("Search query cannot be empty")

    return f"task: search result | query: {query.strip()}"


# ==================================================
# EMBEDDING GENERATION
# ==================================================

def generate_embedding(text: str) -> List[float]:
    """
    Generate a Gemini embedding vector.
    """

    if not text or not text.strip():
        raise ValueError("Embedding input cannot be empty")

    client = get_embedding_client()

    try:
        response = client.models.embed_content(
            model=EMBEDDING_MODEL,
            contents=text,
            config=types.EmbedContentConfig(
                output_dimensionality=EMBEDDING_DIMENSIONS
            ),
        )

    except Exception as exc:
        raise RuntimeError(
            f"Gemini embedding generation failed: {exc}"
        ) from exc

    if not response.embeddings:
        raise RuntimeError(
            "Gemini returned an empty embedding response"
        )

    values = response.embeddings[0].values

    if not values:
        raise RuntimeError(
            "Gemini returned an empty embedding vector"
        )

    if len(values) != EMBEDDING_DIMENSIONS:
        raise RuntimeError(
            f"Embedding dimension mismatch. "
            f"Expected {EMBEDDING_DIMENSIONS}, "
            f"received {len(values)}."
        )

    return list(values)


# ==================================================
# PRODUCT EMBEDDING
# ==================================================

def embed_product(product: dict) -> List[float]:
    """
    Generate embedding for one catalogue product.
    """

    product_text = build_product_embedding_text(product)

    return generate_embedding(product_text)


# ==================================================
# CUSTOMER QUERY EMBEDDING
# ==================================================

def embed_query(query: str) -> List[float]:
    """
    Generate embedding for a customer search query.

    The same search text (ignoring case and spacing) reuses the earlier
    embedding, which saves a Gemini call of about half a second.
    """

    key = " ".join((query or "").lower().split())

    return list(_cached_query_embedding(key))


@lru_cache(maxsize=1024)
def _cached_query_embedding(key: str) -> tuple[float, ...]:
    return tuple(generate_embedding(build_query_embedding_text(key)))

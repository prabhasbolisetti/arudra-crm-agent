import pytest

from app.services import catalogue_context
from app.services.catalogue_context import (
    brands_from_message,
    budget_from_message,
    build_catalogue_context,
    category_from_message,
)


@pytest.mark.parametrize("message, expected", [
    ("phone under 20k", 20000),
    ("budget 15,000 lo", 15000),
    ("1.5 lakh phone", 150000),
    ("between 15k and 20k", 20000),
    ("₹18,999 phone undha", 18999),
    ("1,20,000 phone", 120000),
    ("20000 lopu phone", 20000),
    ("5000 mAh battery phone", None),
    ("50MP camera", None),
    ("Galaxy S23 256GB", None),
    ("redmi a5 3+64", None),
])
def test_budget_from_message(message, expected):
    assert budget_from_message(message) == expected


@pytest.mark.parametrize("message, expected", [
    ("manchi phone kavali", "phone"),
    ("samsung tab 30k lo", "tablet"),
    ("galaxy watch price", "wearable"),
    ("galaxy s25 price", None),
    ("phone and watch combo", None),
])
def test_category_from_message(message, expected):
    assert category_from_message(message) == expected


@pytest.mark.asyncio
async def test_search_uses_budget_and_category(monkeypatch):
    calls = {}

    monkeypatch.setattr(catalogue_context, "embed_query", lambda text: [0.0])

    def search(embedding, count, **filters):
        calls.update(filters)
        return [{"product_id": "ARM1", "brand": "Redmi", "model": "A5",
                 "price_inr": 8999, "stock_status": "unknown", "mrp_inr": None}]

    monkeypatch.setattr(catalogue_context, "search_products", search)

    context = await build_catalogue_context("phone 15k lopu", {})

    assert calls == {"max_price": 15750, "category": "phone"}
    assert "Price: ₹8,999" in context
    assert "MRP" not in context
    assert "Not confirmed" in context


@pytest.mark.asyncio
async def test_search_failure_tells_ai_not_to_quote(monkeypatch):
    def broken(text):
        raise RuntimeError("down")

    monkeypatch.setattr(catalogue_context, "embed_query", broken)

    context = await build_catalogue_context("price entha", {})

    assert "Do not quote any price" in context


@pytest.mark.parametrize("message, expected", [
    ("iphone 16 undha?", ["Apple"]),
    ("samsung galaxy s23 kavali", ["Samsung"]),
    ("oneplus 13 price", ["OnePlus"]),
    ("redmi a5 3+64", ["Redmi"]),
    ("manchi phone kavali", []),
    ("nothing else, thanks", []),
])
def test_brands_from_message(message, expected):
    assert brands_from_message(message) == expected


def _one_product(monkeypatch):
    monkeypatch.setattr(catalogue_context, "embed_query", lambda text: [0.0])
    monkeypatch.setattr(
        catalogue_context,
        "search_products",
        lambda embedding, count, **filters: [{
            "product_id": "ARM1", "brand": "OPPO", "model": "Reno 16",
            "price_inr": 72999, "stock_status": "unknown",
        }],
    )


@pytest.mark.asyncio
async def test_unstocked_brand_is_called_out(monkeypatch):
    _one_product(monkeypatch)

    async def stocked():
        return {"samsung", "oppo", "redmi"}

    monkeypatch.setattr(catalogue_context, "stocked_brands", stocked)

    context = await build_catalogue_context("iphone 16 undha?", {})

    assert context.startswith("NOT IN PRICE LIST")
    assert "no Apple products" in context
    # The closest listed alternatives are still given.
    assert "Reno 16" in context


@pytest.mark.asyncio
async def test_stocked_brand_gets_no_note(monkeypatch):
    _one_product(monkeypatch)

    async def stocked():
        return {"samsung", "oppo"}

    monkeypatch.setattr(catalogue_context, "stocked_brands", stocked)

    context = await build_catalogue_context("oppo reno price", {})

    assert "NOT IN PRICE LIST" not in context


@pytest.mark.asyncio
async def test_unknown_brand_list_adds_no_note(monkeypatch):
    _one_product(monkeypatch)

    async def unknown():
        return None

    monkeypatch.setattr(catalogue_context, "stocked_brands", unknown)

    context = await build_catalogue_context("iphone 16 undha?", {})

    assert "NOT IN PRICE LIST" not in context

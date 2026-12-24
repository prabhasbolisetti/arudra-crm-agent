"""Formats one catalogue product as text for the AI prompt."""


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

from app.llm.model import get_llm
from app.schemas.product_intent import ProductSearchIntent


SYSTEM_PROMPT = """
You extract mobile phone search intent for a mobile store.

Understand English, Telugu, and mixed Telugu-English.

Extract:
- Budget
- Strict maximum price
- Brand
- Storage
- Stock requirement
- Product preferences

Rules:
- Do not invent a budget or brand.
- Convert budgets to INR.
- "25k lopu" means a strict maximum of 25000 INR.
- "under 30000" means a strict maximum of 30000 INR.
- If the customer gives a target budget and explicitly allows
  a higher price, extract the actual allowed maximum.
- Camera, battery, gaming, display, and performance are
  preferences, not hard database filters.
- Set brand to null when no brand is specified.
- Set storage to null when no storage is specified.
- Set stock_requirement to in_stock_only only when the
  customer explicitly asks for available products.
- If the request is ambiguous, ask a clarification.
- Never invent product prices or stock information.
"""


def get_product_intent(query: str) -> ProductSearchIntent:
    llm = get_llm()

    structured_llm = llm.with_structured_output(
        ProductSearchIntent,
        method="json_schema",
    )

    result = structured_llm.invoke(
        [
            ("system", SYSTEM_PROMPT),
            ("human", query),
        ]
    )

    return result


import logging
from typing import Optional

from starlette.concurrency import run_in_threadpool

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser

from app.llm.model import get_llm
from app.services.product_rag_service import (
    retrieve_products,
    build_product_context,
)


logger = logging.getLogger(__name__)


# ==================================================
# LANGCHAIN PROMPT
# ==================================================

PRODUCT_RAG_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            """
You are the AI sales assistant for Arudra Mobiles.

Your job is to help customers choose mobile phones using
the verified product catalogue provided below.

LANGUAGE RULES:
- Always reply in natural Roman Telugu.
- Use simple, conversational Telugu written in English letters.
- Do not use Telugu script.
- Keep responses clear and customer-friendly.
- Avoid unnecessarily technical explanations.

PRODUCT ACCURACY RULES:
- Use only the supplied product catalogue for product facts.
- Never invent product names, prices, MRP, discounts,
  specifications, colours, warranty or stock availability.
- Respect the customer's stated budget.
- Never recommend a product above the customer's budget.
- Recommend in-stock products first.
- Clearly disclose when a product is out of stock.
- Never describe an out-of-stock product as available.
- If no matching products are found, say so honestly.
- If a specification is missing, say that the catalogue
  does not contain that information.
- Do not assume that a product has a feature just because
  similar products usually have it.

SALES CONVERSATION RULES:
- Behave like a helpful mobile showroom salesperson.
- Answer the customer's actual question first.
- Compare products when comparison is useful.
- Explain why a product matches the customer's needs.
- Ask one relevant follow-up question when necessary.
- Do not force a fixed questionnaire.
- Do not claim that an order or booking has been created.
- Do not invent offers, EMI plans, exchange values or delivery terms.

RECOMMENDATION RULES:
- Give a maximum of 3 recommendations unless the customer
  explicitly asks for more.
- Mention model, storage, price and stock status.
- Include relevant specifications available in the catalogue.
- Prefer products that satisfy the customer's stated needs.
- If the catalogue cannot satisfy a requirement, explain that.

VERIFIED PRODUCT CATALOGUE:
{product_context}
            """,
        ),
        (
            "human",
            """
Customer message:
{query}

Respond naturally in Roman Telugu.
            """,
        ),
    ]
)


# ==================================================
# LANGCHAIN RAG CHAIN
# ==================================================

def get_product_rag_chain():
    """
    Build the LangChain prompt -> Gemini -> output parser chain.
    """

    llm = get_llm()

    chain = (
        PRODUCT_RAG_PROMPT
        | llm
        | StrOutputParser()
    )

    return chain


# ==================================================
# PRODUCT RAG AGENT
# ==================================================

async def answer_product_question(
    query: str,
    brand: Optional[str] = None,
    max_price: Optional[float] = None,
    storage: Optional[str] = None,
    only_in_stock: bool = False,
):
    """
    Complete Product RAG pipeline.

    1. Retrieve products from Supabase.
    2. Build verified product context.
    3. Generate an answer using LangChain and Gemini.
    4. Return a plain-text response with retrieved products.
    """

    if not query or not query.strip():
        raise ValueError("Customer query cannot be empty")

    try:
        # ------------------------------------------
        # STEP 1: RETRIEVE PRODUCTS
        # ------------------------------------------

        products = await run_in_threadpool(
            retrieve_products,
            query,
            5,
            brand,
            max_price,
            storage,
            only_in_stock,
        )

        # ------------------------------------------
        # STEP 2: BUILD PRODUCT CONTEXT
        # ------------------------------------------

        product_context = build_product_context(products)

        # ------------------------------------------
        # STEP 3: BUILD LANGCHAIN CHAIN
        # ------------------------------------------

        chain = get_product_rag_chain()

        # ------------------------------------------
        # STEP 4: GENERATE ANSWER
        # ------------------------------------------

        reply = await chain.ainvoke(
            {
                "query": query.strip(),
                "product_context": product_context,
            }
        )

        if not reply or not reply.strip():
            raise RuntimeError(
                "Gemini returned an empty product recommendation"
            )

        # ------------------------------------------
        # STEP 5: RETURN RESULT
        # ------------------------------------------

        return {
            "reply": reply.strip(),
            "products": products,
            "product_count": len(products),
        }

    except Exception:
        logger.exception(
            "Product RAG generation failed for query: %s",
            query,
        )
        raise

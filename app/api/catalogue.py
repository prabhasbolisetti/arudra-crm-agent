
from fastapi import APIRouter, HTTPException
from starlette.concurrency import run_in_threadpool

from app.schemas.product import (
    ProductSearchRequest,
    ProductAskRequest,
)

from app.repositories.product_repository import get_product_by_id
from app.services.product_rag_service import retrieve_products
from app.agent.product_rag_agent import answer_product_question


router = APIRouter(
    prefix="/api/v1/products",
    tags=["Product Catalogue RAG"],
)


@router.post("/search")
def search_catalogue(payload: ProductSearchRequest):
    try:
        products = retrieve_products(
            query=payload.query,
            limit=payload.limit,
            brand=payload.brand,
            max_price=payload.max_price,
            storage=payload.storage,
            only_in_stock=payload.only_in_stock,
        )

        return {
            "query": payload.query,
            "count": len(products),
            "products": products,
        }

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Product retrieval failed: {str(exc)}",
        )


@router.post("/ask")
async def ask_catalogue(payload: ProductAskRequest):
    try:
        result = await answer_product_question(
            query=payload.query,
            brand=payload.brand,
            max_price=payload.max_price,
            storage=payload.storage,
            only_in_stock=payload.only_in_stock,
        )

        return result

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Product answer generation failed: {str(exc)}",
        )


@router.get("/{product_id}")
def get_catalogue_product(product_id: str):
    try:
        product = get_product_by_id(product_id)

        if not product:
            raise HTTPException(
                status_code=404,
                detail="Product not found",
            )

        return product

    except HTTPException:
        raise

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Product lookup failed: {str(exc)}",
        )

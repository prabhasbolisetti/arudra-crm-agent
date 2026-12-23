
from typing import Optional

from pydantic import BaseModel, Field


class ProductSearchRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=500)
    limit: int = Field(default=5, ge=1, le=20)

    brand: Optional[str] = None
    max_price: Optional[float] = Field(default=None, ge=0)
    storage: Optional[str] = None
    only_in_stock: bool = False


class ProductAskRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=2000)

    brand: Optional[str] = None
    max_price: Optional[float] = Field(default=None, ge=0)
    storage: Optional[str] = None
    only_in_stock: bool = False

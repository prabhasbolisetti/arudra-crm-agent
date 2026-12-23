from typing import Literal

from pydantic import BaseModel, Field


class ProductSearchIntent(BaseModel):
    is_product_search: bool = Field(
        description="Whether the user is searching for mobile phones"
    )

    budget_type: Literal[
        "none",
        "hard_limit",
        "target_flexible",
    ] = Field(
        default="none",
        description=(
            "none: no budget specified; "
            "hard_limit: strict maximum price; "
            "target_flexible: target budget with flexibility"
        ),
    )

    budget_amount_inr: int | None = Field(
        default=None,
        description="Customer's target budget in INR",
    )

    max_price_inr: int | None = Field(
        default=None,
        description="Customer's strict maximum price in INR",
    )

    brand: str | None = Field(
        default=None,
        description="Requested mobile brand, if specified",
    )

    storage: str | None = Field(
        default=None,
        description="Requested storage, such as 128GB or 256GB",
    )

    stock_requirement: Literal[
        "any",
        "in_stock_only",
    ] = Field(
        default="any",
        description="Whether the customer requires available stock",
    )

    preferences: list[str] = Field(
        default_factory=list,
        description=(
            "Soft preferences such as camera, battery, "
            "gaming, display, or performance"
        ),
    )

    clarification_needed: bool = Field(
        default=False,
        description="Whether the customer must clarify their request",
    )

    clarification_question: str | None = Field(
        default=None,
        description="Question to ask if clarification is needed",
    )

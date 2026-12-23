
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.agent.sales_agent import handle_message


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1",
    tags=["Sales Agent"],
)


class ChatRequest(BaseModel):

    session_id: str = Field(
        min_length=1,
        max_length=128,
    )

    message: str = Field(
        min_length=1,
        max_length=2000,
    )

    @field_validator("session_id", "message")
    @classmethod
    def strip_strings(cls, value: str) -> str:

        value = value.strip()

        if not value:
            raise ValueError("Value cannot be blank")

        return value


@router.post("/chat")
async def chat(request: ChatRequest):

    try:

        return await handle_message(
            session_id=request.session_id,
            message=request.message,
        )

    except ValueError as exc:

        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except RuntimeError as exc:

        logger.warning(
            "Sales agent is not ready: %s",
            exc,
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "AI service is not configured "
                "or temporarily unavailable."
            ),
        ) from exc

    except Exception as exc:

        logger.exception(
            "Unexpected sales-agent failure"
        )

        raise HTTPException(
            status_code=502,
            detail=(
                "Unable to generate a response right now. "
                "Please try again."
            ),
        ) from exc

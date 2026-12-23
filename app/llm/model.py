
import logging

from langchain_google_genai import ChatGoogleGenerativeAI

from app.config import settings


logger = logging.getLogger(__name__)


def get_llm(timeout: float = 60, max_retries: int = 2):
    """
    Create the Gemini chat model through LangChain.
    """

    return ChatGoogleGenerativeAI(
        model=settings.GEMINI_MODEL,
        google_api_key=settings.GEMINI_API_KEY.get_secret_value(),
        temperature=0.3,
        max_retries=max_retries,
        timeout=timeout,
    )


from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    APP_NAME: str = "Arudra Mobiles AI CRM"
    DEBUG: bool = True

    # Gemini
    GEMINI_API_KEY: SecretStr
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    # Give up on one Gemini call after this many seconds.
    GEMINI_TIMEOUT_SECONDS: float = Field(default=20, ge=5, le=120)
    # If Gemini has not answered by then, send a second identical call
    # and use whichever answers first. Cuts rare slow calls short.
    GEMINI_HEDGE_AFTER_SECONDS: float = Field(default=3.5, ge=1, le=60)

    # Previous chat messages sent to Gemini. 0 sends only the compact
    # customer context and the current message.
    CHAT_HISTORY_MESSAGES: int = Field(default=0, ge=0, le=24)


    # WhatsApp Cloud API
    WHATSAPP_ACCESS_TOKEN: SecretStr
    WHATSAPP_PHONE_NUMBER_ID: str
    WHATSAPP_BUSINESS_ACCOUNT_ID: str
    WHATSAPP_VERIFY_TOKEN: SecretStr
    WHATSAPP_APP_SECRET: SecretStr
    WHATSAPP_API_VERSION: str = "v25.0"

    # Redis + ARQ queue
    REDIS_URL: SecretStr = SecretStr("redis://localhost:6379/0")
    # Seconds to wait before processing, so quick messages from one
    # customer are answered together.
    QUEUE_DEBOUNCE_SECONDS: float = Field(default=0.5, ge=0, le=10)
    # The webhook shows "typing..." right after the blue ticks. For a
    # greeting (normally answered instantly) the worker shows it only if
    # the reply is not ready after this many seconds.
    TYPING_DELAY_SECONDS: float = Field(default=1.0, ge=0, le=20)
    # Tries per job, including retries after Gemini or WhatsApp errors.
    QUEUE_MAX_TRIES: int = Field(default=4, ge=1, le=10)
    # Jobs one worker process runs at the same time.
    WORKER_MAX_JOBS: int = Field(default=10, ge=1, le=100)
    WORKER_JOB_TIMEOUT: int = Field(default=300, ge=60, le=900)

    # Supabase
    SUPABASE_URL: str
    SUPABASE_SECRET_KEY: SecretStr

    # Email notifications (Resend). Emails are skipped when the key or
    # sender is missing.
    RESEND_API_KEY: SecretStr | None = None
    EMAIL_FROM: str | None = None
    # Comma-separated recipients for lead emails. Empty: every active
    # admin in admin_users.
    NOTIFY_EMAIL_TO: str | None = None
    # "Each day" is a calendar day in this time zone.
    NOTIFY_TIMEZONE: str = "Asia/Kolkata"
    # First email when this many leads are waiting unviewed, then one
    # per additional lead until the dashboard is opened.
    UNVIEWED_LEADS_THRESHOLD: int = Field(default=5, ge=1, le=100)
    EMAIL_MAX_TRIES: int = Field(default=5, ge=1, le=10)
    DASHBOARD_URL: str = "http://localhost:5173"

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()


# --------------------------------------------------
# Values that can change without a restart
# --------------------------------------------------

ENV_FILE = BASE_DIR / ".env"
_env_cache: dict = {"mtime": None, "values": {}}


def live_env(name: str) -> str | None:
    """
    A value from .env, re-read whenever the file changes, so editing
    .env takes effect without restarting the server or the worker.

    When .env sets the value, .env wins: a copy in os.environ may be a
    stale one that some library loaded from .env at startup (that made
    a replaced WhatsApp token keep failing with 401). When .env does
    not set it (hosting such as Railway or Render, which has no .env
    file), the real environment variable is used.
    Returns None when the value is not set anywhere.
    """
    import os

    from dotenv import dotenv_values

    try:
        mtime = ENV_FILE.stat().st_mtime
    except OSError:
        mtime = None

    if mtime is None:
        _env_cache.update(mtime=None, values={})
    elif mtime != _env_cache["mtime"]:
        _env_cache.update(mtime=mtime, values=dict(dotenv_values(ENV_FILE)))

    value = (_env_cache["values"].get(name) or "").strip()
    if value:
        return value

    return (os.environ.get(name) or "").strip() or None


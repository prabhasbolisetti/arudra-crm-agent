
"""
ARQ worker settings.

Start the worker from the project root:

    arq app.queue.worker.WorkerSettings
"""

import logging

from arq import func

from app.config import settings
from app.queue.jobs import JOB_NAME, process_conversation
from app.services.email_notifications import (
    EMAIL_JOB_NAME,
    send_email_notification,
)
from app.services.whatsapp_service import close_client
from app.queue.redis import QUEUE_NAME, get_redis_settings


async def startup(ctx: dict) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    logging.getLogger(__name__).info(
        "ARQ worker started | max_jobs=%s",
        settings.WORKER_MAX_JOBS,
    )


async def shutdown(ctx: dict) -> None:
    await close_client()
    logging.getLogger(__name__).info("ARQ worker stopped")


class WorkerSettings:
    functions = [
        func(
            process_conversation,
            name=JOB_NAME,
            max_tries=settings.QUEUE_MAX_TRIES,
        ),
        func(
            send_email_notification,
            name=EMAIL_JOB_NAME,
            max_tries=settings.EMAIL_MAX_TRIES,
        ),
    ]

    redis_settings = get_redis_settings()
    queue_name = QUEUE_NAME

    # Jobs processed at the same time by one worker process.
    # This limits concurrent Gemini calls per process.
    max_jobs = settings.WORKER_MAX_JOBS
    job_timeout = settings.WORKER_JOB_TIMEOUT

    # Keep finished job IDs for 1 hour so repeated webhook
    # deliveries of the same message are not queued again.
    keep_result = 3600

    on_startup = startup
    on_shutdown = shutdown

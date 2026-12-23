
from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

from app.config import settings


# Queue used by the API (producer) and the ARQ worker (consumer).
QUEUE_NAME = "arudra:queue"


def get_redis_settings() -> RedisSettings:
    """Build ARQ Redis settings from REDIS_URL."""

    return RedisSettings.from_dsn(
        settings.REDIS_URL.get_secret_value()
    )


async def create_redis_pool() -> ArqRedis:
    """Create the Redis connection pool used to enqueue jobs."""

    return await create_pool(
        get_redis_settings(),
        default_queue_name=QUEUE_NAME,
    )

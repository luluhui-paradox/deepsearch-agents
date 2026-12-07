"""Redis health checks."""

from app.infrastructure.redis.manager import RedisManager


async def check_redis(redis: RedisManager, db: int | None = None) -> bool:
    """Run a lightweight Redis readiness check for the selected DB."""
    return await redis.ping(db=db)

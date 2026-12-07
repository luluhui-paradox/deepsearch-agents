"""Per-DB Redis clients and lifecycle management."""

import asyncio

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.infrastructure.redis.errors import (
    RedisConfigError,
    RedisConnectionError,
)
from app.infrastructure.redis.settings import RedisSettings

REDIS_DB_MIN = 0
REDIS_DB_MAX = 15


class RedisManager:
    """Create and reuse one Redis client and pool per logical DB."""

    def __init__(self, settings: RedisSettings) -> None:
        self.settings = settings
        self._clients: dict[int, Redis] = {}
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        """Verify the default DB before serving requests."""
        await self.get_client()

    async def close(self) -> None:
        """Close every initialized Redis client and its pool."""
        async with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()

        if clients:
            await asyncio.gather(
                *(client.aclose() for client in clients),
                return_exceptions=True,
            )

    async def ping(self, db: int | None = None) -> bool:
        """Check the selected Redis DB."""
        try:
            client = await self.get_client(db)
            return bool(await client.ping())
        except (RedisConfigError, RedisConnectionError, RedisError):
            return False

    async def get_client(self, db: int | None = None) -> Redis:
        """Return a cached client for an explicit DB in the 0-15 range."""
        selected_db = self._resolve_db(db)
        existing = self._clients.get(selected_db)
        if existing is not None:
            return existing

        async with self._lock:
            existing = self._clients.get(selected_db)
            if existing is not None:
                return existing

            client = self._create_client(selected_db)
            try:
                await client.ping()
            except RedisError as exc:
                await client.aclose()
                raise RedisConnectionError(
                    f"Redis connection failed for DB {selected_db}: "
                    f"{self.settings.host}:{self.settings.port}"
                ) from exc

            self._clients[selected_db] = client
            return client

    def _resolve_db(self, db: int | None) -> int:
        selected_db = self.settings.default_db if db is None else db
        if not REDIS_DB_MIN <= selected_db <= REDIS_DB_MAX:
            raise RedisConfigError(
                f"Redis DB must be between {REDIS_DB_MIN} and {REDIS_DB_MAX}, "
                f"got {selected_db}"
            )
        return selected_db

    def _create_client(self, db: int) -> Redis:
        return Redis(
            host=self.settings.host,
            port=self.settings.port,
            password=self.settings.password.get_secret_value(),
            db=db,
            decode_responses=True,
            socket_connect_timeout=self.settings.connect_timeout,
            socket_timeout=self.settings.socket_timeout,
            health_check_interval=self.settings.health_check_interval,
            max_connections=self.settings.pool_max_connections_per_db,
        )

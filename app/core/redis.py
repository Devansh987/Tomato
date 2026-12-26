"""Async Redis client pool and shared key/channel/stream constants."""

from redis.asyncio import ConnectionPool, Redis

from app.core.config import get_settings

# Redis key prefixes and structures
RIDERS_GEO_KEY = "riders:geo"
RIDERS_LAST_SEEN_KEY = "riders:last_seen"
RIDERS_ONLINE_SET_KEY = "riders:online"


def rider_meta_key(rider_id: str) -> str:
    return f"riders:meta:{rider_id}"


def order_track_channel(order_id: str) -> str:
    return f"tomato:track:{order_id}"


def rider_events_channel(rider_id: str) -> str:
    return f"tomato:rider:{rider_id}"


_pool: ConnectionPool | None = None
_client: Redis | None = None


def get_redis_client() -> Redis:
    """Return shared async Redis client backed by a connection pool."""
    global _pool, _client
    if _client is None:
        settings = get_settings()
        _pool = ConnectionPool.from_url(
            settings.REDIS_URL,
            max_connections=settings.REDIS_MAX_CONNECTIONS,
            decode_responses=True,
        )
        _client = Redis(connection_pool=_pool)
    return _client


def set_redis_override(client: Redis) -> None:
    """Override Redis client (used by tests)."""
    global _client
    _client = client


async def close_redis() -> None:
    """Close the global Redis client and pool cleanly."""
    global _pool, _client
    if _client is not None:
        await _client.aclose()
        _client = None
    if _pool is not None:
        await _pool.disconnect()
        _pool = None

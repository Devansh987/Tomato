"""Redis Pub/Sub publisher for real-time order tracking and rider notifications."""

import json
import logging
from datetime import datetime, timezone
from typing import Any

from redis.asyncio import Redis

from app.core.redis import order_track_channel, rider_events_channel

logger = logging.getLogger(__name__)


async def publish_order_event(
    redis: Redis,
    order_id: str,
    event_type: str,
    data: dict[str, Any],
) -> None:
    """Publish a structured event to an order's real-time SSE channel."""
    envelope = {
        "event": event_type,
        "order_id": str(order_id),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
    try:
        await redis.publish(order_track_channel(str(order_id)), json.dumps(envelope, default=str))
    except Exception:
        logger.warning("Failed to publish SSE event %s for order %s", event_type, order_id, exc_info=True)


async def publish_rider_event(
    redis: Redis,
    rider_id: str,
    event_type: str,
    data: dict[str, Any],
) -> None:
    """Publish a structured event to a rider's notification channel."""
    envelope = {
        "event": event_type,
        "rider_id": str(rider_id),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
    try:
        await redis.publish(rider_events_channel(str(rider_id)), json.dumps(envelope, default=str))
    except Exception:
        logger.warning("Failed to publish rider event %s for rider %s", event_type, rider_id, exc_info=True)

"""Redis Streams helpers with consumer groups, ACK, and pending message recovery."""

import logging
from datetime import datetime, timezone
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError

logger = logging.getLogger(__name__)


async def ensure_consumer_group(redis: Redis, stream: str, group: str) -> None:
    """Create the consumer group (and stream via MKSTREAM) idempotently."""
    try:
        await redis.xgroup_create(name=stream, groupname=group, id="0", mkstream=True)
        logger.info("Created Redis stream consumer group '%s' on '%s'", group, stream)
    except ResponseError as exc:
        if "BUSYGROUP" in str(exc):
            return
        raise


async def publish_dispatch_event(
    redis: Redis,
    stream: str,
    order_id: str,
    reason: str = "ready",
    extra: dict[str, Any] | None = None,
) -> str:
    """Publish a dispatch event to the Redis Stream and return the message ID."""
    payload: dict[str, str] = {
        "order_id": str(order_id),
        "reason": reason,
        "enqueued_at": datetime.now(timezone.utc).isoformat(),
    }
    if extra:
        for k, v in extra.items():
            payload[k] = str(v)
    message_id = await redis.xadd(name=stream, fields=payload, maxlen=100_000, approximate=True)
    return str(message_id)


async def read_group_messages(
    redis: Redis,
    stream: str,
    group: str,
    consumer: str,
    count: int = 10,
    block_ms: int = 1000,
) -> list[tuple[str, dict[str, str]]]:
    """Read new messages from a consumer group."""
    response = await redis.xreadgroup(
        groupname=group,
        consumername=consumer,
        streams={stream: ">"},
        count=count,
        block=block_ms,
    )
    if not response:
        return []
    messages: list[tuple[str, dict[str, str]]] = []
    for _stream_name, entries in response:
        for msg_id, fields in entries:
            messages.append((str(msg_id), {str(k): str(v) for k, v in fields.items()}))
    return messages


async def claim_stale_messages(
    redis: Redis,
    stream: str,
    group: str,
    consumer: str,
    min_idle_time_ms: int,
    count: int = 10,
) -> list[tuple[str, dict[str, str]]]:
    """Recover stale pending messages left by crashed or slow workers via XAUTOCLAIM."""
    try:
        result = await redis.xautoclaim(
            name=stream,
            groupname=group,
            consumername=consumer,
            min_idle_time=min_idle_time_ms,
            start_id="0-0",
            count=count,
        )
    except ResponseError:
        return []

    if not result or len(result) < 2:
        return []
    entries = result[1]
    messages: list[tuple[str, dict[str, str]]] = []
    for entry in entries:
        if not entry or len(entry) != 2 or entry[1] is None:
            continue
        msg_id, fields = entry
        messages.append((str(msg_id), {str(k): str(v) for k, v in fields.items()}))
    return messages


async def ack_message(redis: Redis, stream: str, group: str, message_id: str) -> None:
    """Acknowledge successful processing of a stream message."""
    await redis.xack(stream, group, message_id)

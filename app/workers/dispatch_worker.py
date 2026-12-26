"""Redis Streams async dispatch worker with consumer groups, pending recovery, and outbox poller."""

import asyncio
import logging
import os
import socket
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.events.streams import (
    ack_message,
    claim_stale_messages,
    ensure_consumer_group,
    read_group_messages,
)
from app.services.dispatch_service import DispatchService

logger = logging.getLogger(__name__)


async def _handle_stream_message(
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    stream: str,
    group: str,
    msg_id: str,
    fields: dict[str, str],
) -> None:
    raw_order_id = fields.get("order_id")
    if not raw_order_id:
        await ack_message(redis, stream, group, msg_id)
        return

    try:
        order_id = UUID(raw_order_id)
    except ValueError:
        logger.warning("Invalid order_id '%s' in stream message %s; acknowledging to drop", raw_order_id, msg_id)
        await ack_message(redis, stream, group, msg_id)
        return

    async with session_factory() as session:
        service = DispatchService(session, redis)
        result = await service.process_dispatch_event(order_id)
        logger.debug("Dispatch result for %s (msg=%s): %s", order_id, msg_id, result)

    await ack_message(redis, stream, group, msg_id)


async def run_dispatch_consumer(
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    consumer_name: str,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Continuously consume dispatch events from Redis Streams and recover stale pending messages."""
    settings = get_settings()
    stream = settings.DISPATCH_STREAM_NAME
    group = settings.DISPATCH_CONSUMER_GROUP

    await ensure_consumer_group(redis, stream, group)
    logger.info("Dispatch consumer '%s' started on stream '%s' (group='%s')", consumer_name, stream, group)

    loop_counter = 0
    while stop_event is None or not stop_event.is_set():
        try:
            # Periodically recover stale pending messages from crashed workers
            if loop_counter % 5 == 0:
                stale = await claim_stale_messages(
                    redis,
                    stream=stream,
                    group=group,
                    consumer=consumer_name,
                    min_idle_time_ms=settings.DISPATCH_CLAIM_IDLE_MS,
                    count=20,
                )
                for msg_id, fields in stale:
                    await _handle_stream_message(
                        session_factory, redis, stream, group, msg_id, fields
                    )

            messages = await read_group_messages(
                redis,
                stream=stream,
                group=group,
                consumer=consumer_name,
                count=20,
                block_ms=1000,
            )
            for msg_id, fields in messages:
                await _handle_stream_message(
                    session_factory, redis, stream, group, msg_id, fields
                )

            loop_counter += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in dispatch consumer '%s'", consumer_name)
            await asyncio.sleep(1.0)


async def run_outbox_poller(
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    stop_event: asyncio.Event | None = None,
    poll_seconds: float = 2.0,
) -> None:
    """Periodically publish due RETRY_WAIT / un-enqueued PENDING dispatch jobs to Redis Stream."""
    logger.info("Dispatch outbox/retry poller started (interval=%.1fs)", poll_seconds)
    while stop_event is None or not stop_event.is_set():
        try:
            async with session_factory() as session:
                service = DispatchService(session, redis)
                count = await service.enqueue_due_outbox_jobs()
                if count > 0:
                    logger.info("Re-enqueued %d due dispatch job(s) from outbox", count)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in dispatch outbox poller")
        await asyncio.sleep(poll_seconds)


def build_consumer_name(index: int = 0) -> str:
    return f"worker-{socket.gethostname()}-{os.getpid()}-{index}"

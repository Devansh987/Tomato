"""Background worker marking riders silent for 60s offline and re-dispatching their pending offers."""

import asyncio
import logging

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.services.dispatch_service import DispatchService
from app.services.rider_service import RiderService

logger = logging.getLogger(__name__)


async def run_offline_rider_worker(
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    stop_event: asyncio.Event | None = None,
) -> None:
    settings = get_settings()
    interval = settings.OFFLINE_RIDER_POLL_SECONDS
    logger.info(
        "Offline rider worker started (interval=%.1fs, timeout=%ds)",
        interval,
        settings.RIDER_OFFLINE_SECONDS,
    )

    while stop_event is None or not stop_event.is_set():
        try:
            async with session_factory() as session:
                rider_service = RiderService(session, redis)
                offline_ids = await rider_service.mark_stale_riders_offline()
                if offline_ids:
                    dispatch_service = DispatchService(session, redis)
                    await dispatch_service.cancel_offers_for_offline_riders(offline_ids)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in offline rider worker")
        await asyncio.sleep(interval)

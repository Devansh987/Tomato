"""Background worker expiring unanswered delivery offers after 30s and re-dispatching orders."""

import asyncio
import logging

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.services.dispatch_service import DispatchService

logger = logging.getLogger(__name__)


async def run_offer_expiry_worker(
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    stop_event: asyncio.Event | None = None,
) -> None:
    settings = get_settings()
    interval = settings.OFFER_EXPIRY_POLL_SECONDS
    logger.info("Offer expiry worker started (interval=%.1fs)", interval)

    while stop_event is None or not stop_event.is_set():
        try:
            async with session_factory() as session:
                service = DispatchService(session, redis)
                await service.expire_due_offers()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in offer expiry worker")
        await asyncio.sleep(interval)

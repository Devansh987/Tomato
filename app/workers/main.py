"""Unified background worker process entrypoint.

Run via:
    python -m app.workers.main
"""

import asyncio
import logging
import signal

from app.core.config import get_settings
from app.core.database import close_engine, get_session_factory
from app.core.logging import configure_logging
from app.core.redis import close_redis, get_redis_client
from app.workers.dispatch_worker import (
    build_consumer_name,
    run_dispatch_consumer,
    run_outbox_poller,
)
from app.workers.offer_expiry_worker import run_offer_expiry_worker
from app.workers.offline_rider_worker import run_offline_rider_worker

logger = logging.getLogger(__name__)


async def main() -> None:
    settings = get_settings()
    configure_logging(
        level=settings.LOG_LEVEL,
        json_format=(settings.APP_ENV == "production"),
    )

    session_factory = get_session_factory()
    redis = get_redis_client()
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            # Windows event loops do not support add_signal_handler
            pass

    tasks: list[asyncio.Task] = []
    for idx in range(settings.DISPATCH_WORKER_CONCURRENCY):
        name = build_consumer_name(idx)
        tasks.append(
            asyncio.create_task(
                run_dispatch_consumer(session_factory, redis, name, stop_event),
                name=f"dispatch-consumer-{idx}",
            )
        )

    tasks.append(
        asyncio.create_task(
            run_outbox_poller(session_factory, redis, stop_event, poll_seconds=2.0),
            name="dispatch-outbox-poller",
        )
    )
    tasks.append(
        asyncio.create_task(
            run_offer_expiry_worker(session_factory, redis, stop_event),
            name="offer-expiry-worker",
        )
    )
    tasks.append(
        asyncio.create_task(
            run_offline_rider_worker(session_factory, redis, stop_event),
            name="offline-rider-worker",
        )
    )

    logger.info("Started %d background worker tasks", len(tasks))
    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        logger.info("Stopping Tomato worker tasks...")
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await close_redis()
        await close_engine()
        logger.info("Tomato worker shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())

"""Tomato FastAPI application entrypoint."""

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api import (
    auth,
    evaluation,
    health,
    orders,
    payments,
    restaurants,
    riders,
    support,
    tracking,
)
from app.core.config import get_settings
from app.core.database import close_engine, get_engine
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.redis import close_redis, get_redis_client
from app.events.streams import ensure_consumer_group

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(
        level=settings.LOG_LEVEL,
        json_format=(settings.APP_ENV == "production"),
    )
    logger.info("Starting %s v%s (env=%s)", settings.APP_NAME, __version__, settings.APP_ENV)

    # Warm up engine and ensure Redis stream consumer group exists
    get_engine()
    try:
        redis = get_redis_client()
        await ensure_consumer_group(
            redis,
            settings.DISPATCH_STREAM_NAME,
            settings.DISPATCH_CONSUMER_GROUP,
        )
    except Exception:
        logger.warning("Redis unavailable during startup; readiness probe will reflect status", exc_info=True)

    yield

    logger.info("Shutting down %s", settings.APP_NAME)
    await close_redis()
    await close_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.APP_NAME,
        version=__version__,
        description=(
            "High-scale food delivery and intelligent rider dispatch backend handling "
            "50,000+ orders/day with Redis GEO location tracking, Redis Streams async dispatch, "
            "PostgreSQL row-level locking, HMAC-signed payment webhooks, SSE tracking, "
            "and grounded AI customer support."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.2f}"
        return response

    register_exception_handlers(app)

    # Register routers
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(restaurants.router)
    app.include_router(orders.router)
    app.include_router(payments.router)
    app.include_router(riders.router)
    app.include_router(tracking.router)
    app.include_router(support.router)
    app.include_router(evaluation.router)

    return app


app = create_app()

"""Shared pytest fixtures supporting real PostgreSQL+Redis Testcontainers and local fallback."""

import hashlib
import hmac
import json
import os
import time
from collections.abc import AsyncGenerator
from pathlib import Path

import fakeredis.aioredis
import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.database import Base, get_db_session, set_database_override
from app.core.redis import set_redis_override
from app.main import create_app
import app.models  # noqa: F401


def sign_webhook_header(secret: str, raw_body: bytes, timestamp: int | None = None) -> str:
    ts = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return f"t={ts},v1={digest}"


def _use_testcontainers() -> bool:
    return os.environ.get("USE_TESTCONTAINERS", "0").lower() in ("1", "true", "yes")


@pytest.fixture(scope="session")
def testcontainers_urls():
    """Start PostgreSQL + Redis containers once per session when USE_TESTCONTAINERS=1."""
    if not _use_testcontainers():
        yield None
        return

    from testcontainers.postgres import PostgresContainer
    from testcontainers.redis import RedisContainer

    with PostgresContainer("postgres:16-alpine") as pg, RedisContainer("redis:7-alpine") as rds:
        pg_url = pg.get_connection_url().replace("psycopg2", "asyncpg")
        if not pg_url.startswith("postgresql+asyncpg://"):
            pg_url = pg_url.replace("postgresql://", "postgresql+asyncpg://", 1)
        redis_host = rds.get_container_host_ip()
        redis_port = rds.get_exposed_port(6379)
        redis_url = f"redis://{redis_host}:{redis_port}/0"
        yield {"db_url": pg_url, "redis_url": redis_url}


@pytest_asyncio.fixture()
async def test_env(tmp_path: Path, testcontainers_urls, monkeypatch):
    """Provide isolated async DB engine, session factory, Redis client, and FastAPI app."""
    monkeypatch.setenv("EVAL_MODE", "true")
    monkeypatch.setenv("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
    monkeypatch.setenv("RIDER_OFFLINE_SECONDS", "60")
    monkeypatch.setenv("OFFER_EXPIRY_SECONDS", "30")
    get_settings.cache_clear()

    if testcontainers_urls is not None:
        from redis.asyncio import Redis as AsyncRedis

        engine = create_async_engine(testcontainers_urls["db_url"], poolclass=NullPool)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        redis_client = AsyncRedis.from_url(testcontainers_urls["redis_url"], decode_responses=True)
        await redis_client.flushdb()
    else:
        db_file = tmp_path / "tomato_test.db"
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{db_file.as_posix()}",
            poolclass=NullPool,
            connect_args={"timeout": 30},
        )
        from sqlalchemy import event

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)

    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    set_database_override(engine, session_factory)
    set_redis_override(redis_client)

    app = create_app()

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    from app.core.dependencies import get_redis as dep_get_redis

    async def _override_get_redis():
        return redis_client

    app.dependency_overrides[get_db_session] = _override_get_db
    app.dependency_overrides[dep_get_redis] = _override_get_redis

    yield {
        "app": app,
        "engine": engine,
        "session_factory": session_factory,
        "redis": redis_client,
        "is_postgres": testcontainers_urls is not None,
    }

    await redis_client.aclose()
    await engine.dispose()
    get_settings.cache_clear()


@pytest_asyncio.fixture()
async def client(test_env) -> AsyncGenerator[httpx.AsyncClient, None]:
    transport = httpx.ASGITransport(app=test_env["app"])
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


async def create_paid_order(
    client: httpx.AsyncClient,
    customer_token: str,
    restaurant_id: str,
    menu_item_id: str,
    restaurant_token: str | None = None,
    idempotency_key: str | None = None,
    quantity: int = 1,
    accept: bool = False,
    ready: bool = False,
) -> dict:
    """Helper to place an order, send signed payment.succeeded webhook, and optionally advance status."""
    import uuid

    idem = idempotency_key or f"idem-{uuid.uuid4().hex}"
    resp = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer_token}",
            "Idempotency-Key": idem,
        },
        json={
            "restaurant_id": restaurant_id,
            "items": [{"menu_item_id": menu_item_id, "quantity": quantity}],
            "delivery_address": "123 Tomato Street",
            "delivery_latitude": 30.9050,
            "delivery_longitude": 75.8600,
        },
    )
    assert resp.status_code in (200, 201), resp.text
    order = resp.json()

    raw_body = json.dumps(
        {
            "id": f"pay-evt-{uuid.uuid4().hex}",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": float(order["total_amount"])},
        }
    ).encode("utf-8")
    sig = sign_webhook_header("whsec_aiopen_r2_test", raw_body)
    wh_resp = await client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert wh_resp.status_code == 200, wh_resp.text

    if (accept or ready) and restaurant_token:
        acc = await client.post(
            f"/api/orders/{order['id']}/status",
            headers={"Authorization": f"Bearer {restaurant_token}"},
            json={"status": "ACCEPTED"},
        )
        assert acc.status_code == 200, acc.text
        order = acc.json()

    if ready and restaurant_token:
        rdy = await client.post(
            f"/api/orders/{order['id']}/status",
            headers={"Authorization": f"Bearer {restaurant_token}"},
            json={"status": "READY"},
        )
        assert rdy.status_code == 200, rdy.text
        order = rdy.json()

    return order

"""Rider location service backed by Redis GEO with minimal PostgreSQL writes."""

import logging
import time
from datetime import datetime, timezone
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.redis import (
    RIDERS_GEO_KEY,
    RIDERS_LAST_SEEN_KEY,
    RIDERS_ONLINE_SET_KEY,
    rider_meta_key,
)
from app.events.pubsub import publish_order_event
from app.models.base import UserRole
from app.models.rider import Rider
from app.models.user import User
from app.repositories.dispatch_repo import DispatchRepository
from app.repositories.rider_repo import RiderRepository
from app.schemas.rider import RiderLocationResponse, RiderLocationUpdate
from app.services.eta_service import ETAService

logger = logging.getLogger(__name__)


def _to_unix_timestamp(ts: datetime | float | None) -> float:
    if ts is None:
        return time.time()
    if isinstance(ts, (int, float)):
        return float(ts)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.timestamp()


class RiderService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.riders = RiderRepository(session)
        self.dispatch = DispatchRepository(session)

    async def get_rider(self, rider_id: UUID, actor: User) -> Rider:
        rider = await self.riders.get_by_id(rider_id)
        if rider is None:
            raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")
        if actor.role != UserRole.ADMIN and rider.user_id != actor.id:
            raise ForbiddenError("You are not authorized to view this rider profile")
        return rider

    async def update_location(
        self,
        rider_id: UUID,
        payload: RiderLocationUpdate,
        actor: User,
    ) -> RiderLocationResponse:
        rider = await self.riders.get_by_id(rider_id)
        if rider is None:
            raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")
        if actor.role != UserRole.ADMIN and rider.user_id != actor.id:
            raise ForbiddenError("You can only update your own rider location")

        rider_key = str(rider.id)
        meta_key = rider_meta_key(rider_key)
        last_seen_unix = _to_unix_timestamp(payload.timestamp)
        settings = get_settings()
        is_online = (time.time() - last_seen_unix) <= settings.RIDER_OFFLINE_SECONDS

        # Check previous online state in Redis to avoid writing to PostgreSQL on every ping
        was_online_flag = await self.redis.hget(meta_key, "is_online")

        pipe = self.redis.pipeline(transaction=True)
        if is_online:
            pipe.geoadd(RIDERS_GEO_KEY, (payload.longitude, payload.latitude, rider_key))
            pipe.zadd(RIDERS_LAST_SEEN_KEY, {rider_key: last_seen_unix})
            pipe.sadd(RIDERS_ONLINE_SET_KEY, rider_key)
        else:
            pipe.zrem(RIDERS_GEO_KEY, rider_key)
            pipe.zrem(RIDERS_LAST_SEEN_KEY, rider_key)
            pipe.srem(RIDERS_ONLINE_SET_KEY, rider_key)

        pipe.hset(
            meta_key,
            mapping={
                "lat": str(payload.latitude),
                "lng": str(payload.longitude),
                "last_seen": str(last_seen_unix),
                "is_online": "1" if is_online else "0",
                "capacity": str(rider.capacity),
            },
        )
        await pipe.execute()

        # Only touch PostgreSQL if online/offline status transitioned (never on every 5s ping!)
        desired_online_str = "1" if is_online else "0"
        if was_online_flag != desired_online_str or rider.is_online != is_online:
            rider.is_online = is_online
            rider.last_seen_at = datetime.fromtimestamp(last_seen_unix, tz=timezone.utc)
            await self.session.commit()

        # Fan out live rider location + ETA to active order SSE tracking channels
        active_order_ids = await self.dispatch.list_active_order_ids_for_rider(rider.id)
        if active_order_ids:
            eta_service = ETAService(self.session, self.redis)
            for order_id in active_order_ids:
                await publish_order_event(
                    self.redis,
                    str(order_id),
                    "rider_location",
                    {
                        "rider_id": rider_key,
                        "latitude": payload.latitude,
                        "longitude": payload.longitude,
                        "last_seen_unix": last_seen_unix,
                    },
                )
                eta = await eta_service.calculate_eta(order_id)
                if eta is not None:
                    await publish_order_event(
                        self.redis,
                        str(order_id),
                        "eta",
                        eta.model_dump(mode="json"),
                    )

        return RiderLocationResponse(
            rider_id=rider.id,
            latitude=payload.latitude,
            longitude=payload.longitude,
            last_seen_unix=last_seen_unix,
            is_online=is_online,
        )

    async def get_live_location(self, rider_id: UUID) -> dict[str, float | bool] | None:
        """Read latest rider location and online freshness directly from Redis."""
        meta = await self.redis.hgetall(rider_meta_key(str(rider_id)))
        if not meta or "lat" not in meta or "lng" not in meta:
            return None
        last_seen = float(meta.get("last_seen", 0.0))
        settings = get_settings()
        is_fresh = (time.time() - last_seen) <= settings.RIDER_OFFLINE_SECONDS
        return {
            "latitude": float(meta["lat"]),
            "longitude": float(meta["lng"]),
            "last_seen_unix": last_seen,
            "is_online": is_fresh and meta.get("is_online") == "1",
        }

    async def is_rider_online(self, rider_id: UUID) -> bool:
        """Check Redis last-seen timestamp to guarantee silent riders (>60s) are offline."""
        settings = get_settings()
        score = await self.redis.zscore(RIDERS_LAST_SEEN_KEY, str(rider_id))
        if score is None:
            return False
        return (time.time() - float(score)) <= settings.RIDER_OFFLINE_SECONDS

    async def find_nearby_online_riders(
        self,
        latitude: float,
        longitude: float,
        radius_km: float | None = None,
        count: int = 200,
    ) -> list[tuple[UUID, float]]:
        """Query Redis GEOSEARCH for online riders ordered by ascending distance."""
        settings = get_settings()
        search_radius = radius_km or settings.DISPATCH_SEARCH_RADIUS_KM
        cutoff = time.time() - settings.RIDER_OFFLINE_SECONDS

        try:
            raw_results = await self.redis.geosearch(
                name=RIDERS_GEO_KEY,
                longitude=longitude,
                latitude=latitude,
                radius=search_radius,
                unit="km",
                sort="ASC",
                count=count,
                withdist=True,
            )
        except Exception:
            logger.exception("Redis GEOSEARCH failed")
            return []

        if not raw_results:
            return []

        candidates_raw: list[tuple[str, float]] = []
        for entry in raw_results:
            member, dist = entry
            candidates_raw.append((str(member), float(dist)))

        # Batch-verify last-seen freshness via pipelined ZSCORE
        pipe = self.redis.pipeline(transaction=False)
        for member, _dist in candidates_raw:
            pipe.zscore(RIDERS_LAST_SEEN_KEY, member)
        scores = await pipe.execute()

        fresh_riders: list[tuple[UUID, float]] = []
        for (member, dist), score in zip(candidates_raw, scores):
            if score is None or float(score) < cutoff:
                continue
            try:
                fresh_riders.append((UUID(member), dist))
            except ValueError:
                continue
        return fresh_riders

    async def mark_stale_riders_offline(self) -> list[UUID]:
        """Find riders silent >= RIDER_OFFLINE_SECONDS in Redis and mark them offline."""
        settings = get_settings()
        cutoff = time.time() - settings.RIDER_OFFLINE_SECONDS
        stale_members = await self.redis.zrangebyscore(
            RIDERS_LAST_SEEN_KEY, min="-inf", max=cutoff
        )
        if not stale_members:
            return []

        pipe = self.redis.pipeline(transaction=True)
        stale_uuids: list[UUID] = []
        for member in stale_members:
            pipe.zrem(RIDERS_GEO_KEY, member)
            pipe.zrem(RIDERS_LAST_SEEN_KEY, member)
            pipe.srem(RIDERS_ONLINE_SET_KEY, member)
            pipe.hset(rider_meta_key(str(member)), "is_online", "0")
            try:
                stale_uuids.append(UUID(str(member)))
            except ValueError:
                continue
        await pipe.execute()

        if stale_uuids:
            await self.riders.mark_offline_batch(stale_uuids)
            await self.session.commit()
            logger.info("Marked %d silent rider(s) offline", len(stale_uuids))
        return stale_uuids

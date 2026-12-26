"""Real-time Server-Sent Events (SSE) tracking service backed by Redis Pub/Sub."""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.redis import order_track_channel, rider_meta_key
from app.models.base import OrderStatus
from app.repositories.dispatch_repo import DispatchRepository
from app.repositories.order_repo import OrderRepository
from app.services.eta_service import ETAService

logger = logging.getLogger(__name__)


def format_sse(event: str, data: dict, event_id: str | None = None) -> str:
    """Serialize an event dictionary into compliant SSE wire format."""
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, default=str)}")
    return "\n".join(lines) + "\n\n"


class TrackingService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.orders = OrderRepository(session)
        self.dispatch = DispatchRepository(session)
        self.eta_service = ETAService(session, redis)

    async def build_initial_snapshot(self, order_id: UUID) -> list[tuple[str, dict]]:
        """Assemble initial SSE snapshot events from authoritative DB and Redis state."""
        order = await self.orders.get_by_id(order_id)
        if order is None:
            return []

        events: list[tuple[str, dict]] = [
            (
                "order_status",
                {
                    "order_id": str(order.id),
                    "status": order.status.value,
                    "updated_at": order.updated_at.isoformat(),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        ]

        assignment = await self.dispatch.get_latest_assignment_for_order(order.id)
        if assignment is not None:
            events.append(
                (
                    "assignment",
                    {
                        "order_id": str(order.id),
                        "assignment_id": str(assignment.id),
                        "rider_id": str(assignment.rider_id),
                        "status": assignment.status.value,
                        "assigned_at": assignment.assigned_at.isoformat(),
                    },
                )
            )
            meta = await self.redis.hgetall(rider_meta_key(str(assignment.rider_id)))
            if meta and "lat" in meta and "lng" in meta:
                events.append(
                    (
                        "rider_location",
                        {
                            "order_id": str(order.id),
                            "rider_id": str(assignment.rider_id),
                            "latitude": float(meta["lat"]),
                            "longitude": float(meta["lng"]),
                            "last_seen_unix": float(meta.get("last_seen", 0.0)),
                        },
                    )
                )

        eta = await self.eta_service.calculate_eta(order.id)
        if eta is not None:
            events.append(("eta", eta.model_dump(mode="json")))

        return events

    async def stream_order_events(
        self,
        order_id: UUID,
        max_events: int | None = None,
    ) -> AsyncGenerator[str, None]:
        """Yield initial order snapshot followed by live Redis Pub/Sub SSE updates."""
        settings = get_settings()
        sent_count = 0

        snapshot = await self.build_initial_snapshot(order_id)
        is_terminal = False
        for event_name, payload in snapshot:
            sent_count += 1
            yield format_sse(event_name, payload, event_id=f"{order_id}:{sent_count}")
            if event_name == "order_status" and payload.get("status") in (
                OrderStatus.DELIVERED.value,
                OrderStatus.CANCELLED.value,
            ):
                is_terminal = True
            if max_events is not None and sent_count >= max_events:
                return

        if is_terminal:
            return

        channel = order_track_channel(str(order_id))
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(channel)
        try:
            heartbeat = settings.SSE_HEARTBEAT_SECONDS
            while True:
                try:
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=heartbeat,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("Error reading Redis pubsub for order %s", order_id, exc_info=True)
                    await asyncio.sleep(1.0)
                    continue

                if message is None:
                    yield ": keepalive\n\n"
                    continue

                raw_data = message.get("data")
                if not raw_data:
                    continue
                try:
                    envelope = json.loads(raw_data)
                except (TypeError, ValueError):
                    continue

                event_name = str(envelope.get("event", "update"))
                event_data = envelope.get("data", {})
                if isinstance(event_data, dict):
                    event_data.setdefault("order_id", str(order_id))
                    if "timestamp" in envelope:
                        event_data.setdefault("timestamp", envelope["timestamp"])

                sent_count += 1
                yield format_sse(event_name, event_data, event_id=f"{order_id}:{sent_count}")

                if event_name == "order_status" and event_data.get("status") in (
                    OrderStatus.DELIVERED.value,
                    OrderStatus.CANCELLED.value,
                ):
                    return
                if max_events is not None and sent_count >= max_events:
                    return
        finally:
            try:
                await pubsub.unsubscribe(channel)
                await pubsub.aclose()
            except Exception:
                pass

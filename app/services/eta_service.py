"""ETA calculation service combining restaurant prep time and real-time rider coordinates."""

from datetime import timedelta
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.redis import rider_meta_key
from app.models.base import OrderStatus, ensure_utc, utcnow
from app.repositories.order_repo import OrderRepository
from app.schemas.tracking import ETAResponse
from app.utils.geo import estimate_travel_minutes, haversine_km


class ETAService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.orders = OrderRepository(session)

    async def calculate_eta(self, order_id: UUID) -> ETAResponse | None:
        order = await self.orders.get_by_id(order_id)
        if order is None:
            return None

        settings = get_settings()
        now = utcnow()

        if order.status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
            return ETAResponse(
                order_id=order.id,
                status=order.status,
                eta_minutes=0.0 if order.status == OrderStatus.DELIVERED else None,
                estimated_arrival_at=order.delivered_at if order.status == OrderStatus.DELIVERED else None,
                calculation_source="terminal_status",
            )

        restaurant = order.restaurant
        if restaurant is None:
            return ETAResponse(
                order_id=order.id,
                status=order.status,
                eta_minutes=None,
                estimated_arrival_at=None,
                calculation_source="unavailable_restaurant_data",
            )

        rest_to_cust_km = haversine_km(
            restaurant.latitude,
            restaurant.longitude,
            order.delivery_latitude,
            order.delivery_longitude,
        )
        rider_to_rest_km: float | None = None
        rider_to_cust_km: float | None = None

        # Fetch live rider coordinates from Redis if assigned
        rider_lat: float | None = None
        rider_lng: float | None = None
        if order.assigned_rider_id is not None:
            meta = await self.redis.hgetall(rider_meta_key(str(order.assigned_rider_id)))
            if meta and "lat" in meta and "lng" in meta:
                rider_lat = float(meta["lat"])
                rider_lng = float(meta["lng"])
            elif order.assigned_rider is not None:
                rider_lat = order.assigned_rider.last_latitude
                rider_lng = order.assigned_rider.last_longitude

        speed = settings.AVERAGE_RIDER_SPEED_KMPH
        prep_minutes = restaurant.avg_prep_minutes or settings.DEFAULT_PREP_MINUTES

        if order.status == OrderStatus.PICKED_UP:
            if rider_lat is not None and rider_lng is not None:
                rider_to_cust_km = haversine_km(
                    rider_lat,
                    rider_lng,
                    order.delivery_latitude,
                    order.delivery_longitude,
                )
                eta_minutes = round(estimate_travel_minutes(rider_to_cust_km, speed), 1)
                source = "live_rider_to_customer"
            else:
                eta_minutes = round(estimate_travel_minutes(rest_to_cust_km, speed), 1)
                source = "restaurant_to_customer_fallback"
        elif order.status == OrderStatus.READY:
            if rider_lat is not None and rider_lng is not None:
                rider_to_rest_km = haversine_km(
                    rider_lat,
                    rider_lng,
                    restaurant.latitude,
                    restaurant.longitude,
                )
                eta_minutes = round(
                    estimate_travel_minutes(rider_to_rest_km, speed)
                    + 2.0  # pickup handoff buffer
                    + estimate_travel_minutes(rest_to_cust_km, speed),
                    1,
                )
                source = "live_rider_pickup_and_delivery"
            else:
                # No rider assigned yet — return honest estimate with buffer
                eta_minutes = round(estimate_travel_minutes(rest_to_cust_km, speed) + 5.0, 1)
                source = "awaiting_rider_assignment_estimate"
        else:
            # PLACED or ACCEPTED: include remaining prep time estimate
            elapsed_min = 0.0
            if order.accepted_at is not None:
                elapsed_min = max(0.0, (now - ensure_utc(order.accepted_at)).total_seconds() / 60.0)
            remaining_prep = max(2.0, prep_minutes - elapsed_min)
            eta_minutes = round(
                remaining_prep + estimate_travel_minutes(rest_to_cust_km, speed) + 3.0,
                1,
            )
            source = "prep_plus_delivery_estimate"

        estimated_at = now + timedelta(minutes=eta_minutes)
        return ETAResponse(
            order_id=order.id,
            status=order.status,
            eta_minutes=eta_minutes,
            estimated_arrival_at=estimated_at,
            distance_to_restaurant_km=round(rider_to_rest_km, 3) if rider_to_rest_km is not None else None,
            distance_to_customer_km=round(
                rider_to_cust_km if rider_to_cust_km is not None else rest_to_cust_km, 3
            ),
            calculation_source=source,
        )

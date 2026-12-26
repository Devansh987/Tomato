"""Evaluation seeding service creating real DB actors, JWT tokens, and Redis GEO locations."""

import math
import time
import uuid
from datetime import datetime, timezone

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import (
    RIDERS_GEO_KEY,
    RIDERS_LAST_SEEN_KEY,
    RIDERS_ONLINE_SET_KEY,
    rider_meta_key,
)
from app.core.security import create_access_token, hash_password
from app.models.base import UserRole
from app.models.restaurant import MenuItem, Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.schemas.evaluation import (
    EvalActorsRequest,
    EvalActorsResponse,
    EvalRiderActor,
    EvalSimpleActor,
)
from decimal import Decimal


class EvaluationService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis

    async def seed_actors(self, payload: EvalActorsRequest) -> EvalActorsResponse:
        batch_id = uuid.uuid4().hex[:8]
        # Hash one default password once per batch for fast bulk seeding (still real bcrypt hash!)
        default_hashed_pw = hash_password(f"eval-{batch_id}-pass")
        now_unix = time.time()
        now_dt = datetime.fromtimestamp(now_unix, tz=timezone.utc)

        base_lat = payload.near.lat
        base_lng = payload.near.lng

        rider_results: list[EvalRiderActor] = []
        restaurant_results: list[EvalSimpleActor] = []
        customer_results: list[EvalSimpleActor] = []

        pipe = self.redis.pipeline(transaction=False)

        # 1. Seed Riders around `near` in a deterministic spiral so distance ordering is well-defined
        for i in range(payload.riders):
            angle = i * 0.65
            radius_deg = 0.002 * math.sqrt(i + 1)  # ~0.2km to ~2km around center
            lat = max(-89.9, min(89.9, base_lat + radius_deg * math.sin(angle)))
            lng = max(-179.9, min(179.9, base_lng + radius_deg * math.cos(angle)))

            user = User(
                email=f"eval-rider-{batch_id}-{i}@tomato.local",
                hashed_password=default_hashed_pw,
                full_name=f"Eval Rider {i + 1}",
                role=UserRole.RIDER,
                is_active=True,
            )
            self.session.add(user)
            await self.session.flush()

            rider = Rider(
                user_id=user.id,
                vehicle_type="BIKE",
                capacity=payload.rider_capacity,
                active_order_count=0,
                is_online=True,
                last_latitude=lat,
                last_longitude=lng,
                last_seen_at=now_dt,
            )
            self.session.add(rider)
            await self.session.flush()

            rider_key = str(rider.id)
            pipe.geoadd(RIDERS_GEO_KEY, (lng, lat, rider_key))
            pipe.zadd(RIDERS_LAST_SEEN_KEY, {rider_key: now_unix})
            pipe.sadd(RIDERS_ONLINE_SET_KEY, rider_key)
            pipe.hset(
                rider_meta_key(rider_key),
                mapping={
                    "lat": str(lat),
                    "lng": str(lng),
                    "last_seen": str(now_unix),
                    "is_online": "1",
                    "capacity": str(payload.rider_capacity),
                },
            )

            token = create_access_token(
                subject=user.id,
                role=UserRole.RIDER.value,
                actor_id=rider.id,
                email=user.email,
            )
            rider_results.append(
                EvalRiderActor(id=rider.id, token=token, capacity=rider.capacity)
            )

        # 2. Seed Restaurants + default menu items
        for i in range(payload.restaurants):
            angle = i * 0.9
            radius_deg = 0.0015 * math.sqrt(i + 1)
            lat = max(-89.9, min(89.9, base_lat + radius_deg * math.sin(angle)))
            lng = max(-179.9, min(179.9, base_lng + radius_deg * math.cos(angle)))

            owner = User(
                email=f"eval-rest-{batch_id}-{i}@tomato.local",
                hashed_password=default_hashed_pw,
                full_name=f"Eval Restaurant Owner {i + 1}",
                role=UserRole.RESTAURANT,
                is_active=True,
            )
            self.session.add(owner)
            await self.session.flush()

            restaurant = Restaurant(
                owner_id=owner.id,
                name=f"Eval Kitchen {i + 1}",
                address=f"Sector {i + 1}, Tomato City",
                latitude=lat,
                longitude=lng,
                avg_prep_minutes=10.0,
                is_open=True,
            )
            self.session.add(restaurant)
            await self.session.flush()

            # Default menu item so orders can be placed immediately
            self.session.add(
                MenuItem(
                    restaurant_id=restaurant.id,
                    name=f"Signature Meal {i + 1}",
                    price=Decimal("200.00"),
                    is_available=True,
                )
            )

            token = create_access_token(
                subject=owner.id,
                role=UserRole.RESTAURANT.value,
                actor_id=restaurant.id,
                email=owner.email,
            )
            restaurant_results.append(EvalSimpleActor(id=restaurant.id, token=token))

        # 3. Seed Customers
        for i in range(payload.customers):
            customer = User(
                email=f"eval-cust-{batch_id}-{i}@tomato.local",
                hashed_password=default_hashed_pw,
                full_name=f"Eval Customer {i + 1}",
                role=UserRole.CUSTOMER,
                is_active=True,
            )
            self.session.add(customer)
            await self.session.flush()

            token = create_access_token(
                subject=customer.id,
                role=UserRole.CUSTOMER.value,
                actor_id=customer.id,
                email=customer.email,
            )
            customer_results.append(EvalSimpleActor(id=customer.id, token=token))

        await self.session.commit()
        if payload.riders > 0:
            await pipe.execute()

        return EvalActorsResponse(
            riders=rider_results,
            restaurants=restaurant_results,
            customers=customer_results,
        )

"""Concurrency-safe async dispatch engine using PostgreSQL row locks and Redis GEO/Streams."""

import logging
from datetime import timedelta
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    GoneError,
    NotFoundError,
)
from app.events.pubsub import publish_order_event, publish_rider_event
from app.events.streams import publish_dispatch_event
from app.models.base import (
    AssignmentStatus,
    DispatchJobStatus,
    OfferStatus,
    OrderStatus,
    UserRole,
    ensure_utc,
    utcnow,
)
from app.models.dispatch import DeliveryAssignment, DeliveryOffer, DispatchJob
from app.models.rider import Rider
from app.models.user import User
from app.repositories.dispatch_repo import DispatchRepository
from app.repositories.order_repo import OrderRepository
from app.repositories.restaurant_repo import RestaurantRepository
from app.repositories.rider_repo import RiderRepository
from app.schemas.rider import OfferActionResponse, RiderOfferItem, RiderOffersListResponse
from app.services.eta_service import ETAService
from app.services.rider_service import RiderService
from sqlalchemy import select, update

logger = logging.getLogger(__name__)


class DispatchService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.orders = OrderRepository(session)
        self.restaurants = RestaurantRepository(session)
        self.riders = RiderRepository(session)
        self.dispatch = DispatchRepository(session)
        self.rider_service = RiderService(session, redis)

    async def process_dispatch_event(self, order_id: UUID) -> dict:
        """Idempotently dispatch a READY order to the nearest eligible online rider.

        Guarantees:
        - At most one active PENDING offer per order (FOR UPDATE + partial unique index).
        - Offline riders (>60s silent in Redis) never receive offers.
        - Riders at capacity (active_order_count + pending_offers >= capacity) are skipped.
        - Duplicate queue messages are harmless no-ops.
        - Retries with exponential backoff when no eligible rider is currently available.
        """
        settings = get_settings()
        now = utcnow()

        # 1. Lock order row and dispatch job row in consistent lock order (order -> job)
        order = await self.orders.get_by_id(order_id, for_update=True)
        if order is None:
            return {"status": "ignored", "reason": "order_not_found"}

        job = await self.dispatch.get_job_by_order_id(order.id, for_update=True)
        if order.status != OrderStatus.READY:
            if job is not None and job.status not in (
                DispatchJobStatus.ASSIGNED,
                DispatchJobStatus.CANCELLED,
            ):
                job.status = DispatchJobStatus.CANCELLED
                await self.session.commit()
            return {"status": "ignored", "reason": f"order_status_{order.status.value}"}

        # 2. Check if already actively assigned
        active_assignment = await self.dispatch.get_active_assignment_for_order(order.id)
        if active_assignment is not None:
            if job is not None:
                job.status = DispatchJobStatus.ASSIGNED
                await self.session.commit()
            return {"status": "already_assigned", "assignment_id": str(active_assignment.id)}

        # 3. Ensure dispatch job exists
        if job is None:
            job = DispatchJob(
                order_id=order.id,
                status=DispatchJobStatus.PENDING,
                attempt=0,
                round_number=1,
                excluded_rider_ids=[],
                ready_at=order.ready_at or now,
                next_retry_at=now,
            )
            self.session.add(job)
            await self.session.flush()

        # 4. Check if a non-expired PENDING offer already exists (idempotency guard)
        existing_offer = await self.dispatch.get_active_offer_for_order(order.id)
        if existing_offer is not None:
            if ensure_utc(existing_offer.expires_at) > now:
                return {
                    "status": "already_offered",
                    "offer_id": str(existing_offer.id),
                    "rider_id": str(existing_offer.rider_id),
                }
            # Expire stale offer right here so dispatch proceeds immediately
            existing_offer.status = OfferStatus.EXPIRED
            existing_offer.responded_at = now
            excluded = set(job.excluded_rider_ids or [])
            excluded.add(str(existing_offer.rider_id))
            job.excluded_rider_ids = list(excluded)

        # 5. Fetch restaurant coordinates for GEOSEARCH
        restaurant = await self.restaurants.get_by_id(order.restaurant_id)
        if restaurant is None:
            job.status = DispatchJobStatus.EXHAUSTED
            job.last_error = "restaurant_not_found"
            await self.session.commit()
            return {"status": "error", "reason": "restaurant_not_found"}

        excluded_ids = set(str(x) for x in (job.excluded_rider_ids or []))
        radius = (
            settings.DISPATCH_SEARCH_RADIUS_KM
            if job.round_number == 1
            else settings.DISPATCH_MAX_SEARCH_RADIUS_KM
        )

        nearby = await self.rider_service.find_nearby_online_riders(
            latitude=restaurant.latitude,
            longitude=restaurant.longitude,
            radius_km=radius,
            count=200,
        )

        # 6. Iterate candidates in ascending distance order; lock with SKIP LOCKED to avoid deadlocks
        selected_rider_id: UUID | None = None
        selected_distance_km: float | None = None

        for candidate_id, distance_km in nearby:
            if str(candidate_id) in excluded_ids:
                continue

            # Re-check online freshness strictly in Redis
            if not await self.rider_service.is_rider_online(candidate_id):
                continue

            rider = await self.riders.get_by_id_skip_locked(candidate_id)
            if rider is None:
                continue  # Locked by another worker handling another order; skip to next nearest
            if not rider.is_online:
                continue
            if rider.active_order_count >= rider.capacity:
                continue

            pending_count = await self.dispatch.count_pending_offers_for_rider(rider.id)
            if rider.active_order_count + pending_count >= rider.capacity:
                continue

            selected_rider_id = rider.id
            selected_distance_km = distance_km
            break

        # 7. No eligible rider found -> retry with exponential backoff
        if selected_rider_id is None:
            attempt_next = job.attempt + 1
            job.attempt = attempt_next
            backoff = min(
                settings.DISPATCH_BASE_BACKOFF_SECONDS * (2 ** min(attempt_next - 1, 6)),
                settings.DISPATCH_MAX_BACKOFF_SECONDS,
            )

            # If we excluded riders in this round and hit empty, advance round to re-try after backoff
            if excluded_ids and job.round_number < settings.DISPATCH_MAX_ROUNDS:
                job.round_number += 1
                job.excluded_rider_ids = []
                job.status = DispatchJobStatus.RETRY_WAIT
                job.next_retry_at = now + timedelta(seconds=backoff)
                job.last_error = "all_candidates_tried_retrying_new_round"
            elif job.round_number >= settings.DISPATCH_MAX_ROUNDS and not nearby:
                job.status = DispatchJobStatus.RETRY_WAIT
                job.next_retry_at = now + timedelta(seconds=settings.DISPATCH_MAX_BACKOFF_SECONDS)
                job.last_error = "no_online_riders_available"
            else:
                job.status = DispatchJobStatus.RETRY_WAIT
                job.next_retry_at = now + timedelta(seconds=backoff)
                job.last_error = "no_eligible_rider_with_capacity"

            await self.session.commit()
            return {
                "status": "retry_scheduled",
                "attempt": job.attempt,
                "backoff_seconds": backoff,
                "reason": job.last_error,
            }

        # 8. Atomically create the DeliveryOffer (DB partial unique index guarantees one PENDING/order)
        order_id_str = str(order.id)
        rider_id_str = str(selected_rider_id)
        attempt_num = job.attempt + 1
        expires_at = now + timedelta(seconds=settings.OFFER_EXPIRY_SECONDS)
        offer = DeliveryOffer(
            order_id=order.id,
            rider_id=selected_rider_id,
            status=OfferStatus.PENDING,
            attempt_number=attempt_num,
            distance_km=round(selected_distance_km, 3) if selected_distance_km is not None else None,
            expires_at=expires_at,
        )
        self.session.add(offer)
        job.attempt = attempt_num
        job.status = DispatchJobStatus.OFFERED
        job.dispatched_at = now
        job.next_retry_at = None
        job.last_error = None

        try:
            await self.session.flush()
            offer_id_val = offer.id
            offer_distance = offer.distance_km
            job.current_offer_id = offer_id_val
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            # Another concurrent worker beat us to creating the PENDING offer for this order
            return {"status": "already_offered_race", "order_id": order_id_str}

        # 9. Publish notifications
        await publish_rider_event(
            self.redis,
            rider_id_str,
            "offer_created",
            {
                "offer_id": str(offer_id_val),
                "order_id": order_id_str,
                "distance_km": offer_distance,
                "expires_at": expires_at.isoformat(),
            },
        )
        await publish_order_event(
            self.redis,
            order_id_str,
            "dispatch_offer",
            {
                "offer_id": str(offer_id_val),
                "rider_id": rider_id_str,
                "attempt": attempt_num,
                "expires_at": expires_at.isoformat(),
            },
        )

        logger.info(
            "Offered order %s to rider %s (offer=%s, dist=%.2fkm, attempt=%d)",
            order_id_str,
            rider_id_str,
            offer_id_val,
            offer_distance or 0.0,
            attempt_num,
        )
        return {
            "status": "offered",
            "offer_id": str(offer_id_val),
            "order_id": order_id_str,
            "rider_id": rider_id_str,
            "distance_km": offer_distance,
            "expires_at": expires_at.isoformat(),
        }

    async def list_rider_offers(self, rider_id: UUID, actor: User) -> RiderOffersListResponse:
        rider = await self.riders.get_by_id(rider_id)
        if rider is None:
            raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")
        if actor.role != UserRole.ADMIN and rider.user_id != actor.id:
            raise ForbiddenError("You can only view your own offers")

        # Do not expose offers to offline riders
        if not rider.is_online:
            return RiderOffersListResponse(offers=[])

        offers = await self.dispatch.list_pending_offers_for_rider(rider_id)
        return RiderOffersListResponse(
            offers=[
                RiderOfferItem(offer_id=offer.id, order_id=offer.order_id)
                for offer in offers
            ]
        )

    async def accept_offer(
        self,
        rider_id: UUID,
        offer_id: UUID,
        actor: User,
    ) -> OfferActionResponse:
        """Atomically accept a delivery offer with strict PostgreSQL locking & constraints."""
        now = utcnow()

        # Lock offer first, then order, then rider (canonical lock order prevents deadlocks)
        offer = await self.dispatch.get_offer_by_id(offer_id, for_update=True)
        if offer is None:
            raise NotFoundError("Offer not found", code="OFFER_NOT_FOUND")

        rider_check = await self.riders.get_by_id(rider_id)
        if rider_check is None:
            raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")
        if actor.role != UserRole.ADMIN and rider_check.user_id != actor.id:
            raise ForbiddenError("You can only accept offers addressed to you")
        if offer.rider_id != rider_id:
            raise ForbiddenError("Offer does not belong to this rider", code="OFFER_OWNERSHIP_MISMATCH")

        if offer.status == OfferStatus.ACCEPTED:
            raise ConflictError("Offer has already been accepted", code="OFFER_ALREADY_ACCEPTED")
        if offer.status == OfferStatus.EXPIRED or (
            offer.status == OfferStatus.PENDING and ensure_utc(offer.expires_at) <= now
        ):
            offer.status = OfferStatus.EXPIRED
            offer.responded_at = now
            job = await self.dispatch.get_job_by_order_id(offer.order_id, for_update=True)
            if job is not None and job.status == DispatchJobStatus.OFFERED:
                excluded = set(str(x) for x in (job.excluded_rider_ids or []))
                excluded.add(str(offer.rider_id))
                job.excluded_rider_ids = list(excluded)
                job.status = DispatchJobStatus.PENDING
                job.next_retry_at = now
            await self.session.commit()
            raise GoneError("Offer has expired", code="OFFER_EXPIRED")
        if offer.status != OfferStatus.PENDING:
            raise ConflictError(
                f"Offer is no longer pending (status={offer.status.value})",
                code="OFFER_NOT_PENDING",
            )

        # Lock order and ensure it is still READY and unassigned
        order = await self.orders.get_by_id(offer.order_id, for_update=True)
        if order is None:
            raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")
        if order.status != OrderStatus.READY:
            offer.status = OfferStatus.CANCELLED
            offer.responded_at = now
            await self.session.commit()
            raise ConflictError(
                f"Order is not assignable in status {order.status.value}",
                code="ORDER_NOT_READY",
            )

        existing_assignment = await self.dispatch.get_active_assignment_for_order(
            order.id, for_update=True
        )
        if existing_assignment is not None:
            offer.status = OfferStatus.CANCELLED
            offer.responded_at = now
            await self.session.commit()
            raise ConflictError(
                "Order has already been assigned to another rider",
                code="ORDER_ALREADY_ASSIGNED",
            )

        # Lock rider row and atomically verify capacity & online status
        rider = await self.riders.get_by_id(rider_id, for_update=True)
        if rider is None:
            raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")
        if not rider.is_online:
            raise ConflictError("Offline riders cannot accept offers", code="RIDER_OFFLINE")
        if rider.active_order_count >= rider.capacity:
            raise ConflictError(
                "Rider capacity reached; cannot accept additional orders",
                code="RIDER_CAPACITY_EXCEEDED",
            )

        # Atomically claim the offer (prevents two racing accept calls from both succeeding)
        claim_offer = await self.session.execute(
            update(DeliveryOffer)
            .where(DeliveryOffer.id == offer_id, DeliveryOffer.status == OfferStatus.PENDING)
            .values(status=OfferStatus.ACCEPTED, responded_at=now)
        )
        if claim_offer.rowcount != 1:
            await self.session.rollback()
            raise ConflictError("Offer has already been accepted or modified", code="OFFER_ALREADY_ACCEPTED")

        # Atomically reserve rider capacity at the database level (works on PG & SQLite even under heavy races)
        reserve_rider = await self.session.execute(
            update(Rider)
            .where(
                Rider.id == rider_id,
                Rider.is_online.is_(True),
                Rider.active_order_count < Rider.capacity,
            )
            .values(active_order_count=Rider.active_order_count + 1)
        )
        if reserve_rider.rowcount != 1:
            await self.session.rollback()
            rider_now = await self.riders.get_by_id(rider_id)
            if rider_now is not None and not rider_now.is_online:
                raise ConflictError("Offline riders cannot accept offers", code="RIDER_OFFLINE")
            raise ConflictError(
                "Rider capacity reached; cannot accept additional orders",
                code="RIDER_CAPACITY_EXCEEDED",
            )

        # Cancel any other pending offers for this order (defensive safeguard)
        await self.session.execute(
            update(DeliveryOffer)
            .where(
                DeliveryOffer.order_id == order.id,
                DeliveryOffer.id != offer_id,
                DeliveryOffer.status == OfferStatus.PENDING,
            )
            .values(status=OfferStatus.CANCELLED, responded_at=now)
        )

        order_id_val = order.id
        assignment = DeliveryAssignment(
            order_id=order_id_val,
            rider_id=rider_id,
            offer_id=offer_id,
            status=AssignmentStatus.ACTIVE,
            assigned_at=now,
        )
        self.session.add(assignment)
        order.assigned_rider_id = rider_id

        job = await self.dispatch.get_job_by_order_id(order_id_val, for_update=True)
        if job is not None:
            job.status = DispatchJobStatus.ASSIGNED
            job.current_offer_id = offer_id

        try:
            await self.session.flush()
            assignment_id_val = assignment.id
            assignment_status_val = assignment.status
            assigned_at_val = assignment.assigned_at
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError(
                "Concurrent assignment or capacity constraint conflict",
                code="ASSIGNMENT_CONFLICT",
            ) from exc

        rider_counts = (
            await self.session.execute(
                select(Rider.active_order_count, Rider.capacity).where(Rider.id == rider_id)
            )
        ).one()
        active_count, rider_cap = int(rider_counts[0]), int(rider_counts[1])

        # Publish real-time assignment and updated ETA events
        await publish_order_event(
            self.redis,
            str(order_id_val),
            "assignment",
            {
                "assignment_id": str(assignment_id_val),
                "rider_id": str(rider_id),
                "offer_id": str(offer_id),
                "status": assignment_status_val.value,
                "assigned_at": assigned_at_val.isoformat(),
            },
        )
        eta_service = ETAService(self.session, self.redis)
        eta = await eta_service.calculate_eta(order_id_val)
        if eta is not None:
            await publish_order_event(self.redis, str(order_id_val), "eta", eta.model_dump(mode="json"))

        logger.info(
            "Assigned order %s to rider %s (assignment=%s, load=%d/%d)",
            order_id_val,
            rider_id,
            assignment_id_val,
            active_count,
            rider_cap,
        )
        return OfferActionResponse(
            offer_id=offer_id,
            order_id=order_id_val,
            rider_id=rider_id,
            offer_status=OfferStatus.ACCEPTED,
            assignment_id=assignment_id_val,
            assignment_status=assignment_status_val,
            rider_active_order_count=active_count,
            rider_capacity=rider_cap,
            assigned_at=assigned_at_val,
        )

    async def reject_offer(
        self,
        rider_id: UUID,
        offer_id: UUID,
        actor: User,
    ) -> OfferActionResponse:
        settings = get_settings()
        now = utcnow()

        offer = await self.dispatch.get_offer_by_id(offer_id, for_update=True)
        if offer is None:
            raise NotFoundError("Offer not found", code="OFFER_NOT_FOUND")
        rider = await self.riders.get_by_id(rider_id)
        if rider is None:
            raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")
        if actor.role != UserRole.ADMIN and rider.user_id != actor.id:
            raise ForbiddenError("You can only reject offers addressed to you")
        if offer.rider_id != rider_id:
            raise ForbiddenError("Offer does not belong to this rider")
        if offer.status != OfferStatus.PENDING:
            raise ConflictError(f"Offer is not pending (status={offer.status.value})")

        offer.status = OfferStatus.REJECTED
        offer.responded_at = now

        job = await self.dispatch.get_job_by_order_id(offer.order_id, for_update=True)
        if job is not None and job.status == DispatchJobStatus.OFFERED:
            excluded = set(str(x) for x in (job.excluded_rider_ids or []))
            excluded.add(str(rider_id))
            job.excluded_rider_ids = list(excluded)
            job.status = DispatchJobStatus.PENDING
            job.next_retry_at = now

        await self.session.commit()

        try:
            await publish_dispatch_event(
                self.redis,
                settings.DISPATCH_STREAM_NAME,
                str(offer.order_id),
                reason="offer_rejected",
            )
        except Exception:
            logger.warning("Failed to enqueue immediate re-dispatch after rejection for order %s", offer.order_id)

        return OfferActionResponse(
            offer_id=offer.id,
            order_id=offer.order_id,
            rider_id=rider_id,
            offer_status=offer.status,
        )

    async def expire_due_offers(self) -> int:
        """Expire all PENDING offers past expires_at and re-enqueue their orders for dispatch."""
        settings = get_settings()
        now = utcnow()
        expired_offers = await self.dispatch.list_expired_pending_offers(now=now, limit=100)
        if not expired_offers:
            return 0

        order_ids_to_redispatch: list[UUID] = []
        for offer in expired_offers:
            offer.status = OfferStatus.EXPIRED
            offer.responded_at = now
            job = await self.dispatch.get_job_by_order_id(offer.order_id, for_update=True)
            if job is not None and job.status == DispatchJobStatus.OFFERED:
                excluded = set(str(x) for x in (job.excluded_rider_ids or []))
                excluded.add(str(offer.rider_id))
                job.excluded_rider_ids = list(excluded)
                job.status = DispatchJobStatus.PENDING
                job.next_retry_at = now
                order_ids_to_redispatch.append(offer.order_id)

        await self.session.commit()

        for order_id in order_ids_to_redispatch:
            try:
                await publish_dispatch_event(
                    self.redis,
                    settings.DISPATCH_STREAM_NAME,
                    str(order_id),
                    reason="offer_expired",
                )
            except Exception:
                logger.warning("Failed to re-enqueue expired order %s; outbox will recover", order_id)

        logger.info("Expired %d offers and re-enqueued %d orders", len(expired_offers), len(order_ids_to_redispatch))
        return len(expired_offers)

    async def cancel_offers_for_offline_riders(self, offline_rider_ids: list[UUID]) -> int:
        """Cancel pending offers held by riders who just went offline and re-dispatch."""
        if not offline_rider_ids:
            return 0
        settings = get_settings()
        now = utcnow()
        pending = await self.dispatch.list_pending_offers_for_riders(offline_rider_ids)
        if not pending:
            return 0

        to_redispatch: list[UUID] = []
        for offer in pending:
            offer.status = OfferStatus.EXPIRED
            offer.responded_at = now
            job = await self.dispatch.get_job_by_order_id(offer.order_id, for_update=True)
            if job is not None and job.status == DispatchJobStatus.OFFERED:
                job.status = DispatchJobStatus.PENDING
                job.next_retry_at = now
                to_redispatch.append(offer.order_id)

        await self.session.commit()

        for order_id in to_redispatch:
            try:
                await publish_dispatch_event(
                    self.redis,
                    settings.DISPATCH_STREAM_NAME,
                    str(order_id),
                    reason="rider_went_offline",
                )
            except Exception:
                logger.warning("Failed to re-enqueue order %s after rider went offline", order_id)

        return len(pending)

    async def enqueue_due_outbox_jobs(self) -> int:
        """Recover PENDING or due RETRY_WAIT dispatch jobs and publish to Redis Stream."""
        settings = get_settings()
        now = utcnow()
        due_jobs = await self.dispatch.list_due_jobs(now=now, limit=100)
        if not due_jobs:
            return 0

        count = 0
        for job in due_jobs:
            try:
                await publish_dispatch_event(
                    self.redis,
                    settings.DISPATCH_STREAM_NAME,
                    str(job.order_id),
                    reason="outbox_retry",
                )
                count += 1
            except Exception:
                logger.warning("Failed to enqueue outbox job for order %s", job.order_id)
        return count

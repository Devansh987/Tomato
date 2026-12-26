"""Dispatch job, delivery offer, and delivery assignment repository."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import AssignmentStatus, DispatchJobStatus, OfferStatus, utcnow
from app.models.dispatch import DeliveryAssignment, DeliveryOffer, DispatchJob


class DispatchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_job_by_order_id(self, order_id: UUID, for_update: bool = False) -> DispatchJob | None:
        stmt = select(DispatchJob).where(DispatchJob.order_id == order_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_due_jobs(self, now: datetime, limit: int = 50) -> list[DispatchJob]:
        stmt = (
            select(DispatchJob)
            .where(
                DispatchJob.status.in_([DispatchJobStatus.PENDING, DispatchJobStatus.RETRY_WAIT]),
                (DispatchJob.next_retry_at.is_(None)) | (DispatchJob.next_retry_at <= now),
            )
            .order_by(DispatchJob.ready_at.asc())
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def get_offer_by_id(self, offer_id: UUID, for_update: bool = False) -> DeliveryOffer | None:
        stmt = select(DeliveryOffer).where(DeliveryOffer.id == offer_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_active_offer_for_order(self, order_id: UUID) -> DeliveryOffer | None:
        stmt = select(DeliveryOffer).where(
            DeliveryOffer.order_id == order_id,
            DeliveryOffer.status == OfferStatus.PENDING,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_pending_offers_for_rider(self, rider_id: UUID) -> list[DeliveryOffer]:
        now = utcnow()
        stmt = (
            select(DeliveryOffer)
            .where(
                DeliveryOffer.rider_id == rider_id,
                DeliveryOffer.status == OfferStatus.PENDING,
                DeliveryOffer.expires_at > now,
            )
            .order_by(DeliveryOffer.created_at.asc())
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def list_offers_for_order(self, order_id: UUID) -> list[DeliveryOffer]:
        stmt = (
            select(DeliveryOffer)
            .where(DeliveryOffer.order_id == order_id)
            .order_by(DeliveryOffer.created_at.asc())
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def count_pending_offers_for_rider(self, rider_id: UUID) -> int:
        now = utcnow()
        stmt = select(func.count(DeliveryOffer.id)).where(
            DeliveryOffer.rider_id == rider_id,
            DeliveryOffer.status == OfferStatus.PENDING,
            DeliveryOffer.expires_at > now,
        )
        return int((await self.session.execute(stmt)).scalar_one())

    async def list_expired_pending_offers(
        self, now: datetime, limit: int = 100
    ) -> list[DeliveryOffer]:
        stmt = (
            select(DeliveryOffer)
            .where(
                DeliveryOffer.status == OfferStatus.PENDING,
                DeliveryOffer.expires_at <= now,
            )
            .order_by(DeliveryOffer.expires_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def list_pending_offers_for_riders(
        self, rider_ids: list[UUID]
    ) -> list[DeliveryOffer]:
        if not rider_ids:
            return []
        stmt = (
            select(DeliveryOffer)
            .where(
                DeliveryOffer.rider_id.in_(rider_ids),
                DeliveryOffer.status == OfferStatus.PENDING,
            )
            .with_for_update(skip_locked=True)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def get_active_assignment_for_order(
        self, order_id: UUID, for_update: bool = False
    ) -> DeliveryAssignment | None:
        stmt = select(DeliveryAssignment).where(
            DeliveryAssignment.order_id == order_id,
            DeliveryAssignment.status.in_([AssignmentStatus.ACTIVE, AssignmentStatus.PICKED_UP]),
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_latest_assignment_for_order(self, order_id: UUID) -> DeliveryAssignment | None:
        stmt = (
            select(DeliveryAssignment)
            .where(DeliveryAssignment.order_id == order_id)
            .order_by(DeliveryAssignment.assigned_at.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_active_order_ids_for_rider(self, rider_id: UUID) -> list[UUID]:
        stmt = select(DeliveryAssignment.order_id).where(
            DeliveryAssignment.rider_id == rider_id,
            DeliveryAssignment.status.in_([AssignmentStatus.ACTIVE, AssignmentStatus.PICKED_UP]),
        )
        return list((await self.session.execute(stmt)).scalars().all())

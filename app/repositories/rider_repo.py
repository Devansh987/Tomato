"""Rider repository with row-level locking support."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import utcnow
from app.models.rider import Rider


class RiderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, rider_id: UUID, for_update: bool = False) -> Rider | None:
        stmt = select(Rider).where(Rider.id == rider_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_by_id_skip_locked(self, rider_id: UUID) -> Rider | None:
        stmt = select(Rider).where(Rider.id == rider_id).with_for_update(skip_locked=True)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_by_user_id(self, user_id: UUID) -> Rider | None:
        stmt = select(Rider).where(Rider.user_id == user_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def create(self, rider: Rider) -> Rider:
        self.session.add(rider)
        await self.session.flush()
        return rider

    async def mark_online_batch(self, rider_ids: list[UUID]) -> None:
        if not rider_ids:
            return
        stmt = (
            update(Rider)
            .where(Rider.id.in_(rider_ids))
            .values(is_online=True, last_seen_at=utcnow())
        )
        await self.session.execute(stmt)

    async def mark_offline_batch(self, rider_ids: list[UUID]) -> None:
        if not rider_ids:
            return
        stmt = (
            update(Rider)
            .where(Rider.id.in_(rider_ids))
            .values(is_online=False)
        )
        await self.session.execute(stmt)

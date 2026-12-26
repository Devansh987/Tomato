"""Order, idempotency, and status history repository."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.order import IdempotencyRecord, Order, OrderStatusHistory


class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, order_id: UUID, for_update: bool = False) -> Order | None:
        if for_update:
            stmt = select(Order).where(Order.id == order_id).with_for_update()
            return (await self.session.execute(stmt)).scalar_one_or_none()

        stmt = (
            select(Order)
            .where(Order.id == order_id)
            .execution_options(populate_existing=True)
            .options(
                selectinload(Order.items),
                selectinload(Order.status_history),
                selectinload(Order.payment),
                selectinload(Order.restaurant),
                selectinload(Order.assigned_rider),
            )
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_idempotency_record(
        self, user_id: UUID, key: str
    ) -> IdempotencyRecord | None:
        stmt = select(IdempotencyRecord).where(
            IdempotencyRecord.user_id == user_id,
            IdempotencyRecord.idempotency_key == key,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_for_customer(self, customer_id: UUID, limit: int = 50) -> list[Order]:
        stmt = (
            select(Order)
            .where(Order.customer_id == customer_id)
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def list_for_restaurant(self, restaurant_id: UUID, limit: int = 50) -> list[Order]:
        stmt = (
            select(Order)
            .where(Order.restaurant_id == restaurant_id)
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def list_status_history(self, order_id: UUID) -> list[OrderStatusHistory]:
        stmt = (
            select(OrderStatusHistory)
            .where(OrderStatusHistory.order_id == order_id)
            .order_by(OrderStatusHistory.created_at.asc())
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def create(self, order: Order) -> Order:
        self.session.add(order)
        await self.session.flush()
        return order

    async def add_history(self, entry: OrderStatusHistory) -> OrderStatusHistory:
        self.session.add(entry)
        await self.session.flush()
        return entry

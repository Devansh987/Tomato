"""Payment and webhook idempotency repository."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payment import Payment, ProcessedWebhookEvent


class PaymentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_order_id(self, order_id: UUID, for_update: bool = False) -> Payment | None:
        stmt = select(Payment).where(Payment.order_id == order_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_processed_event(self, event_id: str) -> ProcessedWebhookEvent | None:
        stmt = select(ProcessedWebhookEvent).where(ProcessedWebhookEvent.event_id == event_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def create_payment(self, payment: Payment) -> Payment:
        self.session.add(payment)
        await self.session.flush()
        return payment

    async def record_webhook_event(self, event: ProcessedWebhookEvent) -> ProcessedWebhookEvent:
        self.session.add(event)
        await self.session.flush()
        return event

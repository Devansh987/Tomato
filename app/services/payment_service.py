"""Payment webhook verification, replay protection, and transactional processing."""

import logging
from decimal import Decimal
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.security import verify_webhook_signature
from app.events.pubsub import publish_order_event
from app.models.base import PaymentStatus, utcnow
from app.models.payment import Payment, ProcessedWebhookEvent
from app.repositories.order_repo import OrderRepository
from app.repositories.payment_repo import PaymentRepository
from app.schemas.payment import PaymentWebhookPayload, PaymentWebhookResponse
from redis.asyncio import Redis

logger = logging.getLogger(__name__)


class PaymentService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.orders = OrderRepository(session)
        self.payments = PaymentRepository(session)

    async def handle_webhook(
        self,
        raw_body: bytes,
        signature_header: str | None,
    ) -> PaymentWebhookResponse:
        # 1. Verify HMAC-SHA256 signature and timestamp tolerance using raw bytes
        sig_timestamp = verify_webhook_signature(signature_header, raw_body)

        # 2. Parse and validate webhook JSON
        try:
            payload = PaymentWebhookPayload.model_validate_json(raw_body)
        except Exception as exc:
            raise ValidationAppError(
                f"Invalid webhook payload: {exc}",
                code="INVALID_WEBHOOK_PAYLOAD",
            ) from exc

        # 3. Parse order UUID
        try:
            order_uuid = UUID(payload.data.order_id)
        except ValueError as exc:
            raise ValidationAppError(
                "data.order_id must be a valid UUID",
                code="INVALID_ORDER_ID",
            ) from exc

        # 4. Idempotency / replay protection check
        existing_event = await self.payments.get_processed_event(payload.id)
        if existing_event is not None:
            payment = await self.payments.get_by_order_id(order_uuid)
            current_status = payment.status if payment else PaymentStatus.PENDING
            return PaymentWebhookResponse(
                status="already_processed",
                event_id=payload.id,
                order_id=str(order_uuid),
                payment_status=current_status,
                idempotent=True,
            )

        # 5. Lock order row and verify order + amount transactionally
        order = await self.orders.get_by_id(order_uuid, for_update=True)
        if order is None:
            raise NotFoundError(f"Order {order_uuid} not found", code="ORDER_NOT_FOUND")

        expected_amount = Decimal(str(order.total_amount)).quantize(Decimal("0.01"))
        provided_amount = Decimal(str(payload.data.amount)).quantize(Decimal("0.01"))
        if provided_amount != expected_amount:
            raise ValidationAppError(
                f"Payment amount mismatch: expected {expected_amount}, received {provided_amount}",
                code="PAYMENT_AMOUNT_MISMATCH",
                details={
                    "expected_amount": str(expected_amount),
                    "received_amount": str(provided_amount),
                },
            )

        # 6. Lock or create payment record
        payment = await self.payments.get_by_order_id(order_uuid, for_update=True)
        if payment is None:
            payment = Payment(
                order_id=order_uuid,
                amount=expected_amount,
                currency=order.currency,
                status=PaymentStatus.PENDING,
            )
            await self.payments.create_payment(payment)

        if payload.type == "payment.succeeded":
            if payment.status == PaymentStatus.SUCCEEDED:
                # Payment already succeeded via a different event ID; still record event idempotently
                pass
            else:
                payment.status = PaymentStatus.SUCCEEDED
                payment.paid_at = utcnow()
                payment.provider_event_id = payload.id
                payment.failure_reason = None
        elif payload.type == "payment.failed":
            if payment.status == PaymentStatus.SUCCEEDED:
                raise ConflictError(
                    "Cannot mark an already succeeded payment as failed",
                    code="PAYMENT_ALREADY_SUCCEEDED",
                )
            payment.status = PaymentStatus.FAILED
            payment.provider_event_id = payload.id
            payment.failure_reason = payload.data.failure_reason or "Payment failed"

        # 7. Store processed webhook event ID inside the exact same transaction
        processed = ProcessedWebhookEvent(
            event_id=payload.id,
            event_type=payload.type,
            order_id=order_uuid,
            signature_timestamp=sig_timestamp,
            payload=payload.model_dump(mode="json"),
        )
        self.session.add(processed)

        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            # Concurrent duplicate webhook event won the unique constraint race
            existing_after = await self.payments.get_processed_event(payload.id)
            if existing_after is not None:
                refetched = await self.payments.get_by_order_id(order_uuid)
                return PaymentWebhookResponse(
                    status="already_processed",
                    event_id=payload.id,
                    order_id=str(order_uuid),
                    payment_status=refetched.status if refetched else PaymentStatus.PENDING,
                    idempotent=True,
                )
            raise

        # 8. Notify real-time tracking subscribers
        await publish_order_event(
            self.redis,
            str(order_uuid),
            "payment_updated",
            {
                "payment_status": payment.status.value,
                "amount": str(payment.amount),
                "event_id": payload.id,
            },
        )

        logger.info(
            "Processed payment webhook %s (%s) for order %s -> %s",
            payload.id,
            payload.type,
            order_uuid,
            payment.status.value,
        )
        return PaymentWebhookResponse(
            status="processed",
            event_id=payload.id,
            order_id=str(order_uuid),
            payment_status=payment.status,
            idempotent=False,
        )

    async def get_payment_by_order(self, order_id: UUID) -> Payment:
        payment = await self.payments.get_by_order_id(order_id)
        if payment is None:
            raise NotFoundError("Payment record not found", code="PAYMENT_NOT_FOUND")
        return payment

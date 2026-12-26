"""Payment webhook and payment query API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request

from app.core.dependencies import (
    get_current_user,
    get_order_service,
    get_payment_service,
)
from app.models.user import User
from app.schemas.payment import (
    PaymentResponse,
    PaymentWebhookPayload,
    PaymentWebhookResponse,
)
from app.services.order_service import OrderService
from app.services.payment_service import PaymentService

router = APIRouter(prefix="/api/payments", tags=["Payments"])


@router.post(
    "/webhook",
    response_model=PaymentWebhookResponse,
    summary="Receive HMAC-SHA256 signed payment webhook events",
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "schema": PaymentWebhookPayload.model_json_schema(),
                }
            },
            "required": True,
        }
    },
)
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    service: PaymentService = Depends(get_payment_service),
) -> PaymentWebhookResponse:
    raw_body = await request.body()
    return await service.handle_webhook(raw_body=raw_body, signature_header=x_signature)


@router.get(
    "/order/{order_id}",
    response_model=PaymentResponse,
    summary="Get payment status for an order",
)
async def get_order_payment(
    order_id: UUID,
    current_user: User = Depends(get_current_user),
    order_service: OrderService = Depends(get_order_service),
    payment_service: PaymentService = Depends(get_payment_service),
) -> PaymentResponse:
    await order_service.verify_order_access(order_id, current_user)
    payment = await payment_service.get_payment_by_order(order_id)
    return PaymentResponse.model_validate(payment)

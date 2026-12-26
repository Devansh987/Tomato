"""Payment webhook and payment status schemas."""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.base import PaymentStatus


class PaymentWebhookData(BaseModel):
    order_id: str = Field(min_length=1)
    amount: Decimal = Field(ge=0)
    failure_reason: str | None = None


class PaymentWebhookPayload(BaseModel):
    id: str = Field(min_length=1, max_length=255)
    type: Literal["payment.succeeded", "payment.failed"]
    data: PaymentWebhookData


class PaymentWebhookResponse(BaseModel):
    status: str
    event_id: str
    order_id: str
    payment_status: PaymentStatus
    idempotent: bool = False


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order_id: UUID
    amount: Decimal
    currency: str
    status: PaymentStatus
    provider_event_id: str | None = None
    failure_reason: str | None = None
    paid_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

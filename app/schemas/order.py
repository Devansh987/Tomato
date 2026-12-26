"""Order creation, status update, and detail schemas."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.base import AssignmentStatus, OrderStatus, PaymentStatus, UserRole


class OrderItemCreate(BaseModel):
    menu_item_id: UUID
    quantity: int = Field(ge=1, le=50)


class OrderCreate(BaseModel):
    restaurant_id: UUID
    items: list[OrderItemCreate] = Field(min_length=1, max_length=100)
    delivery_address: str = Field(min_length=1, max_length=300)
    delivery_latitude: float = Field(ge=-90, le=90)
    delivery_longitude: float = Field(ge=-180, le=180)
    notes: str | None = Field(default=None, max_length=500)


class OrderStatusUpdate(BaseModel):
    status: OrderStatus
    reason: str | None = Field(default=None, max_length=500)


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    menu_item_id: UUID | None = None
    item_name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal


class OrderPaymentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: PaymentStatus
    amount: Decimal
    currency: str
    provider_event_id: str | None = None
    paid_at: datetime | None = None


class OrderAssignmentSummary(BaseModel):
    assignment_id: UUID
    rider_id: UUID
    rider_name: str | None = None
    status: AssignmentStatus
    assigned_at: datetime
    picked_up_at: datetime | None = None
    completed_at: datetime | None = None
    rider_latitude: float | None = None
    rider_longitude: float | None = None


class OrderStatusHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    from_status: OrderStatus | None = None
    to_status: OrderStatus
    changed_by_role: UserRole | None = None
    reason: str | None = None
    created_at: datetime


class OrderResponse(BaseModel):
    id: UUID
    customer_id: UUID
    restaurant_id: UUID
    status: OrderStatus
    subtotal_amount: Decimal
    delivery_fee: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    currency: str
    delivery_address: str
    delivery_latitude: float
    delivery_longitude: float
    notes: str | None = None
    items: list[OrderItemResponse] = Field(default_factory=list)
    payment: OrderPaymentSummary | None = None
    assignment: OrderAssignmentSummary | None = None
    status_history: list[OrderStatusHistoryItem] = Field(default_factory=list)
    accepted_at: datetime | None = None
    ready_at: datetime | None = None
    picked_up_at: datetime | None = None
    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None
    estimated_delivery_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

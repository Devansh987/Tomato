"""Import all ORM models so Alembic and SQLAlchemy metadata discover every table."""

from app.models.base import (
    AssignmentStatus,
    DelayReason,
    DispatchJobStatus,
    OfferStatus,
    OrderStatus,
    PaymentStatus,
    UserRole,
)
from app.models.dispatch import DeliveryAssignment, DeliveryOffer, DispatchJob
from app.models.order import IdempotencyRecord, Order, OrderItem, OrderStatusHistory
from app.models.payment import Payment, ProcessedWebhookEvent
from app.models.restaurant import MenuItem, Restaurant
from app.models.rider import Rider
from app.models.user import User

__all__ = [
    "AssignmentStatus",
    "DelayReason",
    "DeliveryAssignment",
    "DeliveryOffer",
    "DispatchJob",
    "DispatchJobStatus",
    "IdempotencyRecord",
    "MenuItem",
    "OfferStatus",
    "Order",
    "OrderItem",
    "OrderStatus",
    "OrderStatusHistory",
    "Payment",
    "PaymentStatus",
    "ProcessedWebhookEvent",
    "Restaurant",
    "Rider",
    "User",
    "UserRole",
]

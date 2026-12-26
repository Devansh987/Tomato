"""Shared model mixins, enums, and cross-dialect types."""

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column


def utcnow() -> datetime:
    """Timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime) -> datetime:
    """Ensure a datetime loaded from DB (PostgreSQL aware or SQLite naive) is UTC-aware."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


JSONType = JSON().with_variant(JSONB(), "postgresql")


class UserRole(str, enum.Enum):
    CUSTOMER = "CUSTOMER"
    RESTAURANT = "RESTAURANT"
    RIDER = "RIDER"
    ADMIN = "ADMIN"


class OrderStatus(str, enum.Enum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    READY = "READY"
    PICKED_UP = "PICKED_UP"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class PaymentStatus(str, enum.Enum):
    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    REFUNDED = "REFUNDED"


class OfferStatus(str, enum.Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class AssignmentStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    PICKED_UP = "PICKED_UP"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class DispatchJobStatus(str, enum.Enum):
    PENDING = "PENDING"
    OFFERED = "OFFERED"
    RETRY_WAIT = "RETRY_WAIT"
    ASSIGNED = "ASSIGNED"
    EXHAUSTED = "EXHAUSTED"
    CANCELLED = "CANCELLED"


class DelayReason(str, enum.Enum):
    RESTAURANT_DELAY = "RESTAURANT_DELAY"
    RIDER_UNAVAILABLE = "RIDER_UNAVAILABLE"
    TRAFFIC_DELAY = "TRAFFIC_DELAY"
    DISPATCH_TIMEOUT = "DISPATCH_TIMEOUT"
    UNKNOWN = "UNKNOWN"


class UUIDPrimaryKeyMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )

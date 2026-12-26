"""Dispatch job, delivery offer, and delivery assignment models with DB-level concurrency guards."""

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import (
    AssignmentStatus,
    DispatchJobStatus,
    JSONType,
    OfferStatus,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    utcnow,
)


class DispatchJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Transactional outbox & retry state machine for dispatching one order."""

    __tablename__ = "dispatch_jobs"
    __table_args__ = (
        Index("ix_dispatch_jobs_status_retry", "status", "next_retry_at"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    status: Mapped[DispatchJobStatus] = mapped_column(
        Enum(DispatchJobStatus, name="dispatch_job_status", native_enum=False),
        nullable=False,
        default=DispatchJobStatus.PENDING,
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    round_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    current_offer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    excluded_rider_ids: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DeliveryOffer(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Rider delivery offer with 30-second expiry and unique active offer per order."""

    __tablename__ = "delivery_offers"
    __table_args__ = (
        # Guarantees at most ONE pending offer per order across all concurrent workers
        Index(
            "uq_delivery_offers_one_pending_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
            sqlite_where=text("status = 'PENDING'"),
        ),
        Index("ix_delivery_offers_rider_status_exp", "rider_id", "status", "expires_at"),
        Index("ix_delivery_offers_status_exp", "status", "expires_at"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rider_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("riders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[OfferStatus] = mapped_column(
        Enum(OfferStatus, name="offer_status", native_enum=False),
        nullable=False,
        default=OfferStatus.PENDING,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    order: Mapped["Order"] = relationship(lazy="selectin")
    rider: Mapped["Rider"] = relationship(lazy="selectin")


class DeliveryAssignment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Authoritative order-to-rider assignment with DB uniqueness preventing double assignment."""

    __tablename__ = "delivery_assignments"
    __table_args__ = (
        # Guarantees an order can NEVER have more than one active assignment
        Index(
            "uq_delivery_assignments_one_active_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status IN ('ACTIVE', 'PICKED_UP')"),
            sqlite_where=text("status IN ('ACTIVE', 'PICKED_UP')"),
        ),
        # Also prevent accepting the same offer twice
        Index("ix_delivery_assignments_rider_status", "rider_id", "status"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rider_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("riders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    offer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("delivery_offers.id", ondelete="SET NULL"),
        unique=True,
        nullable=True,
    )
    status: Mapped[AssignmentStatus] = mapped_column(
        Enum(AssignmentStatus, name="assignment_status", native_enum=False),
        nullable=False,
        default=AssignmentStatus.ACTIVE,
    )
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    rider: Mapped["Rider"] = relationship(lazy="selectin")
    order: Mapped["Order"] = relationship(lazy="selectin")

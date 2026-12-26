"""Rider location, offer listing, and offer acceptance schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.base import AssignmentStatus, OfferStatus


class RiderLocationUpdate(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    timestamp: datetime | float | None = None


class RiderLocationResponse(BaseModel):
    rider_id: UUID
    latitude: float
    longitude: float
    last_seen_unix: float
    is_online: bool


class RiderOfferItem(BaseModel):
    """Exact required shape for GET /api/riders/{id}/offers."""

    offer_id: UUID
    order_id: UUID


class RiderOffersListResponse(BaseModel):
    """Exact required response wrapper for GET /api/riders/{id}/offers."""

    offers: list[RiderOfferItem]


class OfferActionResponse(BaseModel):
    offer_id: UUID
    order_id: UUID
    rider_id: UUID
    offer_status: OfferStatus
    assignment_id: UUID | None = None
    assignment_status: AssignmentStatus | None = None
    rider_active_order_count: int | None = None
    rider_capacity: int | None = None
    assigned_at: datetime | None = None


class RiderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    vehicle_type: str
    capacity: int
    active_order_count: int
    is_online: bool
    last_latitude: float | None = None
    last_longitude: float | None = None
    last_seen_at: datetime | None = None

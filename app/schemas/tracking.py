"""Tracking and ETA schemas."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from app.models.base import OrderStatus


class ETAResponse(BaseModel):
    order_id: UUID
    status: OrderStatus
    eta_minutes: float | None = None
    estimated_arrival_at: datetime | None = None
    distance_to_restaurant_km: float | None = None
    distance_to_customer_km: float | None = None
    calculation_source: str


class TrackingEvent(BaseModel):
    event: str
    order_id: str
    timestamp: str
    data: dict[str, Any]

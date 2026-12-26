"""Real-time order tracking SSE endpoint and ETA query."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from app.core.dependencies import (
    get_current_user,
    get_current_user_sse,
    get_eta_service,
    get_order_service,
    get_tracking_service,
)
from app.core.exceptions import NotFoundError
from app.models.user import User
from app.schemas.tracking import ETAResponse
from app.services.eta_service import ETAService
from app.services.order_service import OrderService
from app.services.tracking_service import TrackingService

router = APIRouter(prefix="/api/orders", tags=["Tracking"])


@router.get(
    "/{id}/track",
    summary="Stream real-time order status, assignment, rider location, and ETA events via SSE",
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def track_order(
    id: UUID,
    max_events: int | None = Query(default=None, ge=1, le=1000, description="Optional cap on SSE events (useful for clients/tests)"),
    current_user: User = Depends(get_current_user_sse),
    order_service: OrderService = Depends(get_order_service),
    tracking_service: TrackingService = Depends(get_tracking_service),
) -> StreamingResponse:
    await order_service.verify_order_access(id, current_user)
    return StreamingResponse(
        tracking_service.stream_order_events(id, max_events=max_events),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/{id}/eta",
    response_model=ETAResponse,
    summary="Calculate current ETA for an order",
)
async def get_order_eta(
    id: UUID,
    current_user: User = Depends(get_current_user),
    order_service: OrderService = Depends(get_order_service),
    eta_service: ETAService = Depends(get_eta_service),
) -> ETAResponse:
    await order_service.verify_order_access(id, current_user)
    eta = await eta_service.calculate_eta(id)
    if eta is None:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")
    return eta

"""Order management API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response, status

from app.core.dependencies import (
    get_current_user,
    get_order_service,
    require_roles,
)
from app.core.exceptions import ValidationAppError
from app.models.base import UserRole
from app.models.user import User
from app.schemas.order import OrderCreate, OrderResponse, OrderStatusUpdate
from app.services.order_service import OrderService

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Place a new order (idempotent)",
)
async def create_order(
    payload: OrderCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_roles(UserRole.CUSTOMER)),
    service: OrderService = Depends(get_order_service),
) -> OrderResponse:
    if not idempotency_key or not idempotency_key.strip():
        raise ValidationAppError(
            "Idempotency-Key header is required",
            code="MISSING_IDEMPOTENCY_KEY",
        )
    order, is_replay = await service.create_order(payload, current_user, idempotency_key)
    if is_replay:
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotent-Replay"] = "true"
    return order


@router.post(
    "/{id}/status",
    response_model=OrderResponse,
    summary="Transition order status through the state machine",
)
async def update_order_status(
    id: UUID,
    payload: OrderStatusUpdate,
    current_user: User = Depends(get_current_user),
    service: OrderService = Depends(get_order_service),
) -> OrderResponse:
    return await service.update_status(id, payload, current_user)


@router.get(
    "/{id}",
    response_model=OrderResponse,
    summary="Retrieve full order details with payment and authorized assignment",
)
async def get_order(
    id: UUID,
    current_user: User = Depends(get_current_user),
    service: OrderService = Depends(get_order_service),
) -> OrderResponse:
    return await service.get_order_detail(id, current_user)

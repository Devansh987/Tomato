"""Grounded AI customer support endpoint."""

from fastapi import APIRouter, Depends

from app.core.dependencies import (
    get_current_user,
    get_order_service,
    get_support_service,
)
from app.models.user import User
from app.schemas.support import SupportAskRequest, SupportAskResponse
from app.services.order_service import OrderService
from app.services.support_service import SupportService

router = APIRouter(prefix="/api/support", tags=["AI Support"])


@router.post(
    "/ask",
    response_model=SupportAskResponse,
    summary="Ask grounded AI customer support about an order using real backend tools",
)
async def ask_support(
    payload: SupportAskRequest,
    current_user: User = Depends(get_current_user),
    order_service: OrderService = Depends(get_order_service),
    support_service: SupportService = Depends(get_support_service),
) -> SupportAskResponse:
    await order_service.verify_order_access(payload.order_id, current_user)
    return await support_service.ask(order_id=payload.order_id, question=payload.question)

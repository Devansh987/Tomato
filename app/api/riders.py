"""Rider location, offer listing, and offer accept/reject API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends

from app.core.dependencies import (
    get_current_user,
    get_dispatch_service,
    get_rider_service,
    require_roles,
)
from app.models.base import UserRole
from app.models.user import User
from app.schemas.rider import (
    OfferActionResponse,
    RiderLocationResponse,
    RiderLocationUpdate,
    RiderOffersListResponse,
    RiderResponse,
)
from app.services.dispatch_service import DispatchService
from app.services.rider_service import RiderService

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.get(
    "/{id}",
    response_model=RiderResponse,
    summary="Get rider profile and current capacity load",
)
async def get_rider(
    id: UUID,
    current_user: User = Depends(get_current_user),
    rider_service: RiderService = Depends(get_rider_service),
) -> RiderResponse:
    rider = await rider_service.get_rider(id, current_user)
    return RiderResponse.model_validate(rider)


@router.post(
    "/{id}/location",
    response_model=RiderLocationResponse,
    summary="Update rider live GPS location in Redis GEO",
)
async def update_rider_location(
    id: UUID,
    payload: RiderLocationUpdate,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    rider_service: RiderService = Depends(get_rider_service),
) -> RiderLocationResponse:
    return await rider_service.update_location(id, payload, current_user)


@router.get(
    "/{id}/offers",
    response_model=RiderOffersListResponse,
    summary="List active pending delivery offers for a rider",
)
async def get_rider_offers(
    id: UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    dispatch_service: DispatchService = Depends(get_dispatch_service),
) -> RiderOffersListResponse:
    return await dispatch_service.list_rider_offers(id, current_user)


@router.post(
    "/{id}/offers/{offerId}/accept",
    response_model=OfferActionResponse,
    summary="Atomically accept a delivery offer",
)
async def accept_offer(
    id: UUID,
    offerId: UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    dispatch_service: DispatchService = Depends(get_dispatch_service),
) -> OfferActionResponse:
    return await dispatch_service.accept_offer(id, offerId, current_user)


@router.post(
    "/{id}/offers/{offerId}/reject",
    response_model=OfferActionResponse,
    summary="Reject a delivery offer and trigger immediate re-dispatch",
)
async def reject_offer(
    id: UUID,
    offerId: UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    dispatch_service: DispatchService = Depends(get_dispatch_service),
) -> OfferActionResponse:
    return await dispatch_service.reject_offer(id, offerId, current_user)

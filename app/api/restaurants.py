"""Restaurant and menu API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.core.dependencies import (
    get_current_user,
    get_restaurant_service,
    require_roles,
)
from app.models.base import UserRole
from app.models.user import User
from app.schemas.restaurant import (
    MenuItemCreate,
    MenuItemResponse,
    RestaurantCreate,
    RestaurantResponse,
)
from app.services.restaurant_service import RestaurantService

router = APIRouter(prefix="/api/restaurants", tags=["Restaurants"])


@router.post(
    "",
    response_model=RestaurantResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new restaurant",
)
async def create_restaurant(
    payload: RestaurantCreate,
    current_user: User = Depends(require_roles(UserRole.RESTAURANT, UserRole.ADMIN)),
    service: RestaurantService = Depends(get_restaurant_service),
) -> RestaurantResponse:
    restaurant = await service.create_restaurant(payload, current_user)
    return RestaurantResponse.model_validate(restaurant)


@router.get("", response_model=list[RestaurantResponse], summary="List open restaurants")
async def list_restaurants(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: RestaurantService = Depends(get_restaurant_service),
) -> list[RestaurantResponse]:
    restaurants = await service.list_restaurants(limit=limit, offset=offset)
    return [RestaurantResponse.model_validate(r) for r in restaurants]


@router.get("/{restaurant_id}", response_model=RestaurantResponse, summary="Get restaurant details and menu")
async def get_restaurant(
    restaurant_id: UUID,
    service: RestaurantService = Depends(get_restaurant_service),
) -> RestaurantResponse:
    restaurant = await service.get_restaurant(restaurant_id)
    return RestaurantResponse.model_validate(restaurant)


@router.post(
    "/{restaurant_id}/menu",
    response_model=MenuItemResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a menu item to a restaurant",
)
async def add_menu_item(
    restaurant_id: UUID,
    payload: MenuItemCreate,
    current_user: User = Depends(get_current_user),
    service: RestaurantService = Depends(get_restaurant_service),
) -> MenuItemResponse:
    item = await service.add_menu_item(restaurant_id, payload, current_user)
    return MenuItemResponse.model_validate(item)

"""Restaurant and menu management service."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.base import UserRole
from app.models.restaurant import MenuItem, Restaurant
from app.models.user import User
from app.repositories.restaurant_repo import RestaurantRepository
from app.schemas.restaurant import MenuItemCreate, RestaurantCreate


class RestaurantService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = RestaurantRepository(session)

    async def create_restaurant(self, payload: RestaurantCreate, owner: User) -> Restaurant:
        if owner.role not in (UserRole.RESTAURANT, UserRole.ADMIN):
            raise ForbiddenError("Only RESTAURANT or ADMIN users can create restaurants")
        restaurant = Restaurant(
            owner_id=owner.id,
            name=payload.name.strip(),
            description=payload.description,
            address=payload.address.strip(),
            latitude=payload.latitude,
            longitude=payload.longitude,
            avg_prep_minutes=payload.avg_prep_minutes,
            is_open=payload.is_open,
        )
        await self.repo.create(restaurant)
        await self.session.commit()
        loaded = await self.repo.get_by_id(restaurant.id)
        return loaded or restaurant

    async def get_restaurant(self, restaurant_id: UUID) -> Restaurant:
        restaurant = await self.repo.get_by_id(restaurant_id)
        if restaurant is None:
            raise NotFoundError("Restaurant not found", code="RESTAURANT_NOT_FOUND")
        return restaurant

    async def list_restaurants(self, limit: int = 100, offset: int = 0) -> list[Restaurant]:
        return await self.repo.list_open(limit=limit, offset=offset)

    async def add_menu_item(
        self, restaurant_id: UUID, payload: MenuItemCreate, actor: User
    ) -> MenuItem:
        restaurant = await self.get_restaurant(restaurant_id)
        if actor.role != UserRole.ADMIN and restaurant.owner_id != actor.id:
            raise ForbiddenError("You do not own this restaurant")
        item = MenuItem(
            restaurant_id=restaurant.id,
            name=payload.name.strip(),
            description=payload.description,
            price=payload.price,
            is_available=payload.is_available,
        )
        await self.repo.create_menu_item(item)
        await self.session.commit()
        await self.session.refresh(item)
        return item

"""Restaurant and MenuItem repository."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.restaurant import MenuItem, Restaurant


class RestaurantRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, restaurant_id: UUID) -> Restaurant | None:
        stmt = (
            select(Restaurant)
            .where(Restaurant.id == restaurant_id)
            .options(selectinload(Restaurant.menu_items))
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_by_owner(self, owner_id: UUID) -> Restaurant | None:
        stmt = select(Restaurant).where(Restaurant.owner_id == owner_id).limit(1)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_open(self, limit: int = 100, offset: int = 0) -> list[Restaurant]:
        stmt = (
            select(Restaurant)
            .where(Restaurant.is_open.is_(True))
            .options(selectinload(Restaurant.menu_items))
            .offset(offset)
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def get_menu_items_by_ids(
        self, restaurant_id: UUID, item_ids: list[UUID]
    ) -> list[MenuItem]:
        stmt = select(MenuItem).where(
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.id.in_(item_ids),
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def create(self, restaurant: Restaurant) -> Restaurant:
        self.session.add(restaurant)
        await self.session.flush()
        return restaurant

    async def create_menu_item(self, item: MenuItem) -> MenuItem:
        self.session.add(item)
        await self.session.flush()
        return item

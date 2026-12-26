"""Authentication service handling registration, login, and JWT issuance."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import ConflictError, UnauthorizedError
from app.core.security import create_access_token, hash_password, verify_password
from app.models.base import UserRole
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.repositories.restaurant_repo import RestaurantRepository
from app.repositories.rider_repo import RiderRepository
from app.repositories.user_repo import UserRepository
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse, UserResponse


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.riders = RiderRepository(session)
        self.restaurants = RestaurantRepository(session)

    async def register(self, payload: RegisterRequest) -> TokenResponse:
        existing = await self.users.get_by_email(payload.email)
        if existing is not None:
            raise ConflictError("An account with this email already exists", code="EMAIL_EXISTS")

        user = User(
            email=payload.email.lower(),
            hashed_password=hash_password(payload.password),
            full_name=payload.full_name.strip(),
            phone=payload.phone,
            role=payload.role,
            is_active=True,
        )
        await self.users.create(user)

        actor_id: UUID | None = None
        if payload.role == UserRole.RIDER:
            rider = Rider(
                user_id=user.id,
                vehicle_type=payload.vehicle_type,
                capacity=payload.capacity,
                active_order_count=0,
                is_online=False,
            )
            await self.riders.create(rider)
            actor_id = rider.id

        await self.session.commit()
        await self.session.refresh(user)
        return self._build_token_response(user, actor_id)

    async def login(self, payload: LoginRequest) -> TokenResponse:
        user = await self.users.get_by_email(payload.email)
        if user is None or not verify_password(payload.password, user.hashed_password):
            raise UnauthorizedError("Invalid email or password", code="INVALID_CREDENTIALS")
        if not user.is_active:
            raise UnauthorizedError("User account is disabled", code="USER_DISABLED")

        actor_id = await self.resolve_actor_id(user)
        return self._build_token_response(user, actor_id)

    async def resolve_actor_id(self, user: User) -> UUID | None:
        if user.role == UserRole.RIDER:
            rider = await self.riders.get_by_user_id(user.id)
            return rider.id if rider else None
        if user.role == UserRole.RESTAURANT:
            restaurant: Restaurant | None = await self.restaurants.get_by_owner(user.id)
            return restaurant.id if restaurant else None
        return None

    def _build_token_response(self, user: User, actor_id: UUID | None) -> TokenResponse:
        settings = get_settings()
        token = create_access_token(
            subject=user.id,
            role=user.role.value,
            actor_id=actor_id,
            email=user.email,
        )
        return TokenResponse(
            access_token=token,
            token_type="bearer",
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            user=UserResponse(
                id=user.id,
                email=user.email,
                full_name=user.full_name,
                phone=user.phone,
                role=user.role,
                is_active=user.is_active,
                actor_id=actor_id,
                created_at=user.created_at,
            ),
        )

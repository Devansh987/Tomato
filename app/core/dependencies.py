"""FastAPI dependency injection providers for DB, Redis, authentication, and services."""

from collections.abc import Callable
from uuid import UUID

from fastapi import Depends, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.redis import get_redis_client
from app.core.security import decode_access_token
from app.models.base import UserRole
from app.models.user import User
from app.repositories.user_repo import UserRepository
from app.services.auth_service import AuthService
from app.services.dispatch_service import DispatchService
from app.services.eta_service import ETAService
from app.services.evaluation_service import EvaluationService
from app.services.order_service import OrderService
from app.services.payment_service import PaymentService
from app.services.restaurant_service import RestaurantService
from app.services.rider_service import RiderService
from app.services.support_service import SupportService
from app.services.tracking_service import TrackingService

bearer_scheme = HTTPBearer(auto_error=False)


async def get_db(session: AsyncSession = Depends(get_db_session)) -> AsyncSession:
    return session


async def get_redis() -> Redis:
    return get_redis_client()


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Missing Bearer authentication token", code="MISSING_TOKEN")

    payload = decode_access_token(credentials.credentials)
    try:
        user_id = UUID(str(payload["sub"]))
    except ValueError as exc:
        raise UnauthorizedError("Invalid token subject", code="INVALID_TOKEN") from exc

    user = await UserRepository(session).get_by_id(user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("User account not found or inactive", code="USER_NOT_FOUND")
    return user


async def get_current_user_sse(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    token: str | None = Query(default=None, description="Optional JWT for browser EventSource"),
    session: AsyncSession = Depends(get_db),
) -> User:
    raw_token: str | None = None
    if credentials is not None and credentials.scheme.lower() == "bearer":
        raw_token = credentials.credentials
    elif token:
        raw_token = token
    if not raw_token:
        raise UnauthorizedError("Missing authentication token", code="MISSING_TOKEN")

    payload = decode_access_token(raw_token)
    try:
        user_id = UUID(str(payload["sub"]))
    except ValueError as exc:
        raise UnauthorizedError("Invalid token subject", code="INVALID_TOKEN") from exc

    user = await UserRepository(session).get_by_id(user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("User account not found or inactive", code="USER_NOT_FOUND")
    return user


def require_roles(*roles: UserRole) -> Callable:
    async def _checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise ForbiddenError(
                f"Role {user.role.value} does not have access to this resource",
                code="INSUFFICIENT_ROLE",
            )
        return user

    return _checker


# Service dependency factories
def get_auth_service(session: AsyncSession = Depends(get_db)) -> AuthService:
    return AuthService(session)


def get_restaurant_service(session: AsyncSession = Depends(get_db)) -> RestaurantService:
    return RestaurantService(session)


def get_order_service(
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> OrderService:
    return OrderService(session, redis)


def get_payment_service(
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> PaymentService:
    return PaymentService(session, redis)


def get_rider_service(
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> RiderService:
    return RiderService(session, redis)


def get_dispatch_service(
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> DispatchService:
    return DispatchService(session, redis)


def get_eta_service(
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> ETAService:
    return ETAService(session, redis)


def get_tracking_service(
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TrackingService:
    return TrackingService(session, redis)


def get_support_service(
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> SupportService:
    return SupportService(session, redis)


def get_evaluation_service(
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> EvaluationService:
    return EvaluationService(session, redis)

"""Order state machine and role-based cancellation/transition rules."""

from app.core.exceptions import ConflictError, ForbiddenError
from app.models.base import OrderStatus, UserRole

# Allowed forward lifecycle transitions plus cancellations
ALLOWED_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.PLACED: {OrderStatus.ACCEPTED, OrderStatus.CANCELLED},
    OrderStatus.ACCEPTED: {OrderStatus.READY, OrderStatus.CANCELLED},
    OrderStatus.READY: {OrderStatus.PICKED_UP, OrderStatus.CANCELLED},
    OrderStatus.PICKED_UP: {OrderStatus.DELIVERED, OrderStatus.CANCELLED},
    OrderStatus.DELIVERED: set(),
    OrderStatus.CANCELLED: set(),
}

# Which roles are allowed to perform a given target status transition
TRANSITION_ROLES: dict[OrderStatus, set[UserRole]] = {
    OrderStatus.ACCEPTED: {UserRole.RESTAURANT, UserRole.ADMIN},
    OrderStatus.READY: {UserRole.RESTAURANT, UserRole.ADMIN},
    OrderStatus.PICKED_UP: {UserRole.RIDER, UserRole.ADMIN},
    OrderStatus.DELIVERED: {UserRole.RIDER, UserRole.ADMIN},
    OrderStatus.CANCELLED: {UserRole.CUSTOMER, UserRole.RESTAURANT, UserRole.ADMIN},
}

# States from which each role is allowed to cancel
CANCELLATION_ALLOWED_FROM: dict[UserRole, set[OrderStatus]] = {
    UserRole.CUSTOMER: {OrderStatus.PLACED, OrderStatus.ACCEPTED},
    UserRole.RESTAURANT: {OrderStatus.PLACED, OrderStatus.ACCEPTED, OrderStatus.READY},
    UserRole.ADMIN: {
        OrderStatus.PLACED,
        OrderStatus.ACCEPTED,
        OrderStatus.READY,
        OrderStatus.PICKED_UP,
    },
    UserRole.RIDER: set(),
}


def validate_transition(
    current_status: OrderStatus,
    target_status: OrderStatus,
    actor_role: UserRole,
) -> None:
    """Validate both the state machine transition and the caller's role authorization."""
    allowed_next = ALLOWED_TRANSITIONS.get(current_status, set())
    if target_status not in allowed_next:
        raise ConflictError(
            f"Illegal order transition from {current_status.value} to {target_status.value}",
            code="INVALID_STATE_TRANSITION",
            details={
                "current_status": current_status.value,
                "target_status": target_status.value,
                "allowed_transitions": sorted(s.value for s in allowed_next),
            },
        )

    allowed_roles = TRANSITION_ROLES.get(target_status, set())
    if actor_role not in allowed_roles:
        raise ForbiddenError(
            f"Role {actor_role.value} cannot transition an order to {target_status.value}",
            code="ROLE_NOT_ALLOWED_FOR_TRANSITION",
        )

    if target_status == OrderStatus.CANCELLED:
        cancellable_states = CANCELLATION_ALLOWED_FROM.get(actor_role, set())
        if current_status not in cancellable_states:
            raise ForbiddenError(
                f"Role {actor_role.value} cannot cancel an order in status {current_status.value}",
                code="CANCELLATION_NOT_ALLOWED",
            )

"""Order management service with idempotency, server-side pricing, and strict state machine."""

import hashlib
import json
import logging
from decimal import Decimal
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
)
from app.core.redis import rider_meta_key
from app.events.pubsub import publish_order_event
from app.events.streams import publish_dispatch_event
from app.models.base import (
    AssignmentStatus,
    DispatchJobStatus,
    OfferStatus,
    OrderStatus,
    PaymentStatus,
    UserRole,
    utcnow,
)
from app.models.dispatch import DispatchJob
from app.models.order import IdempotencyRecord, Order, OrderItem, OrderStatusHistory
from app.models.payment import Payment
from app.models.rider import Rider
from app.models.user import User
from app.repositories.dispatch_repo import DispatchRepository
from app.repositories.order_repo import OrderRepository
from app.repositories.payment_repo import PaymentRepository
from app.repositories.restaurant_repo import RestaurantRepository
from app.repositories.rider_repo import RiderRepository
from app.schemas.order import (
    OrderAssignmentSummary,
    OrderCreate,
    OrderItemResponse,
    OrderPaymentSummary,
    OrderResponse,
    OrderStatusHistoryItem,
    OrderStatusUpdate,
)
from app.utils.state_machine import validate_transition

logger = logging.getLogger(__name__)

DELIVERY_FEE = Decimal("30.00")
TAX_RATE = Decimal("0.05")


def _compute_request_hash(payload: OrderCreate) -> str:
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class OrderService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.orders = OrderRepository(session)
        self.restaurants = RestaurantRepository(session)
        self.payments = PaymentRepository(session)
        self.dispatch = DispatchRepository(session)
        self.riders = RiderRepository(session)

    async def create_order(
        self,
        payload: OrderCreate,
        customer: User,
        idempotency_key: str,
    ) -> tuple[OrderResponse, bool]:
        if customer.role != UserRole.CUSTOMER:
            raise ForbiddenError("Only CUSTOMER accounts can place orders")
        clean_key = (idempotency_key or "").strip()
        if not clean_key:
            raise ValidationAppError(
                "Idempotency-Key header is required",
                code="MISSING_IDEMPOTENCY_KEY",
            )

        request_hash = _compute_request_hash(payload)
        customer_id = customer.id
        customer_role = customer.role

        # Fast-path idempotency check
        existing_idem = await self.orders.get_idempotency_record(customer_id, clean_key)
        if existing_idem is not None:
            if existing_idem.request_hash != request_hash:
                raise ConflictError(
                    "Idempotency-Key was already used with a different request payload",
                    code="IDEMPOTENCY_KEY_REUSED",
                )
            existing_order = await self.orders.get_by_id(existing_idem.order_id)
            if existing_order is not None:
                return await self._to_order_response(existing_order), True

        # Load restaurant & verify open
        restaurant = await self.restaurants.get_by_id(payload.restaurant_id)
        if restaurant is None:
            raise NotFoundError("Restaurant not found", code="RESTAURANT_NOT_FOUND")
        if not restaurant.is_open:
            raise ConflictError("Restaurant is currently closed", code="RESTAURANT_CLOSED")

        # Validate menu items & compute totals strictly on the server
        requested_ids = list({item.menu_item_id for item in payload.items})
        menu_items = await self.restaurants.get_menu_items_by_ids(restaurant.id, requested_ids)
        menu_map = {m.id: m for m in menu_items}

        subtotal = Decimal("0.00")
        order_items: list[OrderItem] = []
        for req_item in payload.items:
            menu_item = menu_map.get(req_item.menu_item_id)
            if menu_item is None:
                raise NotFoundError(
                    f"Menu item {req_item.menu_item_id} not found for restaurant",
                    code="MENU_ITEM_NOT_FOUND",
                )
            if not menu_item.is_available:
                raise ConflictError(
                    f"Menu item '{menu_item.name}' is currently unavailable",
                    code="MENU_ITEM_UNAVAILABLE",
                )
            unit_price = Decimal(str(menu_item.price)).quantize(Decimal("0.01"))
            line_total = (unit_price * req_item.quantity).quantize(Decimal("0.01"))
            subtotal += line_total
            order_items.append(
                OrderItem(
                    menu_item_id=menu_item.id,
                    item_name=menu_item.name,
                    quantity=req_item.quantity,
                    unit_price=unit_price,
                    line_total=line_total,
                )
            )

        tax_amount = (subtotal * TAX_RATE).quantize(Decimal("0.01"))
        delivery_fee = DELIVERY_FEE
        total_amount = (subtotal + delivery_fee + tax_amount).quantize(Decimal("0.01"))

        order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            status=OrderStatus.PLACED,
            subtotal_amount=subtotal,
            delivery_fee=delivery_fee,
            tax_amount=tax_amount,
            total_amount=total_amount,
            currency="INR",
            delivery_address=payload.delivery_address.strip(),
            delivery_latitude=payload.delivery_latitude,
            delivery_longitude=payload.delivery_longitude,
            notes=payload.notes,
            items=order_items,
        )
        await self.orders.create(order)

        # Create initial PENDING payment row
        payment = Payment(
            order_id=order.id,
            amount=total_amount,
            currency=order.currency,
            status=PaymentStatus.PENDING,
        )
        self.session.add(payment)

        # Record initial status history
        history = OrderStatusHistory(
            order_id=order.id,
            from_status=None,
            to_status=OrderStatus.PLACED,
            changed_by_user_id=customer_id,
            changed_by_role=customer_role,
            reason="Order placed by customer",
        )
        self.session.add(history)

        # Persist idempotency key inside the same atomic transaction
        idem = IdempotencyRecord(
            user_id=customer_id,
            idempotency_key=clean_key,
            request_hash=request_hash,
            order_id=order.id,
        )
        self.session.add(idem)
        order_id_val = order.id

        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            # Concurrent duplicate request raced us — return original order idempotently
            existing_idem = await self.orders.get_idempotency_record(customer_id, clean_key)
            if existing_idem is not None:
                if existing_idem.request_hash != request_hash:
                    raise ConflictError(
                        "Idempotency-Key was already used with a different request payload",
                        code="IDEMPOTENCY_KEY_REUSED",
                    )
                existing_order = await self.orders.get_by_id(existing_idem.order_id)
                if existing_order is not None:
                    return await self._to_order_response(existing_order), True
            raise

        created = await self.orders.get_by_id(order_id_val)
        return await self._to_order_response(created or order), False

    async def get_order_detail(self, order_id: UUID, actor: User) -> OrderResponse:
        order = await self.orders.get_by_id(order_id)
        if order is None:
            raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")
        await self._verify_view_access(order, actor)
        return await self._to_order_response(order)

    async def update_status(
        self,
        order_id: UUID,
        payload: OrderStatusUpdate,
        actor: User,
    ) -> OrderResponse:
        settings = get_settings()
        target = payload.status
        should_publish_dispatch = False
        released_rider_id: UUID | None = None

        # 1. Lock order row for update to prevent concurrent invalid transitions
        order = await self.orders.get_by_id(order_id, for_update=True)
        if order is None:
            raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")

        # 2. Verify state machine legality & role permission
        validate_transition(order.status, target, actor.role)

        # 3. Verify ownership for the specific actor
        await self._verify_transition_ownership(order, target, actor)

        previous_status = order.status
        now = utcnow()

        # 4. Enforce transition-specific invariants
        if target == OrderStatus.ACCEPTED:
            payment = await self.payments.get_by_order_id(order.id, for_update=True)
            if payment is None or payment.status != PaymentStatus.SUCCEEDED:
                raise ConflictError(
                    "Order cannot transition to ACCEPTED until payment succeeds",
                    code="PAYMENT_REQUIRED",
                )
            order.accepted_at = now

        elif target == OrderStatus.READY:
            order.ready_at = now
            # Create or reset transactional dispatch outbox job inside same DB transaction
            job = await self.dispatch.get_job_by_order_id(order.id, for_update=True)
            if job is None:
                job = DispatchJob(
                    order_id=order.id,
                    status=DispatchJobStatus.PENDING,
                    attempt=0,
                    round_number=1,
                    excluded_rider_ids=[],
                    ready_at=now,
                    next_retry_at=now,
                )
                self.session.add(job)
            else:
                job.status = DispatchJobStatus.PENDING
                job.next_retry_at = now
                job.ready_at = now
            should_publish_dispatch = True

        elif target == OrderStatus.PICKED_UP:
            assignment = await self.dispatch.get_active_assignment_for_order(order.id, for_update=True)
            if assignment is None:
                raise ConflictError(
                    "Cannot mark order PICKED_UP without an active rider assignment",
                    code="NO_ACTIVE_ASSIGNMENT",
                )
            assignment.status = AssignmentStatus.PICKED_UP
            assignment.picked_up_at = now
            order.picked_up_at = now

        elif target == OrderStatus.DELIVERED:
            assignment = await self.dispatch.get_active_assignment_for_order(order.id, for_update=True)
            if assignment is None:
                raise ConflictError(
                    "Cannot mark order DELIVERED without an active rider assignment",
                    code="NO_ACTIVE_ASSIGNMENT",
                )
            assignment.status = AssignmentStatus.COMPLETED
            assignment.completed_at = now
            order.delivered_at = now
            dec = await self.session.execute(
                update(Rider)
                .where(Rider.id == assignment.rider_id, Rider.active_order_count > 0)
                .values(active_order_count=Rider.active_order_count - 1)
            )
            if dec.rowcount == 1:
                released_rider_id = assignment.rider_id

        elif target == OrderStatus.CANCELLED:
            order.cancelled_at = now
            # Cancel any pending offers
            active_offer = await self.dispatch.get_active_offer_for_order(order.id)
            if active_offer is not None:
                active_offer.status = OfferStatus.CANCELLED
                active_offer.responded_at = now
            # Cancel dispatch job
            job = await self.dispatch.get_job_by_order_id(order.id, for_update=True)
            if job is not None and job.status not in (
                DispatchJobStatus.ASSIGNED,
                DispatchJobStatus.CANCELLED,
            ):
                job.status = DispatchJobStatus.CANCELLED
            # Release active assignment & decrement rider capacity atomically if assigned
            assignment = await self.dispatch.get_active_assignment_for_order(order.id, for_update=True)
            if assignment is not None:
                assignment.status = AssignmentStatus.CANCELLED
                assignment.cancelled_at = now
                dec = await self.session.execute(
                    update(Rider)
                    .where(Rider.id == assignment.rider_id, Rider.active_order_count > 0)
                    .values(active_order_count=Rider.active_order_count - 1)
                )
                if dec.rowcount == 1:
                    released_rider_id = assignment.rider_id

        order.status = target
        history = OrderStatusHistory(
            order_id=order.id,
            from_status=previous_status,
            to_status=target,
            changed_by_user_id=actor.id,
            changed_by_role=actor.role,
            reason=payload.reason,
        )
        self.session.add(history)

        await self.session.commit()

        # 5. Post-commit side effects: Redis Stream dispatch event & SSE status update
        if should_publish_dispatch:
            try:
                await publish_dispatch_event(
                    self.redis,
                    settings.DISPATCH_STREAM_NAME,
                    str(order.id),
                    reason="ready",
                )
            except Exception:
                # Outbox row remains PENDING in PostgreSQL and will be recovered by dispatch worker
                logger.exception("Redis Stream XADD failed for order %s; outbox will recover", order.id)

        if released_rider_id is not None:
            logger.info("Released capacity for rider %s after order %s -> %s", released_rider_id, order.id, target.value)

        await publish_order_event(
            self.redis,
            str(order.id),
            "order_status",
            {
                "from_status": previous_status.value,
                "status": target.value,
                "reason": payload.reason,
            },
        )

        refreshed = await self.orders.get_by_id(order.id)
        return await self._to_order_response(refreshed or order)

    async def verify_order_access(self, order_id: UUID, actor: User) -> Order:
        order = await self.orders.get_by_id(order_id)
        if order is None:
            raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")
        await self._verify_view_access(order, actor)
        return order

    async def _verify_view_access(self, order: Order, actor: User) -> None:
        if actor.role == UserRole.ADMIN:
            return
        if actor.role == UserRole.CUSTOMER and order.customer_id == actor.id:
            return
        if actor.role == UserRole.RESTAURANT:
            restaurant = await self.restaurants.get_by_id(order.restaurant_id)
            if restaurant is not None and restaurant.owner_id == actor.id:
                return
        if actor.role == UserRole.RIDER:
            rider = await self.riders.get_by_user_id(actor.id)
            if rider is not None:
                if order.assigned_rider_id == rider.id:
                    return
                active_offer = await self.dispatch.get_active_offer_for_order(order.id)
                if active_offer is not None and active_offer.rider_id == rider.id:
                    return
        raise ForbiddenError("You are not authorized to access this order", code="ORDER_ACCESS_DENIED")

    async def _verify_transition_ownership(
        self, order: Order, target: OrderStatus, actor: User
    ) -> None:
        if actor.role == UserRole.ADMIN:
            return
        if actor.role == UserRole.CUSTOMER:
            if order.customer_id != actor.id:
                raise ForbiddenError("You can only modify your own orders")
            return
        if actor.role == UserRole.RESTAURANT:
            restaurant = await self.restaurants.get_by_id(order.restaurant_id)
            if restaurant is None or restaurant.owner_id != actor.id:
                raise ForbiddenError("You do not own the restaurant for this order")
            return
        if actor.role == UserRole.RIDER:
            rider = await self.riders.get_by_user_id(actor.id)
            if rider is None or order.assigned_rider_id != rider.id:
                raise ForbiddenError("Only the assigned rider can update this order status")

    async def _to_order_response(self, order: Order) -> OrderResponse:
        assignment = await self.dispatch.get_latest_assignment_for_order(order.id)
        assignment_summary: OrderAssignmentSummary | None = None
        if assignment is not None:
            rider_lat: float | None = None
            rider_lng: float | None = None
            rider_name: str | None = None
            try:
                meta = await self.redis.hgetall(rider_meta_key(str(assignment.rider_id)))
                if meta and "lat" in meta and "lng" in meta:
                    rider_lat = float(meta["lat"])
                    rider_lng = float(meta["lng"])
            except Exception:
                pass
            if assignment.rider is not None:
                if rider_lat is None:
                    rider_lat = assignment.rider.last_latitude
                    rider_lng = assignment.rider.last_longitude
                # Avoid lazy load issues by safely checking loaded user
                if "user" in assignment.rider.__dict__ and assignment.rider.user is not None:
                    rider_name = assignment.rider.user.full_name
            assignment_summary = OrderAssignmentSummary(
                assignment_id=assignment.id,
                rider_id=assignment.rider_id,
                rider_name=rider_name,
                status=assignment.status,
                assigned_at=assignment.assigned_at,
                picked_up_at=assignment.picked_up_at,
                completed_at=assignment.completed_at,
                rider_latitude=rider_lat,
                rider_longitude=rider_lng,
            )

        payment_summary: OrderPaymentSummary | None = None
        if order.payment is not None:
            payment_summary = OrderPaymentSummary(
                id=order.payment.id,
                status=order.payment.status,
                amount=order.payment.amount,
                currency=order.payment.currency,
                provider_event_id=order.payment.provider_event_id,
                paid_at=order.payment.paid_at,
            )

        return OrderResponse(
            id=order.id,
            customer_id=order.customer_id,
            restaurant_id=order.restaurant_id,
            status=order.status,
            subtotal_amount=order.subtotal_amount,
            delivery_fee=order.delivery_fee,
            tax_amount=order.tax_amount,
            total_amount=order.total_amount,
            currency=order.currency,
            delivery_address=order.delivery_address,
            delivery_latitude=order.delivery_latitude,
            delivery_longitude=order.delivery_longitude,
            notes=order.notes,
            items=[
                OrderItemResponse.model_validate(item) for item in (order.items or [])
            ],
            payment=payment_summary,
            assignment=assignment_summary,
            status_history=[
                OrderStatusHistoryItem.model_validate(h) for h in (order.status_history or [])
            ],
            accepted_at=order.accepted_at,
            ready_at=order.ready_at,
            picked_up_at=order.picked_up_at,
            delivered_at=order.delivered_at,
            cancelled_at=order.cancelled_at,
            estimated_delivery_at=order.estimated_delivery_at,
            created_at=order.created_at,
            updated_at=order.updated_at,
        )

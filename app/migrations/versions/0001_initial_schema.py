"""Initial Tomato schema with partial unique indexes and capacity constraints.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-26 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

    # users
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=150), nullable=False),
        sa.Column("phone", sa.String(length=30), nullable=True),
        sa.Column("role", sa.Enum("CUSTOMER", "RESTAURANT", "RIDER", "ADMIN", name="user_role", native_enum=False), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_role_active", "users", ["role", "is_active"])

    # restaurants
    op.create_table(
        "restaurants",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("address", sa.String(length=300), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("avg_prep_minutes", sa.Float(), nullable=False, server_default="12.0"),
        sa.Column("is_open", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("latitude >= -90 AND latitude <= 90", name="ck_restaurants_latitude_range"),
        sa.CheckConstraint("longitude >= -180 AND longitude <= 180", name="ck_restaurants_longitude_range"),
        sa.CheckConstraint("avg_prep_minutes > 0", name="ck_restaurants_avg_prep_positive"),
    )
    op.create_index("ix_restaurants_owner_id", "restaurants", ["owner_id"])
    op.create_index("ix_restaurants_owner_open", "restaurants", ["owner_id", "is_open"])

    # menu_items
    op.create_table(
        "menu_items",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("restaurant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("restaurants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=180), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("price", sa.Numeric(10, 2), nullable=False),
        sa.Column("is_available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("price > 0", name="ck_menu_items_price_positive"),
    )
    op.create_index("ix_menu_items_restaurant_id", "menu_items", ["restaurant_id"])
    op.create_index("ix_menu_items_restaurant_available", "menu_items", ["restaurant_id", "is_available"])

    # riders
    op.create_table(
        "riders",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("vehicle_type", sa.String(length=50), nullable=False, server_default="BIKE"),
        sa.Column("capacity", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("active_order_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_online", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_latitude", sa.Float(), nullable=True),
        sa.Column("last_longitude", sa.Float(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("capacity >= 1", name="ck_riders_capacity_positive"),
        sa.CheckConstraint("active_order_count >= 0", name="ck_riders_active_orders_non_negative"),
        sa.CheckConstraint("active_order_count <= capacity", name="ck_riders_active_orders_within_capacity"),
    )
    op.create_index("ix_riders_user_id", "riders", ["user_id"], unique=True)
    op.create_index("ix_riders_online_capacity", "riders", ["is_online", "active_order_count", "capacity"])

    # orders
    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("customer_id", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(as_uuid=True), sa.ForeignKey("restaurants.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("assigned_rider_id", sa.Uuid(as_uuid=True), sa.ForeignKey("riders.id", ondelete="SET NULL"), nullable=True),
        sa.Column(
            "status",
            sa.Enum("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED", name="order_status", native_enum=False),
            nullable=False,
        ),
        sa.Column("subtotal_amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("delivery_fee", sa.Numeric(10, 2), nullable=False, server_default="0.00"),
        sa.Column("tax_amount", sa.Numeric(10, 2), nullable=False, server_default="0.00"),
        sa.Column("total_amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="INR"),
        sa.Column("delivery_address", sa.String(length=300), nullable=False),
        sa.Column("delivery_latitude", sa.Float(), nullable=False),
        sa.Column("delivery_longitude", sa.Float(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("picked_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("estimated_delivery_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("subtotal_amount >= 0", name="ck_orders_subtotal_non_negative"),
        sa.CheckConstraint("delivery_fee >= 0", name="ck_orders_delivery_fee_non_negative"),
        sa.CheckConstraint("total_amount >= 0", name="ck_orders_total_non_negative"),
        sa.CheckConstraint("delivery_latitude >= -90 AND delivery_latitude <= 90", name="ck_orders_del_lat_range"),
        sa.CheckConstraint("delivery_longitude >= -180 AND delivery_longitude <= 180", name="ck_orders_del_lng_range"),
    )
    op.create_index("ix_orders_customer_id", "orders", ["customer_id"])
    op.create_index("ix_orders_restaurant_id", "orders", ["restaurant_id"])
    op.create_index("ix_orders_assigned_rider_id", "orders", ["assigned_rider_id"])
    op.create_index("ix_orders_customer_created", "orders", ["customer_id", "created_at"])
    op.create_index("ix_orders_restaurant_status", "orders", ["restaurant_id", "status"])
    op.create_index("ix_orders_status_created", "orders", ["status", "created_at"])
    op.create_index("ix_orders_assigned_rider_status", "orders", ["assigned_rider_id", "status"])

    # order_items
    op.create_table(
        "order_items",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("order_id", sa.Uuid(as_uuid=True), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("menu_item_id", sa.Uuid(as_uuid=True), sa.ForeignKey("menu_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("item_name", sa.String(length=180), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(10, 2), nullable=False),
        sa.Column("line_total", sa.Numeric(10, 2), nullable=False),
        sa.CheckConstraint("quantity >= 1", name="ck_order_items_quantity_positive"),
        sa.CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price_non_negative"),
    )
    op.create_index("ix_order_items_order_id", "order_items", ["order_id"])

    # order_status_history
    op.create_table(
        "order_status_history",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("order_id", sa.Uuid(as_uuid=True), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_status", sa.Enum("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED", name="order_status", native_enum=False), nullable=True),
        sa.Column("to_status", sa.Enum("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED", name="order_status", native_enum=False), nullable=False),
        sa.Column("changed_by_user_id", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("changed_by_role", sa.Enum("CUSTOMER", "RESTAURANT", "RIDER", "ADMIN", name="user_role", native_enum=False), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_order_status_history_order_created", "order_status_history", ["order_id", "created_at"])

    # idempotency_records
    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.Uuid(as_uuid=True), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_idempotency_user_key"),
    )
    op.create_index("ix_idempotency_records_user_id", "idempotency_records", ["user_id"])

    # payments
    op.create_table(
        "payments",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("order_id", sa.Uuid(as_uuid=True), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="INR"),
        sa.Column("status", sa.Enum("PENDING", "SUCCEEDED", "FAILED", "REFUNDED", name="payment_status", native_enum=False), nullable=False),
        sa.Column("provider_event_id", sa.String(length=255), nullable=True),
        sa.Column("failure_reason", sa.String(length=500), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount >= 0", name="ck_payments_amount_non_negative"),
    )
    op.create_index("ix_payments_order_id", "payments", ["order_id"], unique=True)
    op.create_index("ix_payments_provider_event_id", "payments", ["provider_event_id"])

    # processed_webhook_events
    op.create_table(
        "processed_webhook_events",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("event_id", sa.String(length=255), nullable=False, unique=True),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("order_id", sa.Uuid(as_uuid=True), sa.ForeignKey("orders.id", ondelete="SET NULL"), nullable=True),
        sa.Column("signature_timestamp", sa.Integer(), nullable=False),
        sa.Column("payload", json_type, nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_processed_webhook_events_event_id", "processed_webhook_events", ["event_id"], unique=True)
    op.create_index("ix_processed_webhook_events_order_id", "processed_webhook_events", ["order_id"])

    # dispatch_jobs
    op.create_table(
        "dispatch_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("order_id", sa.Uuid(as_uuid=True), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("status", sa.Enum("PENDING", "OFFERED", "RETRY_WAIT", "ASSIGNED", "EXHAUSTED", "CANCELLED", name="dispatch_job_status", native_enum=False), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("round_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("current_offer_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("excluded_rider_ids", json_type, nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_dispatch_jobs_order_id", "dispatch_jobs", ["order_id"], unique=True)
    op.create_index("ix_dispatch_jobs_status_retry", "dispatch_jobs", ["status", "next_retry_at"])

    # delivery_offers
    op.create_table(
        "delivery_offers",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("order_id", sa.Uuid(as_uuid=True), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rider_id", sa.Uuid(as_uuid=True), sa.ForeignKey("riders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.Enum("PENDING", "ACCEPTED", "REJECTED", "EXPIRED", "CANCELLED", name="offer_status", native_enum=False), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("distance_km", sa.Float(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_delivery_offers_order_id", "delivery_offers", ["order_id"])
    op.create_index("ix_delivery_offers_rider_id", "delivery_offers", ["rider_id"])
    op.create_index("ix_delivery_offers_rider_status_exp", "delivery_offers", ["rider_id", "status", "expires_at"])
    op.create_index("ix_delivery_offers_status_exp", "delivery_offers", ["status", "expires_at"])
    op.create_index(
        "uq_delivery_offers_one_pending_per_order",
        "delivery_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
        sqlite_where=sa.text("status = 'PENDING'"),
    )

    # delivery_assignments
    op.create_table(
        "delivery_assignments",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("order_id", sa.Uuid(as_uuid=True), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rider_id", sa.Uuid(as_uuid=True), sa.ForeignKey("riders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("offer_id", sa.Uuid(as_uuid=True), sa.ForeignKey("delivery_offers.id", ondelete="SET NULL"), nullable=True, unique=True),
        sa.Column("status", sa.Enum("ACTIVE", "PICKED_UP", "COMPLETED", "CANCELLED", name="assignment_status", native_enum=False), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("picked_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_delivery_assignments_order_id", "delivery_assignments", ["order_id"])
    op.create_index("ix_delivery_assignments_rider_id", "delivery_assignments", ["rider_id"])
    op.create_index("ix_delivery_assignments_rider_status", "delivery_assignments", ["rider_id", "status"])
    op.create_index(
        "uq_delivery_assignments_one_active_per_order",
        "delivery_assignments",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('ACTIVE', 'PICKED_UP')"),
        sqlite_where=sa.text("status IN ('ACTIVE', 'PICKED_UP')"),
    )


def downgrade() -> None:
    op.drop_table("delivery_assignments")
    op.drop_table("delivery_offers")
    op.drop_table("dispatch_jobs")
    op.drop_table("processed_webhook_events")
    op.drop_table("payments")
    op.drop_table("idempotency_records")
    op.drop_table("order_status_history")
    op.drop_table("order_items")
    op.drop_table("orders")
    op.drop_table("riders")
    op.drop_table("menu_items")
    op.drop_table("restaurants")
    op.drop_table("users")

"""CRITICAL concurrency safety tests: double assignment, capacity, expiry, multi-worker dispatch."""

import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from app.models.base import AssignmentStatus, OfferStatus, utcnow
from app.models.dispatch import DeliveryAssignment, DeliveryOffer
from app.models.rider import Rider
from app.services.dispatch_service import DispatchService
from app.tests.conftest import create_paid_order


async def _setup_scenario(client, riders=3, capacity=2):
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": riders,
                "restaurants": 1,
                "customers": 2,
                "near": {"lat": 30.9010, "lng": 75.8573},
                "rider_capacity": capacity,
            },
        )
    ).json()
    rest = actors["restaurants"][0]
    rest_detail = (await client.get(f"/api/restaurants/{rest['id']}")).json()
    menu_item_id = rest_detail["menu_items"][0]["id"]
    return actors, rest, menu_item_id


@pytest.mark.asyncio
async def test_offer_expiry_moves_to_next_rider(client, test_env):
    actors, rest, menu_item_id = await _setup_scenario(client, riders=3, capacity=2)
    cust = actors["customers"][0]
    redis = test_env["redis"]

    order = await create_paid_order(
        client, cust["token"], rest["id"], menu_item_id, rest["token"], ready=True
    )

    # First dispatch picks nearest rider
    async with test_env["session_factory"]() as session:
        r1 = await DispatchService(session, redis).process_dispatch_event(UUID(order["id"]))
    assert r1["status"] == "offered"
    first_rider = r1["rider_id"]
    first_offer_id = UUID(r1["offer_id"])

    # Force expiry timestamp into the past
    async with test_env["session_factory"]() as session:
        await session.execute(
            update(DeliveryOffer)
            .where(DeliveryOffer.id == first_offer_id)
            .values(expires_at=utcnow() - timedelta(seconds=5))
        )
        await session.commit()

    # Accepting expired offer MUST fail with 410 Gone
    rider_tok = next(r["token"] for r in actors["riders"] if r["id"] == first_rider)
    acc_expired = await client.post(
        f"/api/riders/{first_rider}/offers/{first_offer_id}/accept",
        headers={"Authorization": f"Bearer {rider_tok}"},
    )
    assert acc_expired.status_code == 410
    assert acc_expired.json()["error"]["code"] == "OFFER_EXPIRED"

    # Offer expiry worker & re-dispatch MUST offer to a DIFFERENT rider
    async with test_env["session_factory"]() as session:
        # Reset job status to PENDING so re-dispatch runs cleanly
        service = DispatchService(session, redis)
        r2 = await service.process_dispatch_event(UUID(order["id"]))

    assert r2["status"] == "offered"
    assert r2["rider_id"] != first_rider


@pytest.mark.asyncio
async def test_simultaneous_acceptance_zero_double_assignments(client, test_env):
    """Simulate multiple riders racing to accept offers for the exact same order simultaneously."""
    actors, rest, menu_item_id = await _setup_scenario(client, riders=5, capacity=2)
    cust = actors["customers"][0]
    redis = test_env["redis"]

    order = await create_paid_order(
        client, cust["token"], rest["id"], menu_item_id, rest["token"], ready=True
    )

    # First dispatch creates legitimate offer for rider 0
    async with test_env["session_factory"]() as session:
        r = await DispatchService(session, redis).process_dispatch_event(UUID(order["id"]))
    assert r["status"] == "offered"
    offer_id = r["offer_id"]
    assigned_rider_id = r["rider_id"]
    assigned_tok = next(x["token"] for x in actors["riders"] if x["id"] == assigned_rider_id)

    # Race 10 simultaneous accept calls for the exact same offer & rider
    responses = await asyncio.gather(
        *[
            client.post(
                f"/api/riders/{assigned_rider_id}/offers/{offer_id}/accept",
                headers={"Authorization": f"Bearer {assigned_tok}"},
            )
            for _ in range(10)
        ]
    )

    successes = [resp for resp in responses if resp.status_code == 200]
    conflicts = [resp for resp in responses if resp.status_code in (409, 410)]
    assert len(successes) == 1, f"Expected exactly 1 success, got {len(successes)}"
    assert len(conflicts) == 9

    # Verify DB invariants: exactly 1 active assignment & rider active_order_count == 1
    async with test_env["session_factory"]() as session:
        assign_count = (
            await session.execute(
                select(func.count(DeliveryAssignment.id)).where(
                    DeliveryAssignment.order_id == UUID(order["id"]),
                    DeliveryAssignment.status.in_([AssignmentStatus.ACTIVE, AssignmentStatus.PICKED_UP]),
                )
            )
        ).scalar_one()
        assert assign_count == 1

        rider_row = (
            await session.execute(select(Rider).where(Rider.id == UUID(assigned_rider_id)))
        ).scalar_one()
        assert rider_row.active_order_count == 1


@pytest.mark.asyncio
async def test_rider_capacity_enforcement_under_concurrency(client, test_env):
    """Single rider with capacity=2 must NEVER accept 3 orders concurrently."""
    actors, rest, menu_item_id = await _setup_scenario(client, riders=1, capacity=2)
    rider = actors["riders"][0]
    cust = actors["customers"][0]
    redis = test_env["redis"]

    orders = [
        await create_paid_order(
            client, cust["token"], rest["id"], menu_item_id, rest["token"], ready=True
        )
        for _ in range(3)
    ]

    # Create 3 offers directly in DB pointing to the same rider (simulating race across offers)
    offer_ids = []
    async with test_env["session_factory"]() as session:
        for ord_data in orders:
            off = DeliveryOffer(
                order_id=UUID(ord_data["id"]),
                rider_id=UUID(rider["id"]),
                status=OfferStatus.PENDING,
                attempt_number=1,
                distance_km=0.2,
                expires_at=utcnow() + timedelta(seconds=30),
            )
            session.add(off)
            await session.flush()
            offer_ids.append(str(off.id))
        await session.commit()

    # Concurrently accept all 3 offers
    responses = await asyncio.gather(
        *[
            client.post(
                f"/api/riders/{rider['id']}/offers/{oid}/accept",
                headers={"Authorization": f"Bearer {rider['token']}"},
            )
            for oid in offer_ids
        ]
    )

    successes = [r for r in responses if r.status_code == 200]
    rejected = [r for r in responses if r.status_code == 409]
    assert len(successes) == 2, f"Rider capacity=2 allowed {len(successes)} accepts!"
    assert len(rejected) == 1

    async with test_env["session_factory"]() as session:
        rider_row = (
            await session.execute(select(Rider).where(Rider.id == UUID(rider["id"])))
        ).scalar_one()
        assert rider_row.active_order_count == 2
        assert rider_row.active_order_count <= rider_row.capacity


@pytest.mark.asyncio
async def test_multiple_concurrent_dispatch_workers_duplicate_messages(client, test_env):
    """Fire 8 concurrent dispatch workers processing duplicate events for the same order."""
    actors, rest, menu_item_id = await _setup_scenario(client, riders=5, capacity=2)
    cust = actors["customers"][0]
    redis = test_env["redis"]

    order = await create_paid_order(
        client, cust["token"], rest["id"], menu_item_id, rest["token"], ready=True
    )

    async def _worker_run():
        async with test_env["session_factory"]() as session:
            return await DispatchService(session, redis).process_dispatch_event(UUID(order["id"]))

    results = await asyncio.gather(*[_worker_run() for _ in range(8)])
    offered_count = sum(1 for r in results if r["status"] == "offered")
    assert offered_count == 1, f"Expected 1 offer created, got {offered_count}: {results}"

    async with test_env["session_factory"]() as session:
        pending_offers = (
            await session.execute(
                select(func.count(DeliveryOffer.id)).where(
                    DeliveryOffer.order_id == UUID(order["id"]),
                    DeliveryOffer.status == OfferStatus.PENDING,
                )
            )
        ).scalar_one()
        assert pending_offers == 1


@pytest.mark.asyncio
async def test_dispatch_backoff_when_no_riders_available(client, test_env):
    actors, rest, menu_item_id = await _setup_scenario(client, riders=0, capacity=2)
    cust = actors["customers"][0]
    redis = test_env["redis"]

    order = await create_paid_order(
        client, cust["token"], rest["id"], menu_item_id, rest["token"], ready=True
    )

    async with test_env["session_factory"]() as session:
        res = await DispatchService(session, redis).process_dispatch_event(UUID(order["id"]))

    assert res["status"] == "retry_scheduled"
    assert res["backoff_seconds"] > 0


@pytest.mark.asyncio
async def test_redis_stream_consumer_dispatches_ready_order(client, test_env):
    """End-to-end test: READY event publishes to Redis Stream and worker creates offer & ACKs."""
    from app.core.config import get_settings
    from app.workers.dispatch_worker import _handle_stream_message
    from app.events.streams import ensure_consumer_group, read_group_messages

    actors, rest, menu_item_id = await _setup_scenario(client, riders=3, capacity=2)
    cust = actors["customers"][0]
    redis = test_env["redis"]
    settings = get_settings()

    await ensure_consumer_group(redis, settings.DISPATCH_STREAM_NAME, settings.DISPATCH_CONSUMER_GROUP)

    order = await create_paid_order(
        client, cust["token"], rest["id"], menu_item_id, rest["token"], ready=True
    )

    messages = await read_group_messages(
        redis,
        stream=settings.DISPATCH_STREAM_NAME,
        group=settings.DISPATCH_CONSUMER_GROUP,
        consumer="test-worker-1",
        count=10,
        block_ms=100,
    )
    assert any(fields.get("order_id") == order["id"] for _, fields in messages)

    for msg_id, fields in messages:
        await _handle_stream_message(
            test_env["session_factory"],
            redis,
            settings.DISPATCH_STREAM_NAME,
            settings.DISPATCH_CONSUMER_GROUP,
            msg_id,
            fields,
        )

    # Confirm one rider now sees the offer in exact API contract format
    found_offers = []
    for r in actors["riders"]:
        resp = await client.get(
            f"/api/riders/{r['id']}/offers",
            headers={"Authorization": f"Bearer {r['token']}"},
        )
        assert resp.status_code == 200
        offers = resp.json()["offers"]
        if offers:
            found_offers.extend((r["id"], o) for o in offers)

    assert len(found_offers) == 1
    assert found_offers[0][1]["order_id"] == order["id"]


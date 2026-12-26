"""Rider Redis GEO tracking, nearest-rider search, and 60s offline exclusion tests."""

import time
from uuid import UUID

import pytest

from app.core.redis import RIDERS_GEO_KEY, RIDERS_LAST_SEEN_KEY
from app.services.dispatch_service import DispatchService
from app.services.rider_service import RiderService
from app.tests.conftest import create_paid_order


@pytest.mark.asyncio
async def test_rider_location_updates_redis_geo_and_excludes_offline(client, test_env):
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 30.9010, "lng": 75.8573},
                "rider_capacity": 2,
            },
        )
    ).json()

    rider_close = actors["riders"][0]
    rider_far = actors["riders"][1]
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]
    rest_detail = (await client.get(f"/api/restaurants/{rest['id']}")).json()
    menu_item_id = rest_detail["menu_items"][0]["id"]

    # Put rider_close right at the restaurant, but with a STALE timestamp (120s ago -> offline!)
    stale_resp = await client.post(
        f"/api/riders/{rider_close['id']}/location",
        headers={"Authorization": f"Bearer {rider_close['token']}"},
        json={
            "latitude": rest_detail["latitude"],
            "longitude": rest_detail["longitude"],
            "timestamp": time.time() - 120,
        },
    )
    assert stale_resp.status_code == 200
    assert stale_resp.json()["is_online"] is False

    # Put rider_far slightly farther away, but FRESH
    fresh_resp = await client.post(
        f"/api/riders/{rider_far['id']}/location",
        headers={"Authorization": f"Bearer {rider_far['token']}"},
        json={
            "latitude": rest_detail["latitude"] + 0.01,
            "longitude": rest_detail["longitude"] + 0.01,
            "timestamp": time.time(),
        },
    )
    assert fresh_resp.status_code == 200
    assert fresh_resp.json()["is_online"] is True

    # Confirm offline rider is NOT in Redis GEO index
    redis = test_env["redis"]
    assert await redis.zscore(RIDERS_GEO_KEY, rider_close["id"]) is None
    assert await redis.zscore(RIDERS_GEO_KEY, rider_far["id"]) is not None

    # Place READY order and run dispatch
    order = await create_paid_order(
        client,
        cust["token"],
        rest["id"],
        menu_item_id,
        restaurant_token=rest["token"],
        ready=True,
    )

    async with test_env["session_factory"]() as session:
        result = await DispatchService(session, redis).process_dispatch_event(UUID(order["id"]))

    assert result["status"] == "offered"
    assert result["rider_id"] == rider_far["id"]

    # Offline rider must see zero offers
    close_offers = await client.get(
        f"/api/riders/{rider_close['id']}/offers",
        headers={"Authorization": f"Bearer {rider_close['token']}"},
    )
    assert close_offers.status_code == 200
    assert close_offers.json() == {"offers": []}

    # Online rider sees EXACT required format: {"offers": [{"offer_id", "order_id"}]}
    far_offers = await client.get(
        f"/api/riders/{rider_far['id']}/offers",
        headers={"Authorization": f"Bearer {rider_far['token']}"},
    )
    assert far_offers.status_code == 200
    body = far_offers.json()
    assert list(body.keys()) == ["offers"]
    assert len(body["offers"]) == 1
    assert set(body["offers"][0].keys()) == {"offer_id", "order_id"}
    assert body["offers"][0]["order_id"] == order["id"]


@pytest.mark.asyncio
async def test_offline_rider_worker_sweeps_silent_riders_and_redispatches(client, test_env):
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 30.9010, "lng": 75.8573},
                "rider_capacity": 2,
            },
        )
    ).json()

    rider1 = actors["riders"][0]
    rider2 = actors["riders"][1]
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]
    rest_detail = (await client.get(f"/api/restaurants/{rest['id']}")).json()
    menu_item_id = rest_detail["menu_items"][0]["id"]

    order = await create_paid_order(
        client,
        cust["token"],
        rest["id"],
        menu_item_id,
        restaurant_token=rest["token"],
        ready=True,
    )

    redis = test_env["redis"]
    async with test_env["session_factory"]() as session:
        res1 = await DispatchService(session, redis).process_dispatch_event(UUID(order["id"]))
    assert res1["status"] == "offered"
    first_rider = res1["rider_id"]
    other_rider = rider2["id"] if first_rider == rider1["id"] else rider1["id"]

    # Simulate first_rider going silent for 75 seconds in Redis
    await redis.zadd(RIDERS_LAST_SEEN_KEY, {first_rider: time.time() - 75})

    async with test_env["session_factory"]() as session:
        swept = await RiderService(session, redis).mark_stale_riders_offline()
        assert UUID(first_rider) in swept
        cancelled = await DispatchService(session, redis).cancel_offers_for_offline_riders(swept)
        assert cancelled == 1
        res2 = await DispatchService(session, redis).process_dispatch_event(UUID(order["id"]))

    assert res2["status"] == "offered"
    assert res2["rider_id"] == other_rider

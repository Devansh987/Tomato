"""SSE tracking stream and ETA endpoint tests."""

import pytest

from app.tests.conftest import create_paid_order


@pytest.mark.asyncio
async def test_sse_tracking_delivers_snapshot_events(client):
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": 1,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 30.9010, "lng": 75.8573},
                "rider_capacity": 2,
            },
        )
    ).json()
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]
    rest_detail = (await client.get(f"/api/restaurants/{rest['id']}")).json()
    menu_item_id = rest_detail["menu_items"][0]["id"]

    order = await create_paid_order(
        client, cust["token"], rest["id"], menu_item_id, rest["token"], accept=True
    )

    # Check ETA endpoint
    eta_resp = await client.get(
        f"/api/orders/{order['id']}/eta",
        headers={"Authorization": f"Bearer {cust['token']}"},
    )
    assert eta_resp.status_code == 200
    assert eta_resp.json()["eta_minutes"] is not None

    # Stream initial snapshot events via SSE (cap at 2 events so test finishes immediately)
    async with client.stream(
        "GET",
        f"/api/orders/{order['id']}/track?max_events=2",
        headers={"Authorization": f"Bearer {cust['token']}"},
    ) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]
        body = (await resp.aread()).decode("utf-8")

    assert "event: order_status" in body
    assert "event: eta" in body
    assert order["id"] in body

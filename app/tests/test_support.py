"""Grounded AI customer support and delay classification tests."""

from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import update

from app.models.base import DelayReason, utcnow
from app.models.order import Order
from app.services.dispatch_service import DispatchService
from app.tests.conftest import create_paid_order


@pytest.mark.asyncio
async def test_ai_support_calls_tools_and_is_grounded(client, test_env):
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
    rider = actors["riders"][0]
    rest_detail = (await client.get(f"/api/restaurants/{rest['id']}")).json()
    menu_item_id = rest_detail["menu_items"][0]["id"]

    order = await create_paid_order(
        client, cust["token"], rest["id"], menu_item_id, rest["token"], ready=True
    )

    # Before rider assignment -> must honestly report rider location unavailable
    ask1 = await client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"order_id": order["id"], "question": "Where is my order?"},
    )
    assert ask1.status_code == 200, ask1.text
    data1 = ask1.json()
    assert data1["grounded"] is True
    tool_names = [t["tool"] for t in data1["tools_called"]]
    assert set(tool_names) == {
        "get_order_details",
        "get_rider_location",
        "calculate_eta",
        "get_order_status_history",
    }
    assert "unavailable" in data1["answer"].lower() or "no rider" in data1["answer"].lower()

    # Now simulate RIDER_UNAVAILABLE delay by aging ready_at & running dispatch with no error
    async with test_env["session_factory"]() as session:
        await session.execute(
            update(Order)
            .where(Order.id == UUID(order["id"]))
            .values(ready_at=utcnow() - timedelta(seconds=240))
        )
        await session.commit()

    ask_delay = await client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"order_id": order["id"], "question": "Why is my order late?"},
    )
    assert ask_delay.status_code == 200
    assert ask_delay.json()["is_delayed"] is True
    assert ask_delay.json()["delay_reason"] == DelayReason.DISPATCH_TIMEOUT.value

    # Dispatch & accept order -> AI support now reports real live rider coordinates
    redis = test_env["redis"]
    async with test_env["session_factory"]() as session:
        res = await DispatchService(session, redis).process_dispatch_event(UUID(order["id"]))
    assert res["status"] == "offered"
    acc = await client.post(
        f"/api/riders/{rider['id']}/offers/{res['offer_id']}/accept",
        headers={"Authorization": f"Bearer {rider['token']}"},
    )
    assert acc.status_code == 200

    ask2 = await client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"order_id": order["id"], "question": "When will my order arrive and where is the rider?"},
    )
    assert ask2.status_code == 200
    data2 = ask2.json()
    assert "30.90" in data2["answer"]
    assert "minutes" in data2["answer"].lower()

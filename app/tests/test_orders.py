"""Order idempotency, server-side pricing, state machine, and cancellation tests."""

import asyncio
import json

import pytest

from app.tests.conftest import create_paid_order, sign_webhook_header


async def _seed_basic(client):
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": 1,
                "restaurants": 1,
                "customers": 2,
                "near": {"lat": 30.9010, "lng": 75.8573},
                "rider_capacity": 2,
            },
        )
    ).json()
    rest = actors["restaurants"][0]
    rest_detail = (await client.get(f"/api/restaurants/{rest['id']}")).json()
    menu_item_id = rest_detail["menu_items"][0]["id"]
    return actors, rest, menu_item_id


@pytest.mark.asyncio
async def test_order_idempotency_and_server_total(client):
    actors, rest, menu_item_id = await _seed_basic(client)
    cust_tok = actors["customers"][0]["token"]

    # Missing Idempotency-Key fails
    no_key = await client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_tok}"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"menu_item_id": menu_item_id, "quantity": 2}],
            "delivery_address": "Test Lane",
            "delivery_latitude": 30.905,
            "delivery_longitude": 75.860,
        },
    )
    assert no_key.status_code == 400
    assert no_key.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

    payload = {
        "restaurant_id": rest["id"],
        "items": [{"menu_item_id": menu_item_id, "quantity": 2}],
        "delivery_address": "Test Lane",
        "delivery_latitude": 30.905,
        "delivery_longitude": 75.860,
    }
    headers = {"Authorization": f"Bearer {cust_tok}", "Idempotency-Key": "idem-unique-1"}

    # First creation succeeds; server computes total = 2*200 (400) + 5% tax (20) + 30 fee = 450.00
    r1 = await client.post("/api/orders", headers=headers, json=payload)
    assert r1.status_code == 201, r1.text
    order1 = r1.json()
    assert order1["subtotal_amount"] == "400.00"
    assert order1["tax_amount"] == "20.00"
    assert order1["delivery_fee"] == "30.00"
    assert order1["total_amount"] == "450.00"

    # Replay with exact same key & payload returns same order
    r2 = await client.post("/api/orders", headers=headers, json=payload)
    assert r2.status_code == 200
    assert r2.headers.get("X-Idempotent-Replay") == "true"
    assert r2.json()["id"] == order1["id"]

    # Reuse same key with DIFFERENT payload returns 409 Conflict
    diff_payload = {**payload, "delivery_address": "Different Address"}
    r3 = await client.post("/api/orders", headers=headers, json=diff_payload)
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


@pytest.mark.asyncio
async def test_concurrent_duplicate_order_requests(client):
    actors, rest, menu_item_id = await _seed_basic(client)
    cust_tok = actors["customers"][0]["token"]
    payload = {
        "restaurant_id": rest["id"],
        "items": [{"menu_item_id": menu_item_id, "quantity": 1}],
        "delivery_address": "Race Street",
        "delivery_latitude": 30.905,
        "delivery_longitude": 75.860,
    }
    headers = {"Authorization": f"Bearer {cust_tok}", "Idempotency-Key": "idem-race-key"}

    results = await asyncio.gather(
        *[client.post("/api/orders", headers=headers, json=payload) for _ in range(5)]
    )
    assert all(r.status_code in (200, 201) for r in results)
    ids = {r.json()["id"] for r in results}
    assert len(ids) == 1


@pytest.mark.asyncio
async def test_state_machine_and_payment_gate(client):
    actors, rest, menu_item_id = await _seed_basic(client)
    cust_tok = actors["customers"][0]["token"]
    other_cust_tok = actors["customers"][1]["token"]
    rest_tok = rest["token"]

    # Place unpaid order
    resp = await client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_tok}", "Idempotency-Key": "sm-key-1"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"menu_item_id": menu_item_id, "quantity": 1}],
            "delivery_address": "State St",
            "delivery_latitude": 30.905,
            "delivery_longitude": 75.860,
        },
    )
    assert resp.status_code == 201
    order = resp.json()

    # Another customer cannot view order
    forbidden_view = await client.get(
        f"/api/orders/{order['id']}",
        headers={"Authorization": f"Bearer {other_cust_tok}"},
    )
    assert forbidden_view.status_code == 403

    # Cannot transition to ACCEPTED before payment succeeds
    unpaid_accept = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest_tok}"},
        json={"status": "ACCEPTED"},
    )
    assert unpaid_accept.status_code == 409
    assert unpaid_accept.json()["error"]["code"] == "PAYMENT_REQUIRED"

    # Cannot skip directly PLACED -> READY
    skip_ready = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest_tok}"},
        json={"status": "READY"},
    )
    assert skip_ready.status_code == 409
    assert skip_ready.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

    # Complete payment via signed webhook
    wh_body = json.dumps(
        {
            "id": "pay-sm-1",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": float(order["total_amount"])},
        }
    ).encode("utf-8")
    sig = sign_webhook_header("whsec_aiopen_r2_test", wh_body)
    assert (
        await client.post(
            "/api/payments/webhook",
            content=wh_body,
            headers={"Content-Type": "application/json", "X-Signature": sig},
        )
    ).status_code == 200

    # Now ACCEPTED -> READY succeeds and records history
    acc = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest_tok}"},
        json={"status": "ACCEPTED"},
    )
    assert acc.status_code == 200
    rdy = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest_tok}"},
        json={"status": "READY"},
    )
    assert rdy.status_code == 200

    # Customer cannot cancel once READY
    cust_cancel = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {cust_tok}"},
        json={"status": "CANCELLED"},
    )
    assert cust_cancel.status_code == 403

    # Restaurant can cancel from READY, and cancelled is terminal
    rest_cancel = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest_tok}"},
        json={"status": "CANCELLED", "reason": "Kitchen closed"},
    )
    assert rest_cancel.status_code == 200
    assert rest_cancel.json()["status"] == "CANCELLED"
    assert len(rest_cancel.json()["status_history"]) == 4

    after_cancel = await client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest_tok}"},
        json={"status": "READY"},
    )
    assert after_cancel.status_code == 409

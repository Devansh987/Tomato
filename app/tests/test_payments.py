"""Payment webhook HMAC signature, replay protection, and amount validation tests."""

import json
import time

import pytest

from app.tests.conftest import sign_webhook_header


async def _create_order(client):
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": 0,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 30.901, "lng": 75.857},
                "rider_capacity": 2,
            },
        )
    ).json()
    rest = actors["restaurants"][0]
    rest_detail = (await client.get(f"/api/restaurants/{rest['id']}")).json()
    menu_item_id = rest_detail["menu_items"][0]["id"]
    cust_tok = actors["customers"][0]["token"]
    resp = await client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_tok}", "Idempotency-Key": "wh-order-1"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"menu_item_id": menu_item_id, "quantity": 1}],
            "delivery_address": "Webhook Road",
            "delivery_latitude": 30.905,
            "delivery_longitude": 75.860,
        },
    )
    assert resp.status_code == 201
    return resp.json(), cust_tok


@pytest.mark.asyncio
async def test_webhook_forged_signature_and_stale_timestamp_rejected(client):
    order, _ = await _create_order(client)
    body = json.dumps(
        {
            "id": "evt-forged",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": float(order["total_amount"])},
        }
    ).encode("utf-8")

    # Missing header
    assert (
        await client.post("/api/payments/webhook", content=body, headers={"Content-Type": "application/json"})
    ).status_code == 401

    # Forged signature with wrong secret
    bad_sig = sign_webhook_header("wrong_secret", body)
    resp = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": bad_sig},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "INVALID_WEBHOOK_SIGNATURE"

    # Tampered raw body (whitespace/value change invalidates HMAC)
    valid_sig = sign_webhook_header("whsec_aiopen_r2_test", body)
    tampered = body + b" "
    resp_tampered = await client.post(
        "/api/payments/webhook",
        content=tampered,
        headers={"Content-Type": "application/json", "X-Signature": valid_sig},
    )
    assert resp_tampered.status_code == 401

    # Stale timestamp replay attack (10 minutes old)
    stale_ts = int(time.time()) - 600
    stale_sig = sign_webhook_header("whsec_aiopen_r2_test", body, timestamp=stale_ts)
    resp_stale = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": stale_sig},
    )
    assert resp_stale.status_code == 401
    assert resp_stale.json()["error"]["code"] == "STALE_WEBHOOK_TIMESTAMP"


@pytest.mark.asyncio
async def test_webhook_amount_mismatch_rejected(client):
    order, cust_tok = await _create_order(client)
    body = json.dumps(
        {
            "id": "evt-wrong-amt",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": 1.00},
        }
    ).encode("utf-8")
    sig = sign_webhook_header("whsec_aiopen_r2_test", body)
    resp = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "PAYMENT_AMOUNT_MISMATCH"

    # Payment status remains PENDING
    pay = await client.get(
        f"/api/payments/order/{order['id']}",
        headers={"Authorization": f"Bearer {cust_tok}"},
    )
    assert pay.status_code == 200
    assert pay.json()["status"] == "PENDING"


@pytest.mark.asyncio
async def test_webhook_idempotency_and_replay_deduplication(client):
    order, cust_tok = await _create_order(client)
    body = json.dumps(
        {
            "id": "evt-valid-once",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": float(order["total_amount"])},
        }
    ).encode("utf-8")
    sig = sign_webhook_header("whsec_aiopen_r2_test", body)

    r1 = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "processed"
    assert r1.json()["idempotent"] is False
    assert r1.json()["payment_status"] == "SUCCEEDED"

    # Second delivery with exact same event ID is safely deduplicated
    r2 = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "already_processed"
    assert r2.json()["idempotent"] is True
    assert r2.json()["payment_status"] == "SUCCEEDED"

    # Confirm order payment detail shows SUCCEEDED
    detail = await client.get(
        f"/api/orders/{order['id']}",
        headers={"Authorization": f"Bearer {cust_tok}"},
    )
    assert detail.status_code == 200
    assert detail.json()["payment"]["status"] == "SUCCEEDED"

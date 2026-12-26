"""High-scale Tomato delivery & rider dispatch load simulator.

Simulates:
- 100 online riders moving across geographical coordinates and pinging every 5 seconds
- 200 concurrent orders placed with idempotency keys & signed payment webhooks
- Restaurant preparation -> ACCEPTED -> READY events
- Automatic rider offer polling & acceptance
- Latency, throughput, assignment success, and failure metrics report

Run:
    python scripts/simulator.py --base-url http://localhost:8000 --riders 100 --orders 200
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import random
import statistics
import time
import uuid
from dataclasses import dataclass, field

import httpx


@dataclass
class SimMetrics:
    orders_created: int = 0
    orders_paid: int = 0
    orders_ready: int = 0
    offers_accepted: int = 0
    offers_rejected_conflict: int = 0
    orders_failed: int = 0
    location_pings_sent: int = 0
    location_pings_failed: int = 0
    dispatch_latencies_ms: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def sign_webhook(secret: str, raw_body: bytes, ts: int | None = None) -> str:
    timestamp = int(time.time()) if ts is None else ts
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


async def seed_actors(
    client: httpx.AsyncClient,
    riders: int,
    restaurants: int,
    customers: int,
    lat: float,
    lng: float,
    capacity: int,
) -> dict:
    resp = await client.post(
        "/api/eval/actors",
        json={
            "riders": riders,
            "restaurants": restaurants,
            "customers": customers,
            "near": {"lat": lat, "lng": lng},
            "rider_capacity": capacity,
        },
        timeout=60.0,
    )
    resp.raise_for_status()
    return resp.json()


async def fetch_restaurant_menus(
    client: httpx.AsyncClient, restaurants: list[dict]
) -> dict[str, str]:
    menu_map: dict[str, str] = {}
    for rest in restaurants:
        r = await client.get(f"/api/restaurants/{rest['id']}", timeout=15.0)
        r.raise_for_status()
        items = r.json().get("menu_items", [])
        if items:
            menu_map[rest["id"]] = items[0]["id"]
    return menu_map


async def rider_loop(
    client: httpx.AsyncClient,
    rider: dict,
    center_lat: float,
    center_lng: float,
    stop_event: asyncio.Event,
    metrics: SimMetrics,
    accepted_orders: dict[str, float],
    ready_times: dict[str, float],
    lock: asyncio.Lock,
) -> None:
    rider_id = rider["id"]
    headers = {"Authorization": f"Bearer {rider['token']}"}
    lat = center_lat + random.uniform(-0.02, 0.02)
    lng = center_lng + random.uniform(-0.02, 0.02)
    last_ping = 0.0

    while not stop_event.is_set():
        now = time.monotonic()
        # Send GPS ping every 5 seconds
        if now - last_ping >= 5.0:
            lat += random.uniform(-0.0005, 0.0005)
            lng += random.uniform(-0.0005, 0.0005)
            try:
                resp = await client.post(
                    f"/api/riders/{rider_id}/location",
                    headers=headers,
                    json={
                        "latitude": round(lat, 6),
                        "longitude": round(lng, 6),
                        "timestamp": time.time(),
                    },
                    timeout=10.0,
                )
                if resp.status_code == 200:
                    metrics.location_pings_sent += 1
                else:
                    metrics.location_pings_failed += 1
            except Exception:
                metrics.location_pings_failed += 1
            last_ping = now

        # Poll pending offers and accept them
        try:
            offers_resp = await client.get(
                f"/api/riders/{rider_id}/offers",
                headers=headers,
                timeout=10.0,
            )
            if offers_resp.status_code == 200:
                offers = offers_resp.json().get("offers", [])
                for offer in offers:
                    offer_id = offer["offer_id"]
                    order_id = offer["order_id"]
                    accept_resp = await client.post(
                        f"/api/riders/{rider_id}/offers/{offer_id}/accept",
                        headers=headers,
                        timeout=10.0,
                    )
                    if accept_resp.status_code == 200:
                        metrics.offers_accepted += 1
                        async with lock:
                            if order_id not in accepted_orders:
                                accepted_orders[order_id] = time.perf_counter()
                                if order_id in ready_times:
                                    latency_ms = (
                                        accepted_orders[order_id] - ready_times[order_id]
                                    ) * 1000.0
                                    metrics.dispatch_latencies_ms.append(latency_ms)
                        # Complete delivery shortly after so rider capacity frees up cleanly
                        await client.post(
                            f"/api/orders/{order_id}/status",
                            headers=headers,
                            json={"status": "PICKED_UP", "reason": "Simulator pickup"},
                            timeout=10.0,
                        )
                        await asyncio.sleep(random.uniform(0.1, 0.3))
                        await client.post(
                            f"/api/orders/{order_id}/status",
                            headers=headers,
                            json={"status": "DELIVERED", "reason": "Simulator delivered"},
                            timeout=10.0,
                        )
                    else:
                        metrics.offers_rejected_conflict += 1
        except Exception:
            pass

        await asyncio.sleep(0.5)


async def simulate_order(
    client: httpx.AsyncClient,
    idx: int,
    customer: dict,
    restaurant: dict,
    menu_item_id: str,
    center_lat: float,
    center_lng: float,
    webhook_secret: str,
    metrics: SimMetrics,
    ready_times: dict[str, float],
    lock: asyncio.Lock,
    sem: asyncio.Semaphore,
) -> None:
    async with sem:
        try:
            cust_headers = {
                "Authorization": f"Bearer {customer['token']}",
                "Idempotency-Key": f"sim-order-{uuid.uuid4().hex}",
            }
            rest_headers = {"Authorization": f"Bearer {restaurant['token']}"}

            # 1. Create order
            create_resp = await client.post(
                "/api/orders",
                headers=cust_headers,
                json={
                    "restaurant_id": restaurant["id"],
                    "items": [{"menu_item_id": menu_item_id, "quantity": 1}],
                    "delivery_address": f"Simulator House #{idx}",
                    "delivery_latitude": round(center_lat + random.uniform(-0.02, 0.02), 6),
                    "delivery_longitude": round(center_lng + random.uniform(-0.02, 0.02), 6),
                },
                timeout=15.0,
            )
            create_resp.raise_for_status()
            order = create_resp.json()
            order_id = order["id"]
            total_amount = float(order["total_amount"])
            metrics.orders_created += 1

            # 2. Signed payment webhook
            wh_payload = json.dumps(
                {
                    "id": f"sim-pay-{uuid.uuid4().hex}",
                    "type": "payment.succeeded",
                    "data": {"order_id": order_id, "amount": total_amount},
                }
            ).encode("utf-8")
            sig = sign_webhook(webhook_secret, wh_payload)
            wh_resp = await client.post(
                "/api/payments/webhook",
                content=wh_payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Signature": sig,
                },
                timeout=15.0,
            )
            wh_resp.raise_for_status()
            metrics.orders_paid += 1

            # 3. Restaurant ACCEPT
            acc_resp = await client.post(
                f"/api/orders/{order_id}/status",
                headers=rest_headers,
                json={"status": "ACCEPTED", "reason": "Simulator accepted"},
                timeout=15.0,
            )
            acc_resp.raise_for_status()

            # 4. Simulated kitchen prep time
            await asyncio.sleep(random.uniform(0.1, 0.8))

            # 5. Restaurant marks READY -> triggers async Redis Stream dispatch
            async with lock:
                ready_times[order_id] = time.perf_counter()
            ready_resp = await client.post(
                f"/api/orders/{order_id}/status",
                headers=rest_headers,
                json={"status": "READY", "reason": "Simulator food ready"},
                timeout=15.0,
            )
            ready_resp.raise_for_status()
            metrics.orders_ready += 1
        except Exception as exc:
            metrics.orders_failed += 1
            if len(metrics.errors) < 10:
                metrics.errors.append(f"Order #{idx}: {exc}")


async def run_simulation(args: argparse.Namespace) -> None:
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=100)
    metrics = SimMetrics()
    ready_times: dict[str, float] = {}
    accepted_orders: dict[str, float] = {}
    lock = asyncio.Lock()
    stop_riders = asyncio.Event()

    start_wall = time.perf_counter()
    async with httpx.AsyncClient(base_url=args.base_url, limits=limits) as client:
        print(f"Seeding {args.riders} riders, {args.restaurants} restaurants, {args.customers} customers...")
        actors = await seed_actors(
            client,
            riders=args.riders,
            restaurants=args.restaurants,
            customers=args.customers,
            lat=args.lat,
            lng=args.lng,
            capacity=args.capacity,
        )
        riders = actors["riders"]
        restaurants = actors["restaurants"]
        customers = actors["customers"]
        menu_map = await fetch_restaurant_menus(client, restaurants)

        print("Starting rider location & offer-acceptance loops...")
        rider_tasks = [
            asyncio.create_task(
                rider_loop(
                    client,
                    r,
                    args.lat,
                    args.lng,
                    stop_riders,
                    metrics,
                    accepted_orders,
                    ready_times,
                    lock,
                )
            )
            for r in riders
        ]

        # Give riders one tick to register initial pings
        await asyncio.sleep(0.5)

        print(f"Launching {args.orders} orders (concurrency={args.concurrency})...")
        sem = asyncio.Semaphore(args.concurrency)
        order_tasks = [
            asyncio.create_task(
                simulate_order(
                    client,
                    idx=i,
                    customer=customers[i % len(customers)],
                    restaurant=restaurants[i % len(restaurants)],
                    menu_item_id=menu_map[restaurants[i % len(restaurants)]["id"]],
                    center_lat=args.lat,
                    center_lng=args.lng,
                    webhook_secret=args.webhook_secret,
                    metrics=metrics,
                    ready_times=ready_times,
                    lock=lock,
                    sem=sem,
                )
            )
            for i in range(args.orders)
        ]
        await asyncio.gather(*order_tasks)

        # Wait up to args.wait_seconds for all READY orders to be dispatched & accepted
        deadline = time.perf_counter() + args.wait_seconds
        while time.perf_counter() < deadline:
            if len(accepted_orders) >= metrics.orders_ready:
                break
            await asyncio.sleep(0.5)

        stop_riders.set()
        await asyncio.gather(*rider_tasks, return_exceptions=True)

    total_sec = time.perf_counter() - start_wall
    latencies = metrics.dispatch_latencies_ms
    print("\n================ TOMATO SIMULATION REPORT ================")
    print(f"Elapsed time:            {total_sec:.2f}s")
    print(f"Riders simulated:        {args.riders} (capacity={args.capacity})")
    print(f"Location pings sent:     {metrics.location_pings_sent} (failed={metrics.location_pings_failed})")
    print(f"Orders created:          {metrics.orders_created}")
    print(f"Orders paid (webhook):   {metrics.orders_paid}")
    print(f"Orders marked READY:     {metrics.orders_ready}")
    print(f"Successful assignments:  {len(accepted_orders)}")
    print(f"Unassigned orders:       {max(0, metrics.orders_ready - len(accepted_orders))}")
    print(f"Order failures:          {metrics.orders_failed}")
    print(f"Offer accept conflicts:  {metrics.offers_rejected_conflict}")
    if latencies:
        sorted_lat = sorted(latencies)
        p50 = statistics.median(sorted_lat)
        p95 = sorted_lat[int(0.95 * (len(sorted_lat) - 1))]
        p99 = sorted_lat[int(0.99 * (len(sorted_lat) - 1))]
        print(f"Dispatch latency avg:    {statistics.mean(sorted_lat):.1f} ms")
        print(f"Dispatch latency p50:    {p50:.1f} ms")
        print(f"Dispatch latency p95:    {p95:.1f} ms")
        print(f"Dispatch latency p99:    {p99:.1f} ms")
    else:
        print("Dispatch latency:        N/A (no assignments completed)")
    if metrics.errors:
        print("\nSample errors:")
        for err in metrics.errors:
            print(f"  - {err}")
    print("==========================================================")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Tomato food delivery & dispatch simulator")
    parser.add_argument("--base-url", default="http://localhost:8000", help="Tomato API base URL")
    parser.add_argument("--riders", type=int, default=100, help="Number of riders")
    parser.add_argument("--restaurants", type=int, default=10, help="Number of restaurants")
    parser.add_argument("--customers", type=int, default=20, help="Number of customers")
    parser.add_argument("--orders", type=int, default=200, help="Number of orders to simulate")
    parser.add_argument("--capacity", type=int, default=2, help="Carrying capacity per rider")
    parser.add_argument("--concurrency", type=int, default=25, help="Concurrent order workflows")
    parser.add_argument("--wait-seconds", type=float, default=60.0, help="Max wait for assignments")
    parser.add_argument("--lat", type=float, default=30.9010, help="Center latitude")
    parser.add_argument("--lng", type=float, default=75.8573, help="Center longitude")
    parser.add_argument(
        "--webhook-secret",
        default=os.environ.get("WEBHOOK_SECRET", "whsec_aiopen_r2_test"),
        help="Payment webhook HMAC secret",
    )
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(run_simulation(parse_args()))

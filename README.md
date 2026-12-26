# Tomato – High-Scale Food Delivery & Intelligent Rider Dispatch Backend

Production-quality FastAPI backend built for **50,000+ orders/day** in a single city with sub-second asynchronous rider dispatch, Redis GEO location tracking, PostgreSQL concurrency safety, HMAC-signed payment webhooks, real-time SSE tracking, and grounded AI customer support.

## Architecture

One deployable FastAPI application + one dedicated async background worker process, backed by PostgreSQL 16 and Redis 7.

```
app/
  main.py                  # FastAPI entrypoint, middleware, OpenAPI (/docs)
  core/                    # Settings, JWT/bcrypt/HMAC security, async DB, Redis, errors, DI
  models/                  # SQLAlchemy 2.0 ORM models with partial unique & CHECK constraints
  schemas/                 # Pydantic v2 request/response schemas
  repositories/            # Async SQLAlchemy data access & SELECT FOR UPDATE helpers
  events/                  # Redis Streams consumer groups & Redis Pub/Sub publishers
  services/                # Auth, Restaurant, Order, Payment, Rider, Dispatch, ETA, SSE, AI Support, Eval
  workers/                 # Async dispatch consumers, outbox poller, offer expiry, offline rider sweep
  api/                     # REST & SSE route handlers
  utils/                   # Haversine geo helpers & order state machine
  migrations/              # Alembic async migrations
  tests/                   # Pytest + HTTPX + Testcontainers integration tests
scripts/
  simulator.py             # 100-rider / 200-order concurrent load simulator
```

## Quick Start (Docker Compose)

```bash
cp .env.example .env
docker compose up --build
```

Services started:
- **API**: http://localhost:8000 (Swagger UI: http://localhost:8000/docs)
- **Worker**: `python -m app.workers.main` (dispatch consumers, outbox poller, offer expiry, offline rider sweep)
- **PostgreSQL 16**: `localhost:5432` (migrations auto-run via `migrate` service)
- **Redis 7**: `localhost:6379` (AOF enabled, `noeviction` policy for Streams integrity)

Health checks:
- `GET /health` (liveness)
- `GET /health/ready` (readiness verifying PostgreSQL + Redis)

## Key API Endpoints

| Method | Endpoint | Auth / Role | Description |
|--------|----------|-------------|-------------|
| `POST` | `/api/auth/register` | Public | Register `CUSTOMER`, `RESTAURANT`, `RIDER`, or `ADMIN` |
| `POST` | `/api/auth/login` | Public | Authenticate and obtain JWT access token |
| `GET` | `/api/auth/me` | Authenticated | Current user profile & actor ID |
| `POST` | `/api/restaurants` | `RESTAURANT`/`ADMIN` | Create restaurant |
| `POST` | `/api/restaurants/{id}/menu` | Owner/`ADMIN` | Add menu item |
| `POST` | `/api/orders` | `CUSTOMER` + `Idempotency-Key` | Place order with server-side total calculation |
| `POST` | `/api/orders/{id}/status` | Role/Ownership | Enforce `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED` & cancellation rules |
| `GET` | `/api/orders/{id}` | Authorized actor | Order detail, payment & assignment info |
| `POST` | `/api/payments/webhook` | HMAC `X-Signature` | Verify raw bytes HMAC-SHA256, replay protection, amount check |
| `POST` | `/api/riders/{id}/location` | Owning `RIDER`/`ADMIN` | Redis GEO update (no PostgreSQL write per 5s ping) |
| `GET` | `/api/riders/{id}/offers` | Owning `RIDER`/`ADMIN` | Returns `{"offers": [{"offer_id", "order_id"}]}` |
| `POST` | `/api/riders/{id}/offers/{offerId}/accept` | Owning `RIDER`/`ADMIN` | Atomic acceptance with `FOR UPDATE` & capacity checks |
| `POST` | `/api/riders/{id}/offers/{offerId}/reject` | Owning `RIDER`/`ADMIN` | Reject offer and immediately trigger re-dispatch |
| `GET` | `/api/orders/{id}/track` | Authorized actor (SSE) | Live `order_status`, `assignment`, `rider_location`, `eta` stream |
| `GET` | `/api/orders/{id}/eta` | Authorized actor | Current ETA estimate |
| `POST` | `/api/support/ask` | Authorized actor | Grounded AI support with real backend tool calls & delay classification |
| `POST` | `/api/eval/actors` | `EVAL_MODE=true` | Seed riders, restaurants, customers, JWTs, and Redis GEO locations |

## Concurrency Safety Guarantees

Every critical dispatch invariant is enforced in PostgreSQL (never in Python memory locks alone):

1. **At most one active offer per order**: Partial unique index `uq_delivery_offers_one_pending_per_order` on `delivery_offers (order_id) WHERE status = 'PENDING'`.
2. **At most one active assignment per order**: Partial unique index `uq_delivery_assignments_one_active_per_order` on `delivery_assignments (order_id) WHERE status IN ('ACTIVE', 'PICKED_UP')`.
3. **Rider capacity never exceeded**: `CHECK (active_order_count >= 0 AND active_order_count <= capacity)` + `SELECT ... FOR UPDATE` on rider rows during acceptance + `SKIP LOCKED` candidate selection across concurrent dispatch workers.
4. **At-least-once dispatch with crash recovery**: Transactional outbox row (`dispatch_jobs`) committed with the `READY` transition + Redis Streams consumer groups + `XAUTOCLAIM` stale pending message recovery + periodic outbox retry poller.
5. **Offline rider exclusion**: Redis `ZSET` (`riders:last_seen`) enforces the 60-second heartbeat cutoff at GEO query time, inside dispatch candidate selection, and via the background `offline_rider_worker`.
6. **Payment webhook security**: Constant-time `hmac.compare_digest` over `f"{t}.{raw_body}"`, timestamp tolerance window, exact decimal amount validation against server order total, and unique `processed_webhook_events.event_id`.

## Order State Machine

```
PLACED ──(payment=SUCCEEDED)──> ACCEPTED ──> READY ──(assigned)──> PICKED_UP ──> DELIVERED
  │                                │           │                       │
  └──> CANCELLED                   └──> CANCELLED                      └──> CANCELLED (ADMIN)
                                               └──> CANCELLED (RESTAURANT/ADMIN)
```

## AI Support Tools & Delay Classification

`POST /api/support/ask` invokes four read-only backend tools before generating any answer:
- `get_order_details(order_id)`
- `get_rider_location(order_id)`
- `calculate_eta(order_id)`
- `get_order_status_history(order_id)`

Delay reasons: `RESTAURANT_DELAY`, `RIDER_UNAVAILABLE`, `TRAFFIC_DELAY`, `DISPATCH_TIMEOUT`, `UNKNOWN`.
Supports `OPENAI_API_KEY`, `GEMINI_API_KEY`, and automatically falls back to a deterministic grounded engine when no LLM key is configured.

## Running Automated Tests

```bash
# Run full suite (uses real PostgreSQL + Redis Testcontainers when Docker is available,
# or async SQLite + fakeredis fallback when running without Docker)
pytest

# Force real Testcontainers PostgreSQL + Redis integration tests
USE_TESTCONTAINERS=1 pytest
```

## Running the Load Simulator

With the API and worker running (`docker compose up --build`):

```bash
python scripts/simulator.py \
  --base-url http://localhost:8000 \
  --riders 100 \
  --restaurants 10 \
  --customers 20 \
  --orders 200 \
  --capacity 2
```

Prints total elapsed time, location pings sent/failed, orders created/paid/ready, successful assignments, conflicts, and dispatch latency (avg, p50, p95, p99).

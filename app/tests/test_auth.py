"""Authentication, RBAC, password hashing, and token expiry tests."""

from datetime import timedelta

import pytest

from app.core.security import create_access_token


@pytest.mark.asyncio
async def test_register_login_and_me(client):
    reg = await client.post(
        "/api/auth/register",
        json={
            "email": "alice@tomato.dev",
            "password": "StrongPassword123!",
            "full_name": "Alice Customer",
            "role": "CUSTOMER",
        },
    )
    assert reg.status_code == 201, reg.text
    data = reg.json()
    assert data["token_type"] == "bearer"
    assert data["user"]["role"] == "CUSTOMER"
    assert "hashed_password" not in data["user"]

    # Duplicate email rejected
    dup = await client.post(
        "/api/auth/register",
        json={
            "email": "alice@tomato.dev",
            "password": "StrongPassword123!",
            "full_name": "Alice Duplicate",
            "role": "CUSTOMER",
        },
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "EMAIL_EXISTS"

    # Login succeeds
    login = await client.post(
        "/api/auth/login",
        json={"email": "alice@tomato.dev", "password": "StrongPassword123!"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]

    # /me returns profile
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "alice@tomato.dev"

    # Bad password rejected with consistent error format
    bad = await client.post(
        "/api/auth/login",
        json={"email": "alice@tomato.dev", "password": "WrongPassword!"},
    )
    assert bad.status_code == 401
    assert "error" in bad.json()
    assert bad.json()["error"]["code"] == "INVALID_CREDENTIALS"


@pytest.mark.asyncio
async def test_expired_and_missing_jwt_rejected(client):
    missing = await client.get("/api/auth/me")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "MISSING_TOKEN"

    expired = create_access_token(
        subject="00000000-0000-0000-0000-000000000001",
        role="CUSTOMER",
        expires_delta=timedelta(seconds=-10),
    )
    resp = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "TOKEN_EXPIRED"


@pytest.mark.asyncio
async def test_role_authorization_enforced(client):
    # Seed customer & restaurant
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": 1,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 30.901, "lng": 75.857},
                "rider_capacity": 2,
            },
        )
    ).json()

    cust_tok = actors["customers"][0]["token"]
    rider_id = actors["riders"][0]["id"]

    # Customer cannot create a restaurant
    resp = await client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {cust_tok}"},
        json={
            "name": "Unauthorized Kitchen",
            "address": "Nowhere",
            "latitude": 30.9,
            "longitude": 75.8,
        },
    )
    assert resp.status_code == 403

    # Customer cannot update rider location
    loc = await client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {cust_tok}"},
        json={"latitude": 30.9, "longitude": 75.8},
    )
    assert loc.status_code == 403

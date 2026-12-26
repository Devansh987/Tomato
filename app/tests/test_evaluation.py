"""Evaluation endpoint exact contract and EVAL_MODE toggle tests."""

import pytest

from app.core.config import get_settings
from app.core.redis import RIDERS_GEO_KEY


@pytest.mark.asyncio
async def test_eval_actors_exact_shape_and_disabled_mode(client, test_env, monkeypatch):
    resp = await client.post(
        "/api/eval/actors",
        json={
            "riders": 5,
            "restaurants": 2,
            "customers": 3,
            "near": {"lat": 30.9010, "lng": 75.8573},
            "rider_capacity": 3,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()

    # Exact top-level keys
    assert set(data.keys()) == {"riders", "restaurants", "customers"}
    assert len(data["riders"]) == 5
    assert len(data["restaurants"]) == 2
    assert len(data["customers"]) == 3

    for r in data["riders"]:
        assert set(r.keys()) == {"id", "token", "capacity"}
        assert r["capacity"] == 3
        # Rider location seeded in Redis GEO
        assert await test_env["redis"].zscore(RIDERS_GEO_KEY, r["id"]) is not None

    for rest in data["restaurants"]:
        assert set(rest.keys()) == {"id", "token"}

    for cust in data["customers"]:
        assert set(cust.keys()) == {"id", "token"}

    # Disable EVAL_MODE -> must return 404
    monkeypatch.setenv("EVAL_MODE", "false")
    get_settings.cache_clear()
    disabled_resp = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 30.9010, "lng": 75.8573},
            "rider_capacity": 2,
        },
    )
    assert disabled_resp.status_code == 404
    assert disabled_resp.json()["error"]["code"] == "EVAL_MODE_DISABLED"

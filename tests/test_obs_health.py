import httpx

import app.main as main
from app.obs import state
from app.obs.metrics import record_llm_call, record_tool_call, record_webhook_event


def _client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test"
    )


async def test_health_ok(db_env):
    state.reset_state()
    async with _client() as client:
        res = await client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["db"] == "ok"
    assert body["sarvam"] == "unknown"
    assert "razorpay_webhook_seen_last_hour" in body
    assert body["business_id"] == "biz_demo"


async def test_health_db_down(db_env, monkeypatch):
    async def fake_db_health():
        return "down", 0, "RuntimeError: db offline"

    monkeypatch.setattr(main, "_db_health", fake_db_health)
    async with _client() as client:
        res = await client.get("/health")
    assert res.status_code == 503
    body = res.json()
    assert body["db"] == "down"
    assert body["error"] == "RuntimeError: db offline"


async def test_health_db_probe_raises_returns_json_503(db_env, monkeypatch):
    async def fake_db_health():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(main, "_db_health", fake_db_health)
    async with _client() as client:
        res = await client.get("/health")
    assert res.status_code == 503
    assert res.headers["content-type"].startswith("application/json")
    body = res.json()
    assert body["db"] == "down"
    assert "RuntimeError" in body["error"]


async def test_db_health_catches_probe_exception(db_env, monkeypatch):
    def fake_session_scope():
        raise RuntimeError("password authentication failed for user \"wrang\"")

    monkeypatch.setattr(main, "session_scope", fake_session_scope)
    db, seen, error = await main._db_health()
    assert db == "down"
    assert seen == 0
    assert error is not None and "password authentication failed" in error


async def test_metrics_endpoint_and_basic_auth(db_env, monkeypatch):
    record_tool_call("get_outstanding", True)
    record_llm_call("v1.1", True)
    record_webhook_event("payment.captured", "captured")
    async with _client() as client:
        res = await client.get("/metrics")
    assert res.status_code == 200
    body = res.text
    for name in (
        "wrang_tool_calls_total",
        "wrang_llm_calls_total",
        "wrang_webhook_events_total",
        "wrang_unverified_claims_gauge",
        "wrang_pending_campaigns_gauge",
    ):
        assert name in body

    monkeypatch.setattr(main.settings, "metrics_basic_auth", "pilot:secret")
    async with _client() as client:
        denied = await client.get("/metrics")
        allowed = await client.get("/metrics", auth=("pilot", "secret"))
    assert denied.status_code == 401
    assert allowed.status_code == 200

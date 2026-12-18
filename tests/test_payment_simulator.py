import json

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.api.webhooks_razorpay import ingest_webhook
from app.config import ConfigError, Settings, get_settings
from app.main import app
from app.models import (
    AuditLog,
    Invoice,
    Payment,
    PaymentAllocation,
    PaymentLink,
    ProcessedWebhookEvent,
)
from app.models.db import session_scope
from mcp_servers.payments.server import create_payment_link


@pytest_asyncio.fixture
async def simulator_env(db_env, monkeypatch):
    monkeypatch.setenv("PAYMENT_MODE", "simulator")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://sim.test")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _create_sim_link(inv):
    created = await create_payment_link([inv["id"]], inv["amount_paise"] / 100)
    assert created["ok"], created
    return created


async def test_simulator_create_payment_link_returns_dev_pay_url(
    simulator_env, first_open_invoice
):
    inv = first_open_invoice
    created = await _create_sim_link(inv)
    assert created["link_id"].startswith("sim_")
    assert created["url"] == f"http://sim.test/dev/pay/{created['link_id']}"
    async with session_scope() as s:
        link = (
            await s.execute(
                select(PaymentLink).where(
                    PaymentLink.razorpay_link_id == created["link_id"]
                )
            )
        ).scalar_one()
    assert link.business_id == "biz_demo"
    assert link.shop_id == inv["shop_id"]
    assert link.invoice_ids_json == [inv["id"]]
    assert link.amount_paise == inv["amount_paise"]
    assert link.status == "pending"
    assert link.expires_at is not None
    assert json.loads(link.notes_json["invoice_ids"]) == [inv["id"]]
    assert link.notes_json["shop_id"] == inv["shop_id"]


async def test_simulated_captured_passes_signed_webhook_and_settles(
    simulator_env, first_open_invoice
):
    inv = first_open_invoice
    created = await _create_sim_link(inv)
    link_id = created["link_id"]
    async with _client() as client:
        page = await client.get(f"/dev/pay/{link_id}")
        assert page.status_code == 200
        assert "Simulate Payment Success" in page.text
        assert "Simulate Payment Failed" in page.text
        assert "Simulate Refund" in page.text
        res = await client.post(
            f"/dev/pay/{link_id}/simulate",
            data={"event_type": "payment.captured"},
            follow_redirects=False,
        )
        assert res.status_code == 303
        assert res.headers["location"] == f"/dev/pay/{link_id}?result=captured"
        done = await client.get(res.headers["location"])
        assert done.status_code == 200
        assert "Payment captured" in done.text

    async with session_scope() as s:
        inv_row = (
            await s.execute(select(Invoice).where(Invoice.id == inv["id"]))
        ).scalar_one()
        payment = (
            await s.execute(
                select(Payment).where(Payment.reference_id == link_id)
            )
        ).scalar_one()
        alloc = (
            await s.execute(
                select(PaymentAllocation).where(PaymentAllocation.invoice_id == inv["id"])
            )
        ).scalar_one()
        processed = (
            await s.execute(select(ProcessedWebhookEvent))
        ).scalars().all()
        link = (
            await s.execute(
                select(PaymentLink).where(PaymentLink.razorpay_link_id == link_id)
            )
        ).scalar_one()
    assert inv_row.status == "paid"
    assert payment.signature_verified is True
    assert payment.razorpay_payment_id.startswith("pay_sim_")
    assert alloc.amount_paise == inv["amount_paise"]
    assert len(processed) == 1
    assert processed[0].header_event_id.startswith("evt_sim_")
    assert link.status == "paid"


async def test_duplicate_simulated_capture_does_not_double_settle(
    simulator_env, first_open_invoice
):
    inv = first_open_invoice
    link_id = (await _create_sim_link(inv))["link_id"]
    async with _client() as client:
        r1 = await client.post(
            f"/dev/pay/{link_id}/simulate",
            data={"event_type": "payment.captured"},
            follow_redirects=False,
        )
        r2 = await client.post(
            f"/dev/pay/{link_id}/simulate",
            data={"event_type": "payment.captured"},
            follow_redirects=False,
        )
    assert r1.status_code == 303
    assert r2.status_code == 303
    async with session_scope() as s:
        payments = (
            await s.execute(
                select(func.count()).select_from(Payment).where(Payment.reference_id == link_id)
            )
        ).scalar_one()
        allocated = (
            await s.execute(
                select(func.coalesce(func.sum(PaymentAllocation.amount_paise), 0)).where(
                    PaymentAllocation.invoice_id == inv["id"]
                )
            )
        ).scalar_one()
        captured_logs = (
            await s.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "payment.captured")
            )
        ).scalar_one()
        processed = (
            await s.execute(select(func.count()).select_from(ProcessedWebhookEvent))
        ).scalar_one()
    assert payments == 1
    assert allocated == inv["amount_paise"]
    assert captured_logs == 1
    assert processed == 1


async def test_simulated_failure_and_refund_flow(simulator_env, first_open_invoice):
    inv = first_open_invoice
    link_id = (await _create_sim_link(inv))["link_id"]
    async with _client() as client:
        failed = await client.post(
            f"/dev/pay/{link_id}/simulate",
            data={"event_type": "payment.failed"},
            follow_redirects=False,
        )
        assert failed.status_code == 303
        assert failed.headers["location"].endswith("?result=failed")
        async with session_scope() as s:
            inv_row = (
                await s.execute(select(Invoice).where(Invoice.id == inv["id"]))
            ).scalar_one()
            failed_log = (
                await s.execute(
                    select(AuditLog).where(AuditLog.action == "payment.failed")
                )
            ).scalar_one()
            link = (
                await s.execute(
                    select(PaymentLink).where(PaymentLink.razorpay_link_id == link_id)
                )
            ).scalar_one()
        assert inv_row.status == "open"
        assert failed_log is not None
        assert link.status == "failed"

        # Refund is disabled until a successful payment exists.
        page = await client.get(f"/dev/pay/{link_id}")
        assert 'disabled title="Simulate a successful payment first"' in page.text

        ok = await client.post(
            f"/dev/pay/{link_id}/simulate",
            data={"event_type": "payment.captured"},
            follow_redirects=False,
        )
        assert ok.status_code == 303
        refunded = await client.post(
            f"/dev/pay/{link_id}/simulate",
            data={"event_type": "refund.processed"},
            follow_redirects=False,
        )
        assert refunded.status_code == 303
        assert refunded.headers["location"].endswith("?result=refunded")
        done = await client.get(refunded.headers["location"])
        assert "Refund processed" in done.text

    async with session_scope() as s:
        inv_row = (
            await s.execute(select(Invoice).where(Invoice.id == inv["id"]))
        ).scalar_one()
        payment = (
            await s.execute(select(Payment).where(Payment.reference_id == link_id))
        ).scalar_one()
        link = (
            await s.execute(
                select(PaymentLink).where(PaymentLink.razorpay_link_id == link_id)
            )
        ).scalar_one()
    assert inv_row.status == "open"
    assert payment.status == "reversed"
    assert link.status == "refunded"


async def test_forged_signature_on_signed_ingest_returns_400(
    simulator_env, first_open_invoice
):
    inv = first_open_invoice
    event = {
        "id": "evt_forged_sim",
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_forged_sim",
                    "amount": inv["amount_paise"],
                    "notes": {
                        "business_id": "biz_demo",
                        "shop_id": inv["shop_id"],
                        "invoice_ids": json.dumps([inv["id"]]),
                    },
                }
            }
        },
    }
    raw = json.dumps(event).encode("utf-8")
    res = await ingest_webhook(raw, "0" * 64, "evt_forged_sim")
    assert res.status_code == 400
    async with session_scope() as s:
        payments = (
            await s.execute(
                select(func.count())
                .select_from(Payment)
                .where(Payment.razorpay_payment_id == "pay_forged_sim")
            )
        ).scalar_one()
        inv_row = (
            await s.execute(select(Invoice).where(Invoice.id == inv["id"]))
        ).scalar_one()
    assert payments == 0
    assert inv_row.status == "open"


def test_prod_refuses_simulator_mode(monkeypatch):
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("PAYMENT_MODE", "simulator")
    with pytest.raises(ConfigError):
        Settings()


async def test_dev_pay_routes_404_in_prod(db_env, first_open_invoice, monkeypatch):
    monkeypatch.setenv("PAYMENT_MODE", "simulator")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://sim.test")
    get_settings.cache_clear()
    link_id = (await _create_sim_link(first_open_invoice))["link_id"]
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("PAYMENT_MODE", "razorpay")
    get_settings.cache_clear()
    try:
        async with _client() as client:
            page = await client.get(f"/dev/pay/{link_id}")
            post = await client.post(
                f"/dev/pay/{link_id}/simulate",
                data={"event_type": "payment.captured"},
            )
        assert page.status_code == 404
        assert post.status_code == 404
    finally:
        get_settings.cache_clear()

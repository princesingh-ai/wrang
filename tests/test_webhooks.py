import json
import logging

import httpx
from sqlalchemy import func, select

from app.api import webhooks_razorpay
from app.api.webhooks_razorpay import process_event
from app.main import app
from app.models import (
    AuditLog,
    Invoice,
    Payment,
    PaymentLink,
    ProcessedWebhookEvent,
    Shop,
    Transaction,
)
from app.models.db import session_scope
from app.services.webhook_verify import sign_webhook_body, verify_webhook_signature


def _captured(event_id, payment_id, amount_paise, notes):
    return {
        "id": event_id,
        "event": "payment.captured",
        "payload": {
            "payment": {"entity": {"id": payment_id, "amount": amount_paise, "notes": notes}}
        },
    }


def test_signature_verification():
    raw = b'{"hello":"world"}'
    sig = sign_webhook_body(raw, "shh")
    assert verify_webhook_signature(raw, sig, "shh") is True
    assert verify_webhook_signature(raw, sig, "other") is False
    assert verify_webhook_signature(raw + b" ", sig, "shh") is False


async def test_captured_exact_settles_and_is_idempotent(first_open_invoice):
    inv = first_open_invoice
    notes = {
        "business_id": "biz_demo",
        "shop_id": inv["shop_id"],
        "invoice_ids": json.dumps([inv["id"]]),
    }
    event = _captured("evt_1", "pay_1", inv["amount_paise"], notes)
    r1 = await process_event(event)
    assert r1["ok"] and r1["status"] == "settled"
    r2 = await process_event(event)
    assert r2.get("idempotent") is True
    # Different event id but same payment id must not double-credit.
    event_dup = _captured("evt_2", "pay_1", inv["amount_paise"], notes)
    r3 = await process_event(event_dup)
    assert r3.get("idempotent") is True
    async with session_scope() as s:
        count = (
            await s.execute(
                select(func.count())
                .select_from(Payment)
                .where(Payment.razorpay_payment_id == "pay_1")
            )
        ).scalar_one()
        status = (
            await s.execute(select(Invoice.status).where(Invoice.id == inv["id"]))
        ).scalar_one()
    assert count == 1
    assert status == "paid"


async def test_captured_payment_records_transaction_and_recomputes_score(
    first_open_invoice,
):
    inv = first_open_invoice
    notes = {
        "business_id": "biz_demo",
        "shop_id": inv["shop_id"],
        "invoice_ids": json.dumps([inv["id"]]),
    }
    event = _captured("evt_score", "pay_score", inv["amount_paise"], notes)
    res = await process_event(event)
    assert res["ok"] and res["status"] == "settled"
    async with session_scope() as s:
        tx = (
            await s.execute(
                select(Transaction).where(Transaction.external_id == "pay_score")
            )
        ).scalar_one()
        shop = await s.get(Shop, inv["shop_id"])
        assert tx.source == "razorpay_webhook"
        assert tx.direction == "credit"
        assert tx.invoice_no == inv["invoice_no"]
        assert float(tx.amount) == inv["amount_paise"] / 100
        assert shop.total_transactions == 1
        assert shop.score_computed_at is not None
        assert shop.credit_score is None
        assert shop.credibility_label == "New"
    duplicate = await process_event(
        _captured("evt_score_2", "pay_score", inv["amount_paise"], notes)
    )
    assert duplicate.get("idempotent") is True
    async with session_scope() as s:
        count = (
            await s.execute(
                select(func.count())
                .select_from(Transaction)
                .where(Transaction.external_id == "pay_score")
            )
        ).scalar_one()
        assert count == 1


async def test_partial_creates_balance_link_and_overpay_credits(first_open_invoice):
    inv = first_open_invoice
    notes = {
        "business_id": "biz_demo",
        "shop_id": inv["shop_id"],
        "invoice_ids": json.dumps([inv["id"]]),
    }
    half = inv["amount_paise"] // 2
    r = await process_event(_captured("evt_p", "pay_p", half, notes))
    assert r["status"] == "partially_settled_with_balance_link"
    async with session_scope() as s:
        inv_row = (await s.execute(select(Invoice).where(Invoice.id == inv["id"]))).scalar_one()
        link = (
            (await s.execute(select(PaymentLink).where(PaymentLink.business_id == "biz_demo")))
            .scalars()
            .first()
        )
    assert inv_row.status == "partial"
    assert link is not None and link.amount_paise == inv["amount_paise"] - half

    # Overpay: settle and record unapplied credit.
    r2 = await process_event(_captured("evt_o", "pay_o", inv["amount_paise"] - half + 500, notes))
    assert r2["status"] == "overpaid"
    async with session_scope() as s:
        inv_row = (await s.execute(select(Invoice).where(Invoice.id == inv["id"]))).scalar_one()
        pay = (
            await s.execute(select(Payment).where(Payment.razorpay_payment_id == "pay_o"))
        ).scalar_one()
    assert inv_row.status == "paid"
    assert pay.unapplied is True


async def test_unmatched_payment_queued_and_refund_reverses(first_open_invoice):
    inv = first_open_invoice
    notes = {
        "business_id": "biz_demo",
        "shop_id": inv["shop_id"],
        "invoice_ids": json.dumps([inv["id"]]),
    }
    await process_event(_captured("evt_r1", "pay_r", inv["amount_paise"], notes))
    refund = {
        "id": "evt_ref",
        "event": "refund.processed",
        "payload": {
            "refund": {
                "entity": {"id": "rfnd_1", "payment_id": "pay_r", "amount": inv["amount_paise"]}
            }
        },
    }
    r = await process_event(refund)
    assert r.get("reversed") is True
    async with session_scope() as s:
        status = (
            await s.execute(select(Invoice.status).where(Invoice.id == inv["id"]))
        ).scalar_one()
        pay = (
            await s.execute(select(Payment).where(Payment.razorpay_payment_id == "pay_r"))
        ).scalar_one()
    assert status == "open"
    assert pay.status == "reversed"

    unmatched = await process_event(_captured("evt_u", "pay_u", 50000, {"business_id": "biz_demo"}))
    assert unmatched["status"] == "unapplied_payment"


# --- Review item 1c anti-regression tests: webhook route + dedupe ---

def _client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


async def _post_webhook(raw: bytes, signature: str, header_event_id: str | None = None):
    headers = {"X-Razorpay-Signature": signature, "content-type": "application/json"}
    if header_event_id:
        headers["x-razorpay-event-id"] = header_event_id
    async with _client() as client:
        return await client.post("/webhooks/razorpay", content=raw, headers=headers)


async def test_route_verifies_raw_body_and_forged_signature_400_no_mutation(first_open_invoice):
    inv = first_open_invoice
    notes = {
        "business_id": "biz_demo",
        "shop_id": inv["shop_id"],
        "invoice_ids": json.dumps([inv["id"]]),
    }
    event = _captured("evt_route_raw", "pay_route_raw", inv["amount_paise"], notes)
    # Pretty-printed raw body: signature must cover these exact bytes, not re-dumped JSON.
    raw = json.dumps(event, indent=2).encode("utf-8")
    sig = sign_webhook_body(raw, "whsec_test")

    forged = await _post_webhook(raw, "0" * 64, header_event_id="evt_route_forged")
    assert forged.status_code == 400
    async with session_scope() as s:
        payments = (
            await s.execute(
                select(func.count()).select_from(Payment).where(
                    Payment.razorpay_payment_id == "pay_route_raw"
                )
            )
        ).scalar_one()
        inv_status = (
            await s.execute(select(Invoice.status).where(Invoice.id == inv["id"]))
        ).scalar_one()
    assert payments == 0
    assert inv_status == "open"

    # Re-serializing with different whitespace and signing the original must fail.
    reserialized = json.dumps(event).encode("utf-8")
    mismatch = await _post_webhook(reserialized, sig, header_event_id="evt_route_mismatch")
    assert mismatch.status_code == 400

    ok = await _post_webhook(raw, sig, header_event_id="hdr_route_raw")
    assert ok.status_code == 200
    async with session_scope() as s:
        inv_status = (
            await s.execute(select(Invoice.status).where(Invoice.id == inv["id"]))
        ).scalar_one()
        row = (
            await s.execute(
                select(ProcessedWebhookEvent).where(
                    ProcessedWebhookEvent.header_event_id == "hdr_route_raw"
                )
            )
        ).scalar_one()
        received = (
            await s.execute(
                select(AuditLog).where(AuditLog.action == "webhook.received")
            )
        ).scalar_one()
    assert inv_status == "paid"
    assert row.event_id == "evt_route_raw"
    assert row.header_event_id == "hdr_route_raw"
    assert received.details_json["body_event_id"] == "evt_route_raw"
    assert received.details_json["header_event_id"] == "hdr_route_raw"


async def test_route_duplicate_x_razorpay_event_id_is_noop(first_open_invoice):
    inv = first_open_invoice
    notes = {
        "business_id": "biz_demo",
        "shop_id": inv["shop_id"],
        "invoice_ids": json.dumps([inv["id"]]),
    }
    event = _captured("evt_dup_body", "pay_dup", inv["amount_paise"], notes)
    raw = json.dumps(event).encode("utf-8")
    sig = sign_webhook_body(raw, "whsec_test")

    r1 = await _post_webhook(raw, sig, header_event_id="evt_dup_header")
    r2 = await _post_webhook(raw, sig, header_event_id="evt_dup_header")
    # Same header with a different body event.id must still be deduped by header.
    event_other = _captured("evt_dup_body_2", "pay_dup_other", inv["amount_paise"], notes)
    raw_other = json.dumps(event_other).encode("utf-8")
    r3 = await _post_webhook(
        raw_other, sign_webhook_body(raw_other, "whsec_test"), "evt_dup_header"
    )
    assert r1.status_code == r2.status_code == r3.status_code == 200
    async with session_scope() as s:
        processed = (
            await s.execute(select(func.count()).select_from(ProcessedWebhookEvent))
        ).scalar_one()
        payments = (
            await s.execute(
                select(func.count()).select_from(Payment).where(
                    Payment.razorpay_payment_id.in_(["pay_dup", "pay_dup_other"])
                )
            )
        ).scalar_one()
        captured_logs = (
            await s.execute(
                select(func.count()).select_from(AuditLog).where(
                    AuditLog.action == "payment.captured"
                )
            )
        ).scalar_one()
    assert processed == 1
    assert payments == 1
    assert captured_logs == 1


async def test_score_recompute_failure_does_not_fail_webhook(
    first_open_invoice, monkeypatch, caplog
):
    async def boom(*args, **kwargs):
        raise RuntimeError("score boom")

    monkeypatch.setattr(webhooks_razorpay, "recompute_shop_score", boom)
    inv = first_open_invoice
    notes = {
        "business_id": "biz_demo",
        "shop_id": inv["shop_id"],
        "invoice_ids": json.dumps([inv["id"]]),
    }
    event = _captured(
        "evt_score_fail", "pay_score_fail", inv["amount_paise"], notes
    )
    raw = json.dumps(event).encode("utf-8")
    with caplog.at_level(logging.INFO, logger="wrang.events"):
        res = await _post_webhook(
            raw,
            sign_webhook_body(raw, "whsec_test"),
            header_event_id="hdr_score_fail",
        )
    assert res.status_code == 200
    events = [
        record
        for record in caplog.records
        if record.getMessage() == "score_recompute_failed"
    ]
    assert events
    fields = events[0].event_data["fields"]
    assert fields["business_id"] == "biz_demo"
    assert fields["shop_id"] == inv["shop_id"]
    assert fields["error_class"] == "RuntimeError"
    async with session_scope() as s:
        inv_status = (
            await s.execute(select(Invoice.status).where(Invoice.id == inv["id"]))
        ).scalar_one()
        payment = (
            await s.execute(
                select(Payment).where(Payment.razorpay_payment_id == "pay_score_fail")
            )
        ).scalar_one()
        audit = (
            await s.execute(
                select(AuditLog).where(
                    AuditLog.action == "payment.captured",
                    AuditLog.entity_id == payment.id,
                )
            )
        ).first()
        tx = (
            await s.execute(
                select(Transaction).where(Transaction.external_id == "pay_score_fail")
            )
        ).scalar_one_or_none()
    assert inv_status == "paid"
    assert audit is not None
    assert tx is not None


async def test_payment_failed_does_not_settle(first_open_invoice):
    inv = first_open_invoice
    notes = {
        "business_id": "biz_demo",
        "shop_id": inv["shop_id"],
        "invoice_ids": json.dumps([inv["id"]]),
    }
    event = {
        "id": "evt_fail_body",
        "event": "payment.failed",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_failed",
                    "amount": inv["amount_paise"],
                    "status": "failed",
                    "notes": notes,
                }
            }
        },
    }
    raw = json.dumps(event).encode("utf-8")
    res = await _post_webhook(
        raw, sign_webhook_body(raw, "whsec_test"), header_event_id="evt_fail_header"
    )
    assert res.status_code == 200
    async with session_scope() as s:
        inv_status = (
            await s.execute(select(Invoice.status).where(Invoice.id == inv["id"]))
        ).scalar_one()
        payments = (
            await s.execute(
                select(func.count()).select_from(Payment).where(
                    Payment.razorpay_payment_id == "pay_failed"
                )
            )
        ).scalar_one()
        failed_logs = (
            await s.execute(
                select(func.count()).select_from(AuditLog).where(
                    AuditLog.action == "payment.failed"
                )
            )
        ).scalar_one()
        processed = (
            await s.execute(
                select(ProcessedWebhookEvent).where(
                    ProcessedWebhookEvent.header_event_id == "evt_fail_header"
                )
            )
        ).scalar_one()
    assert inv_status == "open"
    assert payments == 0
    assert failed_logs == 1
    assert processed.event_id == "evt_fail_body"

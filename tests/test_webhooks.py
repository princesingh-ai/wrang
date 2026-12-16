import json

from sqlalchemy import func, select

from app.api.webhooks_razorpay import process_event
from app.models import Invoice, Payment, PaymentLink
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

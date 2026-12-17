"""Razorpay webhook endpoint + dev simulator. Verification happens before parsing."""

import json
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.config import get_settings
from app.core.audit import log_audit
from app.core.idempotency import claim_webhook_event
from app.models import (
    CampaignTarget,
    Invoice,
    Payment,
    PaymentAllocation,
    PaymentClaim,
    PaymentLink,
)
from app.models.base import utcnow
from app.models.db import session_scope
from app.obs.logging import log_event
from app.obs.metrics import record_webhook_event
from app.services.razorpay_client import RazorpayClient
from app.services.webhook_verify import sign_webhook_body, verify_webhook_signature
from mcp_servers.common.ledger_calc import paid_paise_by_invoice
from mcp_servers.common.money import to_paise, to_rupees

router = APIRouter()


def _parse_invoice_ids(notes: dict) -> list[str]:
    raw = notes.get("invoice_ids")
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str) and raw.strip():
        try:
            val = json.loads(raw)
            if isinstance(val, list):
                return [str(x) for x in val]
        except json.JSONDecodeError:
            return []
    return []


def _extract_event(event: dict[str, Any]) -> dict[str, Any]:
    name = event.get("event", "")
    payload = event.get("payload") or {}
    if name in ("payment.captured", "payment.failed"):
        entity = (payload.get("payment") or {}).get("entity") or {}
        return {
            "name": name,
            "payment_id": entity.get("id"),
            "amount_paise": int(entity.get("amount") or 0),
            "notes": entity.get("notes") or {},
            "reference_id": entity.get("reference_id"),
        }
    if name == "order.paid":
        order = (payload.get("order") or {}).get("entity") or {}
        payment = (payload.get("payment") or {}).get("entity") or {}
        entity = payment or order
        return {
            "name": name,
            "payment_id": payment.get("id") or order.get("id"),
            "amount_paise": int(payment.get("amount") or order.get("amount_paid") or 0),
            "notes": entity.get("notes") or {},
            "reference_id": entity.get("receipt") or entity.get("reference_id"),
        }
    if name == "payment_link.paid":
        link = (payload.get("payment_link") or {}).get("entity") or {}
        payment = (payload.get("payment") or {}).get("entity") or {}
        return {
            "name": name,
            "payment_id": payment.get("id") or link.get("id"),
            "amount_paise": int(
                payment.get("amount") or link.get("amount_paid") or link.get("amount") or 0
            ),
            "notes": payment.get("notes") or link.get("notes") or {},
            "reference_id": link.get("reference_id"),
        }
    if name == "refund.processed":
        refund = (payload.get("refund") or {}).get("entity") or {}
        payment = (payload.get("payment") or {}).get("entity") or {}
        return {
            "name": name,
            "payment_id": refund.get("payment_id") or payment.get("id"),
            "amount_paise": int(refund.get("amount") or 0),
            "notes": refund.get("notes") or payment.get("notes") or {},
            "reference_id": refund.get("id"),
        }
    return {"name": name, "payment_id": None}


async def process_event(
    event: dict[str, Any], header_event_id: str | None = None
) -> dict:
    settings = get_settings()
    event_id = str(event.get("id") or "")
    header_event_id = header_event_id or None
    parsed = _extract_event(event)
    name = parsed["name"]
    payment_id = str(parsed.get("payment_id") or "")
    if not event_id or not payment_id:
        return {"ok": False, "error": "missing event id or payment id"}

    async with session_scope() as s:
        if not await claim_webhook_event(
            s, event_id, payment_id, header_event_id=header_event_id
        ):
            record_webhook_event(name, "duplicate")
            log_event(
                "razorpay_webhook",
                event_id=event_id,
                event_type=name,
                outcome="duplicate",
                business_id=parsed.get("notes", {}).get("business_id"),
                shop_id=parsed.get("notes", {}).get("shop_id"),
                invoice_id=(_parse_invoice_ids(parsed.get("notes") or {}) or [None])[0],
            )
            return {"ok": True, "idempotent": True}
        await log_audit(
            s,
            None,
            "webhook.received",
            actor_type="razorpay",
            actor_id=event_id,
            entity_type="payment",
            entity_id=payment_id,
            details={
                "event": name,
                "body_event_id": event_id,
                "header_event_id": header_event_id,
            },
        )

    if name == "payment.failed":
        async with session_scope() as s:
            await log_audit(
                s,
                parsed["notes"].get("business_id") or settings.business_id,
                "payment.failed",
                actor_type="razorpay",
                actor_id=event_id,
                entity_type="payment",
                entity_id=payment_id,
                details={"amount": to_rupees(parsed["amount_paise"])},
            )
        record_webhook_event(name, "failed")
        log_event(
            "razorpay_webhook",
            event_id=event_id,
            event_type=name,
            outcome="failed",
            business_id=parsed.get("notes", {}).get("business_id") or settings.business_id,
            shop_id=parsed.get("notes", {}).get("shop_id"),
            invoice_id=(_parse_invoice_ids(parsed.get("notes") or {}) or [None])[0],
        )
        return {"ok": True, "event": name}

    if name == "refund.processed":
        result = await _process_refund(event_id, payment_id, parsed)
        record_webhook_event(name, "refunded")
        log_event(
            "razorpay_webhook",
            event_id=event_id,
            event_type=name,
            outcome="refunded",
            business_id=parsed.get("notes", {}).get("business_id") or settings.business_id,
            shop_id=parsed.get("notes", {}).get("shop_id"),
            invoice_id=(_parse_invoice_ids(parsed.get("notes") or {}) or [None])[0],
        )
        return result

    if name not in ("payment.captured", "payment_link.paid", "order.paid"):
        return {"ok": True, "ignored": name}

    result = await _process_captured(event_id, payment_id, parsed, settings)
    record_webhook_event(name, "captured")
    log_event(
        "razorpay_webhook",
        event_id=event_id,
        event_type=name,
        outcome="captured",
        business_id=parsed.get("notes", {}).get("business_id") or settings.business_id,
        shop_id=parsed.get("notes", {}).get("shop_id"),
        invoice_id=(_parse_invoice_ids(parsed.get("notes") or {}) or [None])[0],
    )
    return result


async def _process_captured(event_id: str, payment_id: str, parsed: dict, settings) -> dict:
    notes = parsed.get("notes") or {}
    bid = notes.get("business_id") or settings.business_id
    amount_paise = int(parsed.get("amount_paise") or 0)
    shop_id = notes.get("shop_id") or None
    async with session_scope() as s:
        existing = (
            await s.execute(
                select(Payment).where(
                    Payment.business_id == bid, Payment.razorpay_payment_id == payment_id
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            await log_audit(
                s,
                bid,
                "webhook.duplicate_payment",
                entity_type="payment",
                entity_id=existing.id,
                details={"razorpay_payment_id": payment_id},
            )
            record_webhook_event("payment.captured", "duplicate")
            log_event(
                "razorpay_webhook",
                event_id=event_id,
                event_type="payment.captured",
                outcome="duplicate",
                business_id=bid,
                shop_id=shop_id,
                invoice_id=(_parse_invoice_ids(notes) or [None])[0],
            )
            return {"ok": True, "idempotent": True}

        payment = Payment(
            business_id=bid,
            shop_id=shop_id,
            amount_paise=amount_paise,
            source="razorpay_webhook",
            status="captured",
            razorpay_payment_id=payment_id,
            event_id=event_id,
            signature_verified=True,
            method=notes.get("method") or "razorpay",
            reference_id=parsed.get("reference_id"),
            notes_json=notes,
            created_at=utcnow(),
        )
        s.add(payment)
        await s.flush()
        result = await _allocate_payment(s, payment, bid)
        await log_audit(
            s,
            bid,
            "payment.captured",
            actor_type="razorpay",
            actor_id=event_id,
            entity_type="payment",
            entity_id=payment.id,
            details={"amount": to_rupees(amount_paise), "result": result},
        )
        return {"ok": True, "payment_id": payment.id, **result}


async def _allocate_payment(s, payment: Payment, bid: str) -> dict:
    notes = payment.notes_json or {}
    invoice_ids = _parse_invoice_ids(notes)
    ref_id = payment.reference_id or notes.get("reference_id")
    if ref_id and not invoice_ids:
        link = (
            await s.execute(
                select(PaymentLink).where(
                    PaymentLink.business_id == bid,
                    PaymentLink.razorpay_link_id == str(ref_id),
                )
            )
        ).scalar_one_or_none()
        if link is not None:
            invoice_ids = list(link.invoice_ids_json or [])
        else:
            inv = (
                await s.execute(
                    select(Invoice).where(
                        Invoice.business_id == bid, Invoice.invoice_no == str(ref_id)
                    )
                )
            ).scalar_one_or_none()
            if inv is not None:
                invoice_ids = [inv.id]

    invs = []
    if invoice_ids:
        invs = list(
            (
                await s.execute(
                    select(Invoice)
                    .where(Invoice.business_id == bid, Invoice.id.in_(invoice_ids))
                    .order_by(Invoice.due_date.asc())
                )
            )
            .scalars()
            .all()
        )
        if notes.get("shop_id"):
            invs = [i for i in invs if i.shop_id == notes["shop_id"]]

    if not invs:
        payment.unapplied = True
        await s.flush()
        await log_audit(
            s,
            bid,
            "payment.unapplied_payment",
            entity_type="payment",
            entity_id=payment.id,
            details={"amount": to_rupees(payment.amount_paise)},
        )
        return {"status": "unapplied_payment"}

    paid_map = await paid_paise_by_invoice(s, [i.id for i in invs])
    outstanding_before = sum(max(0, i.amount_paise - paid_map.get(i.id, 0)) for i in invs)
    remaining = payment.amount_paise
    for inv in invs:
        if remaining <= 0:
            break
        out = max(0, inv.amount_paise - paid_map.get(inv.id, 0))
        if out <= 0:
            continue
        take = min(remaining, out)
        s.add(
            PaymentAllocation(
                payment_id=payment.id,
                invoice_id=inv.id,
                amount_paise=take,
                created_at=utcnow(),
            )
        )
        paid_map[inv.id] = paid_map.get(inv.id, 0) + take
        remaining -= take
        _refresh_status(inv, paid_map[inv.id])
        if inv.status == "paid":
            claims = (
                (
                    await s.execute(
                        select(PaymentClaim).where(
                            PaymentClaim.invoice_id == inv.id, PaymentClaim.status == "open"
                        )
                    )
                )
                .scalars()
                .all()
            )
            for claim in claims:
                claim.status = "matched"

    outcome = "settled"
    if remaining > 0:
        payment.unapplied = True
        await log_audit(
            s,
            bid,
            "payment.unapplied_credit",
            entity_type="payment",
            entity_id=payment.id,
            details={"unapplied": to_rupees(remaining)},
        )
        outcome = "overpaid"
    elif payment.amount_paise < outstanding_before:
        outcome = "partially_settled"

    if notes.get("campaign_id") and notes.get("shop_id"):
        target = (
            await s.execute(
                select(CampaignTarget).where(
                    CampaignTarget.campaign_id == notes["campaign_id"],
                    CampaignTarget.shop_id == notes["shop_id"],
                )
            )
        ).scalar_one_or_none()
        if target is not None:
            target.status = "paid"

    balance_needed = sum(max(0, i.amount_paise - paid_map.get(i.id, 0)) for i in invs)
    if outcome == "partially_settled" and balance_needed > 0:
        balance_ids = [i.id for i in invs if max(0, i.amount_paise - paid_map.get(i.id, 0)) > 0]
        try:
            link = await RazorpayClient().create_payment_link(
                amount_paise=balance_needed,
                notes={
                    "business_id": bid,
                    "shop_id": notes.get("shop_id", ""),
                    "invoice_ids": json.dumps(balance_ids),
                    "campaign_id": notes.get("campaign_id", ""),
                },
                expire_days=7,
            )
            s.add(
                PaymentLink(
                    business_id=bid,
                    shop_id=notes.get("shop_id") or invs[0].shop_id,
                    invoice_ids_json=balance_ids,
                    amount_paise=balance_needed,
                    razorpay_link_id=link["id"],
                    url=link["short_url"],
                    campaign_id=notes.get("campaign_id") or None,
                )
            )
            await log_audit(
                s,
                bid,
                "payment.balance_link_created",
                entity_type="payment",
                entity_id=payment.id,
                details={"amount": to_rupees(balance_needed)},
            )
            outcome = "partially_settled_with_balance_link"
        except Exception as exc:  # noqa: BLE001
            await log_audit(
                s,
                bid,
                "payment.balance_link_failed",
                entity_type="payment",
                entity_id=payment.id,
                details={"error": str(exc)},
            )
    return {"status": outcome}


async def _process_refund(event_id: str, payment_id: str, parsed: dict) -> dict:
    settings = get_settings()
    notes = parsed.get("notes") or {}
    bid = notes.get("business_id") or settings.business_id
    async with session_scope() as s:
        payment = (
            await s.execute(
                select(Payment).where(
                    Payment.business_id == bid, Payment.razorpay_payment_id == payment_id
                )
            )
        ).scalar_one_or_none()
        if payment is None:
            # Try any business (test refunds may omit notes).
            payment = (
                await s.execute(select(Payment).where(Payment.razorpay_payment_id == payment_id))
            ).scalar_one_or_none()
        if payment is None:
            await log_audit(
                s,
                bid,
                "refund.unknown_payment",
                actor_type="razorpay",
                actor_id=event_id,
                entity_id=payment_id,
                details={"amount": to_rupees(parsed["amount_paise"])},
            )
            return {"ok": True, "unknown_payment": True}
        if payment.status == "reversed":
            return {"ok": True, "idempotent": True}
        payment.status = "reversed"
        allocr = (
            (
                await s.execute(
                    select(PaymentAllocation).where(PaymentAllocation.payment_id == payment.id)
                )
            )
            .scalars()
            .all()
        )
        for alloc in allocr:
            inv = (
                await s.execute(select(Invoice).where(Invoice.id == alloc.invoice_id))
            ).scalar_one_or_none()
            if inv is None:
                continue
            paid_map = await paid_paise_by_invoice(s, [inv.id])
            _refresh_status(inv, paid_map.get(inv.id, 0))
        await log_audit(
            s,
            payment.business_id,
            "refund.processed",
            actor_type="razorpay",
            actor_id=event_id,
            entity_type="payment",
            entity_id=payment.id,
            details={"amount": to_rupees(parsed["amount_paise"])},
        )
        return {"ok": True, "reversed": True}


def _refresh_status(inv: Invoice, paid_paise: int) -> None:
    if inv.status == "disputed":
        return
    if paid_paise >= inv.amount_paise:
        inv.status = "paid"
    elif paid_paise > 0:
        inv.status = "partial"
    else:
        inv.status = "open"


@router.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request, background: BackgroundTasks) -> JSONResponse:
    settings = get_settings()
    raw = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")
    if not verify_webhook_signature(raw, signature, settings.razorpay_webhook_secret):
        record_webhook_event("unknown", "forged")
        log_event(
            "razorpay_webhook",
            event_id=request.headers.get("x-razorpay-event-id") or "unverified",
            event_type="unknown",
            outcome="forged",
        )
        return JSONResponse({"ok": False, "error": "invalid signature"}, status_code=400)
    try:
        event = json.loads(raw)
    except json.JSONDecodeError:
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
    header_event_id = request.headers.get("x-razorpay-event-id") or None
    background.add_task(process_event, event, header_event_id)
    return JSONResponse({"ok": True})


@router.post("/dev/simulate/razorpay")
async def simulate_razorpay(payload: dict[str, Any]) -> JSONResponse:
    settings = get_settings()
    if settings.env != "dev":
        return JSONResponse({"ok": False, "error": "dev only"}, status_code=404)
    event_type = str(payload.get("event_type") or "captured")
    amount_paise = to_paise(payload.get("amount") or 0)
    if amount_paise <= 0:
        return JSONResponse({"ok": False, "error": "amount required"}, status_code=400)
    notes: dict[str, str] = {
        "business_id": str(payload.get("business_id") or settings.business_id),
    }
    if payload.get("invoice_ids"):
        notes["invoice_ids"] = json.dumps([str(x) for x in payload["invoice_ids"]])
    if payload.get("shop_id"):
        notes["shop_id"] = str(payload["shop_id"])
    if payload.get("campaign_id"):
        notes["campaign_id"] = str(payload["campaign_id"])
    payment_id = str(payload.get("payment_id") or f"pay_sim_{uuid4().hex[:12]}")
    event_id = f"evt_sim_{uuid4().hex[:12]}"
    if event_type == "refund":
        event = {
            "id": event_id,
            "event": "refund.processed",
            "payload": {
                "refund": {
                    "entity": {
                        "id": f"rfnd_sim_{uuid4().hex[:12]}",
                        "payment_id": payment_id,
                        "amount": amount_paise,
                        "notes": notes,
                    }
                }
            },
        }
    else:
        event_name = "payment.failed" if event_type == "failed" else "payment.captured"
        event = {
            "id": event_id,
            "event": event_name,
            "payload": {
                "payment": {
                    "entity": {
                        "id": payment_id,
                        "amount": amount_paise,
                        "status": "failed" if event_type == "failed" else "captured",
                        "notes": notes,
                        "reference_id": payload.get("reference_id"),
                    }
                }
            },
        }
    raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
    signature = sign_webhook_body(raw, settings.razorpay_webhook_secret)
    result = await process_event(event, header_event_id=event_id)
    return JSONResponse({"ok": True, "event": event, "signature": signature, "result": result})

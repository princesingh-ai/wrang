"""Razorpay webhook endpoint + dev simulator. Verification happens before parsing."""

import html
import json
import logging
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select

from app.config import get_settings
from app.core.audit import log_audit
from app.core.idempotency import claim_webhook_event
from app.models import (
    Business,
    CampaignTarget,
    Invoice,
    Payment,
    PaymentAllocation,
    PaymentClaim,
    PaymentLink,
    Shop,
    Transaction,
)
from app.models.base import utcnow
from app.models.db import session_scope
from app.obs.logging import log_event
from app.obs.metrics import record_webhook_event
from app.services.credit_score import recompute_shop_score
from app.services.ledger_import import normalize_method
from app.services.razorpay_client import RazorpayClient
from app.services.webhook_verify import sign_webhook_body, verify_webhook_signature
from mcp_servers.common.ledger_calc import paid_paise_by_invoice
from mcp_servers.common.money import to_paise, to_rupees

logger = logging.getLogger(__name__)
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
        try:
            async with s.begin_nested():
                await _record_payment_transaction(s, payment, bid, shop_id)
        except Exception:  # noqa: BLE001
            logger.exception("payment transaction record failed for payment %s", payment_id)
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


async def _record_payment_transaction(
    s, payment: Payment, bid: str, notes_shop_id: str | None
) -> None:
    await s.flush()
    alloc = (
        await s.execute(
            select(Invoice.shop_id, Invoice.invoice_no)
            .join(PaymentAllocation, PaymentAllocation.invoice_id == Invoice.id)
            .where(PaymentAllocation.payment_id == payment.id)
            .order_by(PaymentAllocation.created_at.asc())
        )
    ).first()
    tx_shop_id = notes_shop_id or (alloc[0] if alloc else None)
    if not tx_shop_id:
        return
    invoice_no = alloc[1] if alloc and alloc[0] == tx_shop_id else None
    exists = (
        await s.execute(
            select(Transaction.id).where(
                Transaction.business_id == bid,
                Transaction.external_id == payment.razorpay_payment_id,
            )
        )
    ).first()
    if exists is None:
        raw_method = payment.method or "razorpay"
        method = normalize_method(raw_method) or "other"
        s.add(
            Transaction(
                business_id=bid,
                shop_id=tx_shop_id,
                transaction_date=payment.created_at.date(),
                amount=Decimal(payment.amount_paise) / Decimal(100),
                mode=method,
                method=method,
                raw_method=raw_method,
                direction="credit",
                external_id=payment.razorpay_payment_id,
                source="razorpay_webhook",
                reference=payment.reference_id,
                invoice_no=invoice_no,
                created_at=utcnow(),
            )
        )
        await s.flush()
    try:
        async with s.begin_nested():
            await recompute_shop_score(s, tx_shop_id)
    except Exception as exc:  # noqa: BLE001
        log_event(
            "score_recompute_failed",
            business_id=bid,
            shop_id=tx_shop_id,
            error_class=type(exc).__name__,
        )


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
                    status="pending",
                    expires_at=utcnow() + timedelta(days=7),
                    notes_json=notes,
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


async def ingest_webhook(
    raw: bytes,
    signature: str,
    header_event_id: str | None = None,
    background: BackgroundTasks | None = None,
) -> JSONResponse:
    """Verify signature, parse raw bytes, then process (inline or in background)."""
    settings = get_settings()
    if not verify_webhook_signature(raw, signature, settings.razorpay_webhook_secret):
        record_webhook_event("unknown", "forged")
        log_event(
            "razorpay_webhook",
            event_id=header_event_id or "unverified",
            event_type="unknown",
            outcome="forged",
        )
        return JSONResponse({"ok": False, "error": "invalid signature"}, status_code=400)
    try:
        event = json.loads(raw)
    except json.JSONDecodeError:
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
    if background is not None:
        background.add_task(process_event, event, header_event_id)
        return JSONResponse({"ok": True})
    result = await process_event(event, header_event_id)
    return JSONResponse({"ok": True, "result": result})


@router.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request, background: BackgroundTasks) -> JSONResponse:
    raw = await request.body()
    return await ingest_webhook(
        raw,
        request.headers.get("X-Razorpay-Signature", ""),
        request.headers.get("x-razorpay-event-id") or None,
        background,
    )


_SIM_EVENTS = {
    "payment.captured": "payment.captured",
    "captured": "payment.captured",
    "payment.failed": "payment.failed",
    "failed": "payment.failed",
    "refund.processed": "refund.processed",
    "refund": "refund.processed",
}


def _inr(paise: int) -> str:
    rupees, rem = divmod(max(0, int(paise)), 100)
    text = str(rupees)
    if len(text) > 3:
        head, tail = text[:-3], text[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        text = ",".join(groups) + "," + tail
    return f"₹{text}" + (f".{rem:02d}" if rem else "")


def _sim_payment_id(link_id: str) -> str:
    return f"pay_sim_{link_id}"


def _sim_event_id(link_id: str, event_name: str) -> str:
    if event_name == "payment.captured":
        return f"evt_sim_capture_{link_id}"
    if event_name == "refund.processed":
        return f"evt_sim_refund_{link_id}"
    return f"evt_sim_fail_{link_id}_{uuid4().hex[:8]}"


def _sim_notes(link: PaymentLink, link_id: str) -> dict:
    notes = dict(link.notes_json or {})
    notes.update(
        {
            "business_id": link.business_id,
            "shop_id": link.shop_id,
            "invoice_ids": json.dumps(list(link.invoice_ids_json or [])),
            "link_id": link_id,
        }
    )
    if link.campaign_id:
        notes.setdefault("campaign_id", link.campaign_id)
    return notes


def _build_sim_event(link: PaymentLink, link_id: str, event_name: str) -> dict:
    notes = _sim_notes(link, link_id)
    event_id = _sim_event_id(link_id, event_name)
    payment_id = _sim_payment_id(link_id)
    if event_name == "refund.processed":
        return {
            "id": event_id,
            "event": event_name,
            "payload": {
                "refund": {
                    "entity": {
                        "id": f"rfnd_sim_{link_id}",
                        "payment_id": payment_id,
                        "amount": link.amount_paise,
                        "currency": "INR",
                        "notes": notes,
                    }
                }
            },
        }
    failed = event_name == "payment.failed"
    return {
        "id": event_id,
        "event": event_name,
        "payload": {
            "payment": {
                "entity": {
                    "id": payment_id,
                    "amount": link.amount_paise,
                    "currency": "INR",
                    "status": "failed" if failed else "captured",
                    "method": "upi",
                    "notes": notes,
                    "reference_id": link_id,
                }
            }
        },
    }


def _sim_result_banner(result: str | None) -> str:
    if result == "captured":
        return '<p class="banner ok">Payment captured ✅ — return to Telegram/owner console.</p>'
    if result == "failed":
        return '<p class="banner bad">Failed ❌ — return to Telegram/owner console.</p>'
    if result == "refunded":
        return (
            '<p class="banner">Refund processed — invoice reopened. '
            "Return to Telegram/owner console.</p>"
        )
    return ""


@router.get("/dev/pay/{link_id}", response_class=HTMLResponse)
async def simulator_checkout(link_id: str, request: Request) -> HTMLResponse:
    if get_settings().env != "dev":
        raise HTTPException(status_code=404)
    async with session_scope() as s:
        link = (
            await s.execute(
                select(PaymentLink).where(PaymentLink.razorpay_link_id == link_id)
            )
        ).scalar_one_or_none()
        if link is None:
            raise HTTPException(status_code=404)
        business_name = (
            await s.execute(select(Business.name).where(Business.id == link.business_id))
        ).scalar_one_or_none() or link.business_id
        shop_name = (
            await s.execute(select(Shop.name).where(Shop.id == link.shop_id))
        ).scalar_one_or_none() or link.shop_id
        invoice_rows = (
            await s.execute(
                select(Invoice.invoice_no).where(Invoice.id.in_(list(link.invoice_ids_json or [])))
            )
        ).scalars().all()
        payments = (
            (
                await s.execute(
                    select(Payment).where(
                        Payment.business_id == link.business_id,
                        Payment.reference_id == link_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        notes = dict(link.notes_json or {})
        has_captured = any(p.status == "captured" for p in payments)
        expires = link.expires_at.strftime("%Y-%m-%d %H:%M UTC") if link.expires_at else "—"
        status = link.status or "pending"
        expired = link.expires_at is not None and utcnow() > link.expires_at

    discount_html = ""
    original = notes.get("original_paise")
    discount = notes.get("discount_paise")
    if isinstance(original, int) and isinstance(discount, int):
        discount_html = (
            f"<tr><th>Original</th><td>{_inr(original)}</td></tr>"
            f"<tr><th>Discount</th><td>− {_inr(discount)}</td></tr>"
        )
    capture_allowed = not expired and status in ("pending", "failed")
    fail_allowed = not expired and status == "pending"
    refund_allowed = not expired and status == "paid" and has_captured
    success_disabled = (
        "" if capture_allowed else ' disabled title="Link is expired or already settled"'
    )
    fail_disabled = (
        "" if fail_allowed else ' disabled title="Failure is only allowed while pending"'
    )
    refund_attr = (
        ""
        if refund_allowed
        else ' disabled title="Simulate a successful payment first"'
    )
    refund_confirm = (
        ' onclick="return confirm(\'Refund this simulated payment?\')"'
        if refund_allowed
        else ""
    )
    result = request.query_params.get("result")
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Payment Simulator — {html.escape(business_name)}</title>
<style>
body {{ font-family: -apple-system, system-ui, sans-serif; max-width: 34rem;
       margin: 2rem auto; padding: 0 1rem; color: #1f2937; }}
table {{ width: 100%; border-collapse: collapse; margin: 1rem 0; }}
th, td {{ text-align: left; padding: .35rem 0; border-bottom: 1px solid #e5e7eb; }}
th {{ color: #6b7280; font-weight: 500; width: 40%; }}
button {{ width: 100%; padding: .8rem; margin: .4rem 0; font-size: 1rem;
          border-radius: .5rem; border: 0; cursor: pointer; }}
button:disabled {{ opacity: .45; cursor: not-allowed; }}
.ok-btn {{ background: #16a34a; color: white; }}
.fail-btn {{ background: #dc2626; color: white; }}
.refund-btn {{ background: #64748b; color: white; }}
.banner {{ padding: .75rem; border-radius: .5rem; background: #f1f5f9; }}
.banner.ok {{ background: #dcfce7; }}
.banner.bad {{ background: #fee2e2; }}
.small {{ color: #6b7280; font-size: .85rem; }}
</style>
</head>
<body>
<h1>Payment Simulator</h1>
{_sim_result_banner(result)}
<table>
<tr><th>Business</th><td>{html.escape(str(business_name))}</td></tr>
<tr><th>Shop</th><td>{html.escape(str(shop_name))}</td></tr>
<tr><th>Invoices</th><td>{html.escape(", ".join(invoice_rows) or "—")}</td></tr>
{discount_html}
<tr><th>Amount</th><td><strong>{_inr(link.amount_paise)}</strong></td></tr>
<tr><th>Expires</th><td>{html.escape(expires)}</td></tr>
<tr><th>Status</th><td>{html.escape(status + (" (expired)" if expired else ""))}</td></tr>
</table>
<form method="post" action="/dev/pay/{html.escape(link_id)}/simulate">
<input type="hidden" name="event_type" value="payment.captured">
<button class="ok-btn" type="submit"{success_disabled}>Simulate Payment Success (UPI)</button>
</form>
<form method="post" action="/dev/pay/{html.escape(link_id)}/simulate">
<input type="hidden" name="event_type" value="payment.failed">
<button class="fail-btn" type="submit"{fail_disabled}>Simulate Payment Failed</button>
</form>
<form method="post" action="/dev/pay/{html.escape(link_id)}/simulate">
<input type="hidden" name="event_type" value="refund.processed">
<button class="refund-btn" type="submit"{refund_attr}{refund_confirm}>Simulate Refund</button>
</form>
<p class="small">Each button signs a Razorpay-shaped webhook body and posts through the same
<code>/webhooks/razorpay</code> verification, idempotency, allocation, and audit pipeline.</p>
</body>
</html>"""
    return HTMLResponse(page)


@router.post("/dev/pay/{link_id}/simulate")
async def simulator_simulate(link_id: str, event_type: str = Form(...)) -> RedirectResponse:
    settings = get_settings()
    if settings.env != "dev":
        raise HTTPException(status_code=404)
    event_name = _SIM_EVENTS.get(event_type.strip().lower())
    if event_name is None:
        raise HTTPException(status_code=400, detail="unsupported event_type")
    result = {
        "payment.captured": "captured",
        "payment.failed": "failed",
        "refund.processed": "refunded",
    }[event_name]
    async with session_scope() as s:
        link = (
            await s.execute(
                select(PaymentLink).where(PaymentLink.razorpay_link_id == link_id)
            )
        ).scalar_one_or_none()
        if link is None:
            raise HTTPException(status_code=404)
        if link.expires_at is not None and utcnow() > link.expires_at:
            raise HTTPException(status_code=409, detail="payment link expired")
        status = link.status or "pending"
        if event_name == "payment.captured":
            if status == "paid":
                return RedirectResponse(f"/dev/pay/{link_id}?result={result}", status_code=303)
            if status not in ("pending", "failed"):
                raise HTTPException(status_code=409, detail=f"cannot capture from status {status}")
        elif event_name == "payment.failed":
            if status != "pending":
                raise HTTPException(status_code=409, detail=f"cannot fail from status {status}")
        else:
            if status == "refunded":
                return RedirectResponse(f"/dev/pay/{link_id}?result={result}", status_code=303)
            if status != "paid":
                raise HTTPException(status_code=409, detail=f"cannot refund from status {status}")
        # All event fields come from the stored link, never from the form body.
        event = _build_sim_event(link, link_id, event_name)
    raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
    signature = sign_webhook_body(raw, settings.razorpay_webhook_secret)
    res = await ingest_webhook(raw, signature, event["id"])
    if res.status_code != 200:
        raise HTTPException(status_code=400, detail="webhook rejected")
    async with session_scope() as s:
        link = (
            await s.execute(
                select(PaymentLink).where(PaymentLink.razorpay_link_id == link_id)
            )
        ).scalar_one_or_none()
        if link is not None:
            payment = (
                await s.execute(
                    select(Payment).where(
                        Payment.business_id == link.business_id,
                        Payment.reference_id == link_id,
                    )
                )
            ).scalar_one_or_none()
            if event_name == "payment.captured" and payment and payment.status == "captured":
                link.status = "paid"
            elif event_name == "payment.failed" and link.status == "pending":
                link.status = "failed"
            elif (
                event_name == "refund.processed" and payment and payment.status == "reversed"
            ):
                link.status = "refunded"
    return RedirectResponse(f"/dev/pay/{link_id}?result={result}", status_code=303)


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

"""Payments MCP server — links, claims, status, allocation, reversal."""

import json
from datetime import timedelta

from mcp.server.mcpserver import MCPServer
from sqlalchemy import select

from app.models import (
    Invoice,
    Payment,
    PaymentAllocation,
    PaymentClaim,
    PaymentLink,
    Shop,
)
from app.models.base import utcnow
from app.models.db import session_scope
from app.services.razorpay_client import RazorpayClient
from mcp_servers.common.db import audit
from mcp_servers.common.envelope import err, ok
from mcp_servers.common.ledger_calc import invoice_balances, paid_paise_by_invoice
from mcp_servers.common.money import to_paise, to_rupees
from mcp_servers.common.scope import business_id

mcp = MCPServer("wrang-payments")


@mcp.tool()
async def create_payment_link(
    invoice_ids: list[str],
    amount: float,
    expire_days: int = 7,
    campaign_id: str | None = None,
) -> dict:
    """Create a Razorpay payment link for one shop's invoices. Amount in rupees."""
    try:
        if not invoice_ids:
            return err("invoice_ids required")
        amount_paise = to_paise(amount)
        if amount_paise <= 0:
            return err("amount must be positive")
        async with session_scope() as s:
            bid = business_id()
            invs = list(
                (
                    await s.execute(
                        select(Invoice).where(
                            Invoice.business_id == bid, Invoice.id.in_(invoice_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            if len(invs) != len(set(invoice_ids)):
                return err("invoice not found")
            shop_ids = {i.shop_id for i in invs}
            if len(shop_ids) != 1:
                return err("all invoices must belong to one shop")
            shop_id = next(iter(shop_ids))
            balances = await invoice_balances(s, bid, shop_id=shop_id)
            outstanding = sum(
                r["outstanding_paise"] for r in balances if r["invoice"].id in set(invoice_ids)
            )
            if outstanding <= 0:
                return err("no outstanding on these invoices")
            if amount_paise > outstanding:
                return err("amount exceeds outstanding")
            notes = {
                "business_id": bid,
                "shop_id": shop_id,
                "invoice_ids": json.dumps(invoice_ids),
                "campaign_id": campaign_id or "",
            }
            res = await RazorpayClient().create_payment_link(
                amount_paise=amount_paise, notes=notes, expire_days=expire_days
            )
            link = PaymentLink(
                business_id=bid,
                shop_id=shop_id,
                invoice_ids_json=invoice_ids,
                amount_paise=amount_paise,
                razorpay_link_id=res["id"],
                url=res["short_url"],
                campaign_id=campaign_id,
                status="pending",
                expires_at=utcnow() + timedelta(days=expire_days),
                notes_json=notes,
                created_at=utcnow(),
            )
            s.add(link)
            await audit(
                s,
                "tool.create_payment_link",
                entity_type="payment_link",
                entity_id=res["id"],
                details={"amount": to_rupees(amount_paise), "invoices": len(invoice_ids)},
            )
            return ok(link_id=res["id"], url=res["short_url"])
    except Exception as exc:  # noqa: BLE001
        return err(f"create_payment_link failed: {exc}")


@mcp.tool()
async def record_payment_claim(
    shop_id: str,
    invoice_id: str,
    amount: float,
    claimed_reference: str | None = None,
    method: str | None = None,
) -> dict:
    """Record a shop's payment claim. Never marks an invoice paid."""
    try:
        amount_paise = to_paise(amount)
        if amount_paise <= 0:
            return err("amount must be positive")
        async with session_scope() as s:
            bid = business_id()
            shop = (
                await s.execute(select(Shop).where(Shop.id == shop_id, Shop.business_id == bid))
            ).scalar_one_or_none()
            inv = (
                await s.execute(
                    select(Invoice).where(Invoice.id == invoice_id, Invoice.business_id == bid)
                )
            ).scalar_one_or_none()
            if shop is None:
                return err("shop not found")
            if inv is None or inv.shop_id != shop_id:
                return err("invoice not found for shop")
            claim = PaymentClaim(
                business_id=bid,
                shop_id=shop_id,
                invoice_id=invoice_id,
                claimed_amount_paise=amount_paise,
                claimed_reference=claimed_reference,
                method=method,
                status="open",
            )
            s.add(claim)
            await s.flush()
            await audit(
                s,
                "tool.record_payment_claim",
                entity_type="payment_claim",
                entity_id=claim.id,
                details={
                    "shop_id": shop_id,
                    "invoice_id": invoice_id,
                    "amount": to_rupees(amount_paise),
                },
            )
            return ok(claim_id=claim.id)
    except Exception as exc:  # noqa: BLE001
        return err(f"record_payment_claim failed: {exc}")


@mcp.tool()
async def get_payment_status(invoice_id: str) -> dict:
    """State of one invoice from verified payments, claims, and links."""
    try:
        async with session_scope() as s:
            bid = business_id()
            inv = (
                await s.execute(
                    select(Invoice).where(Invoice.id == invoice_id, Invoice.business_id == bid)
                )
            ).scalar_one_or_none()
            if inv is None:
                return err("invoice not found")
            allocs = (
                await s.execute(
                    select(Payment.status, PaymentAllocation.amount_paise)
                    .join(PaymentAllocation, PaymentAllocation.payment_id == Payment.id)
                    .where(PaymentAllocation.invoice_id == inv.id)
                )
            ).all()
            captured = sum(int(a) for st, a in allocs if st == "captured")
            reversed_amt = sum(int(a) for st, a in allocs if st == "reversed")
            state = "open"
            if reversed_amt > 0 and captured == 0:
                state = "reversed"
            elif captured >= inv.amount_paise:
                state = "settled"
            elif captured > 0:
                state = "partially_settled"
            else:
                claim = (
                    await s.execute(
                        select(PaymentClaim.id).where(
                            PaymentClaim.invoice_id == inv.id, PaymentClaim.status == "open"
                        )
                    )
                ).first()
                if claim:
                    state = "claimed"
                else:
                    links = (await s.execute(select(PaymentLink.invoice_ids_json))).scalars().all()
                    if any(inv.id in (ids or []) for ids in links):
                        state = "link_sent"
            await audit(
                s, "tool.get_payment_status", entity_id=invoice_id, details={"state": state}
            )
            return ok(state=state)
    except Exception as exc:  # noqa: BLE001
        return err(f"get_payment_status failed: {exc}")


@mcp.tool()
async def get_unverified_claims() -> dict:
    """List open payment claims for owner follow-up."""
    try:
        async with session_scope() as s:
            bid = business_id()
            claims = list(
                (
                    await s.execute(
                        select(PaymentClaim)
                        .where(PaymentClaim.business_id == bid, PaymentClaim.status == "open")
                        .order_by(PaymentClaim.created_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            shop_names = dict(
                (await s.execute(select(Shop.id, Shop.name).where(Shop.business_id == bid))).all()
            )
            inv_nos = dict(
                (
                    await s.execute(
                        select(Invoice.id, Invoice.invoice_no).where(Invoice.business_id == bid)
                    )
                ).all()
            )
            result = [
                {
                    "claim_id": c.id,
                    "shop_id": c.shop_id,
                    "shop_name": shop_names.get(c.shop_id, ""),
                    "invoice_id": c.invoice_id,
                    "invoice_no": inv_nos.get(c.invoice_id or "", ""),
                    "amount": to_rupees(c.claimed_amount_paise),
                    "claimed_reference": c.claimed_reference,
                    "method": c.method,
                    "status": c.status,
                    "created_at": c.created_at.isoformat(),
                }
                for c in claims
            ]
            await audit(s, "tool.get_unverified_claims", details={"count": len(result)})
            return ok(claims=result)
    except Exception as exc:  # noqa: BLE001
        return err(f"get_unverified_claims failed: {exc}")


@mcp.tool()
async def allocate_payment(payment_id: str, invoice_ids: list[str]) -> dict:
    """Allocate an unmatched/overpaid payment across invoices. Never exceeds payment."""
    try:
        if not invoice_ids:
            return err("invoice_ids required")
        async with session_scope() as s:
            bid = business_id()
            payment = (
                await s.execute(
                    select(Payment).where(Payment.id == payment_id, Payment.business_id == bid)
                )
            ).scalar_one_or_none()
            if payment is None:
                return err("payment not found")
            if payment.status != "captured":
                return err("payment is not captured")
            allocated = sum(
                int(a)
                for a in (
                    await s.execute(
                        select(PaymentAllocation.amount_paise).where(
                            PaymentAllocation.payment_id == payment.id
                        )
                    )
                )
                .scalars()
                .all()
            )
            available = payment.amount_paise - allocated
            if available <= 0:
                return err("payment is already fully allocated")
            invs = list(
                (
                    await s.execute(
                        select(Invoice).where(
                            Invoice.business_id == bid, Invoice.id.in_(invoice_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            if len(invs) != len(set(invoice_ids)):
                return err("invoice not found")
            paid_map = await paid_paise_by_invoice(s, [i.id for i in invs])
            inv_map = {i.id: i for i in invs}
            remaining = available
            for iid in invoice_ids:
                if remaining <= 0:
                    break
                inv = inv_map[iid]
                outstanding = max(0, inv.amount_paise - paid_map.get(iid, 0))
                if outstanding <= 0:
                    continue
                take = min(remaining, outstanding)
                s.add(
                    PaymentAllocation(
                        payment_id=payment.id,
                        invoice_id=inv.id,
                        amount_paise=take,
                        created_at=utcnow(),
                    )
                )
                paid_map[iid] = paid_map.get(iid, 0) + take
                remaining -= take
                _refresh_invoice_status(inv, paid_map[iid])
            payment.unapplied = remaining > 0
            await s.flush()
            await audit(
                s,
                "tool.allocate_payment",
                entity_type="payment",
                entity_id=payment.id,
                details={"invoices": invoice_ids, "unapplied": payment.unapplied},
            )
            return ok(unapplied_amount=to_rupees(remaining))
    except Exception as exc:  # noqa: BLE001
        return err(f"allocate_payment failed: {exc}")


def _refresh_invoice_status(inv: Invoice, paid_paise: int) -> None:
    if inv.status == "disputed":
        return
    if paid_paise >= inv.amount_paise:
        inv.status = "paid"
    elif paid_paise > 0:
        inv.status = "partial"
    else:
        inv.status = "open"


@mcp.tool()
async def mark_payment_reversed(payment_id: str, reason: str) -> dict:
    """Reverse a payment after refund.processed webhook or owner-confirmed refund."""
    try:
        if not reason.strip():
            return err("reason required")
        async with session_scope() as s:
            bid = business_id()
            payment = (
                await s.execute(
                    select(Payment).where(Payment.id == payment_id, Payment.business_id == bid)
                )
            ).scalar_one_or_none()
            if payment is None:
                return err("payment not found")
            if payment.status == "reversed":
                return ok(reversed=True, idempotent=True)
            payment.status = "reversed"
            alloc_rows = (
                (
                    await s.execute(
                        select(PaymentAllocation).where(PaymentAllocation.payment_id == payment.id)
                    )
                )
                .scalars()
                .all()
            )
            for alloc in alloc_rows:
                inv = (
                    await s.execute(select(Invoice).where(Invoice.id == alloc.invoice_id))
                ).scalar_one_or_none()
                if inv is None:
                    continue
                paid_map = await paid_paise_by_invoice(s, [inv.id])
                _refresh_invoice_status(inv, paid_map.get(inv.id, 0))
            await audit(
                s,
                "tool.mark_payment_reversed",
                entity_type="payment",
                entity_id=payment.id,
                details={"reason": reason},
            )
            return ok(reversed=True)
    except Exception as exc:  # noqa: BLE001
        return err(f"mark_payment_reversed failed: {exc}")


if __name__ == "__main__":
    mcp.run(transport="stdio")

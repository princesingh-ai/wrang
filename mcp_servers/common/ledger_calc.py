"""Shared deterministic ledger computations used by multiple MCP servers."""

import difflib
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Invoice, Payment, PaymentAllocation, Shop
from mcp_servers.common.money import to_rupees


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


async def paid_paise_by_invoice(session: AsyncSession, invoice_ids: list[str]) -> dict[str, int]:
    if not invoice_ids:
        return {}
    rows = (
        await session.execute(
            select(PaymentAllocation.invoice_id, PaymentAllocation.amount_paise)
            .join(Payment, Payment.id == PaymentAllocation.payment_id)
            .where(PaymentAllocation.invoice_id.in_(invoice_ids), Payment.status == "captured")
        )
    ).all()
    out: dict[str, int] = {}
    for inv_id, amt in rows:
        out[inv_id] = out.get(inv_id, 0) + int(amt)
    return out


async def invoice_balances(
    session: AsyncSession, business_id: str, *, shop_id: str | None = None
) -> list[dict]:
    """Open/partial invoices with paid + outstanding paise computed from captured payments."""
    stmt = select(Invoice).where(
        Invoice.business_id == business_id, Invoice.status.in_(("open", "partial"))
    )
    if shop_id:
        stmt = stmt.where(Invoice.shop_id == shop_id)
    invoices = list((await session.execute(stmt)).scalars().all())
    paid_map = await paid_paise_by_invoice(session, [i.id for i in invoices])
    rows = []
    for inv in invoices:
        paid = paid_map.get(inv.id, 0)
        outstanding = max(0, inv.amount_paise - paid)
        rows.append({"invoice": inv, "paid_paise": paid, "outstanding_paise": outstanding})
    return rows


async def shop_outstanding_map(session: AsyncSession, business_id: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in await invoice_balances(session, business_id):
        sid = row["invoice"].shop_id
        out[sid] = out.get(sid, 0) + row["outstanding_paise"]
    return out


def _label(score: float, total_invoices: int, paid_invoices: int) -> str:
    # Seed constraint: 50 invoices across 15 shops cannot give every active shop 5 invoices,
    # so a shop with no settled history and <5 invoices is "new"; otherwise use score bands.
    if total_invoices < 5 and paid_invoices == 0:
        return "new shop"
    if score >= 80:
        return "Reliable"
    if score >= 50:
        return "Okay"
    return "Risky"


async def compute_shop_score(session: AsyncSession, shop: Shop, today: date | None = None) -> dict:
    today = today or date.today()
    invoices = list(
        (await session.execute(select(Invoice).where(Invoice.shop_id == shop.id))).scalars().all()
    )
    total = len(invoices)
    paid_invs = [i for i in invoices if i.status == "paid"]
    disputed = [i for i in invoices if i.status == "disputed"]

    # First captured payment date per paid invoice.
    paid_dates: dict[str, datetime] = {}
    if paid_invs:
        rows = (
            await session.execute(
                select(PaymentAllocation.invoice_id, Payment.created_at)
                .join(Payment, Payment.id == PaymentAllocation.payment_id)
                .where(
                    PaymentAllocation.invoice_id.in_([i.id for i in paid_invs]),
                    Payment.status == "captured",
                )
            )
        ).all()
        for inv_id, created_at in rows:
            if inv_id not in paid_dates or created_at < paid_dates[inv_id]:
                paid_dates[inv_id] = created_at

    if paid_invs:
        lates = []
        on_time = 0
        for inv in paid_invs:
            paid_at = paid_dates.get(inv.id)
            if paid_at is None:
                continue
            days_late = max(0, (paid_at.date() - inv.due_date).days)
            lates.append(days_late)
            if days_late == 0:
                on_time += 1
        on_time_pct = on_time / len(paid_invs)
        avg_days_late = sum(lates) / len(lates) if lates else 0.0
    else:
        on_time_pct = 0.0
        avg_days_late = 0.0

    dispute_rate = len(disputed) / total if total else 0.0
    responsiveness = _clamp(shop.responsiveness, 0.0, 1.0)

    last_payment_at = max(paid_dates.values()) if paid_dates else None
    if last_payment_at is None:
        recency = 0.0
    else:
        age_days = (datetime.combine(today, datetime.min.time()) - last_payment_at).days
        recency = 1.0 if age_days <= 60 else 0.6 if age_days <= 180 else 0.3
    volume_base = min(1.0, len(paid_dates) / 3)

    components = {
        "on_time": round(35 * on_time_pct, 2),
        "avg_days_late": round(20 * max(0.0, 1 - avg_days_late / 30), 2),
        "dispute": round(20 * (1 - dispute_rate), 2),
        "responsiveness": round(15 * responsiveness, 2),
        "volume_recency": round(10 * volume_base * recency, 2),
    }
    score = round(sum(components.values()), 1)

    recent_rows = (
        await session.execute(
            select(Payment.amount_paise, Payment.created_at, Payment.razorpay_payment_id)
            .where(Payment.shop_id == shop.id, Payment.status == "captured")
            .order_by(Payment.created_at.desc())
            .limit(5)
        )
    ).all()
    last_payments = [
        {"amount": to_rupees(int(a)), "paid_at": c.date().isoformat(), "reference": r}
        for a, c, r in recent_rows
    ]

    return {
        "score": score,
        "label": _label(score, total, len(paid_invs)),
        "on_time_pct": round(on_time_pct, 3),
        "avg_days_late": round(avg_days_late, 1),
        "dispute_rate": round(dispute_rate, 3),
        "responsiveness": round(responsiveness, 3),
        "last_payments": last_payments,
        "components": components,
    }


async def fuzzy_shops(session: AsyncSession, business_id: str, query: str) -> list[Shop]:
    shops = list(
        (await session.execute(select(Shop).where(Shop.business_id == business_id))).scalars().all()
    )
    q = query.strip().lower()
    scored = []
    for shop in shops:
        name = shop.name.lower()
        ratio = difflib.SequenceMatcher(None, q, name).ratio()
        if q and q in name:
            ratio = max(ratio, 0.95)
        if ratio >= 0.45:
            scored.append((ratio, shop))
    scored.sort(key=lambda x: (-x[0], x[1].name))
    return [s for _, s in scored]

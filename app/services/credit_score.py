"""Deterministic credit score from imported payment transactions (never LLM)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from statistics import pstdev
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Invoice, Shop, Transaction
from app.models.base import utcnow

NEW_THRESHOLD = 5
SCORE_WINDOW = 12
VOLUME_CAP_RUPEES = 100_000.0
OVERRIDE_LABELS = {"reliable": "Reliable", "okay": "Okay", "risky": "Risky"}


class ShopScore(dict):
    """Dict result with attribute access for convenience."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def label_for_score(score: int | float | None) -> str:
    if score is None:
        return "New"
    value = float(score)
    if value >= 80:
        return "Reliable"
    if value >= 50:
        return "Okay"
    return "Risky"


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


async def refresh_shop_transaction_stats(
    session: AsyncSession, shop: Shop
) -> list[Transaction]:
    tx_rows = list(
        (
            await session.execute(
                select(Transaction)
                .where(Transaction.shop_id == shop.id, Transaction.direction == "credit")
                .order_by(Transaction.transaction_date.desc(), Transaction.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    shop.total_transactions = len(tx_rows)
    shop.total_paid_amount = sum(
        (Decimal(str(tx.amount or 0)) for tx in tx_rows), Decimal("0")
    )
    latest = next((tx for tx in tx_rows if tx.transaction_date is not None), None)
    if latest is not None:
        shop.last_transaction_date = latest.transaction_date
        shop.last_transaction_mode = latest.method or latest.mode
    else:
        shop.last_transaction_date = None
        shop.last_transaction_mode = None
    await session.flush()
    return tx_rows


def compute_on_time_stats(
    invoices: list[Any], earliest_by_invoice: dict[str, date], today: date | None = None
) -> dict[str, Any]:
    """On-time share, average lateness and consistency for paid invoices."""
    today = today or date.today()
    lates: list[int] = []
    on_time_count = 0
    for inv in invoices:
        due = inv.due_date
        if due is None:
            created = inv.created_at.date() if inv.created_at else today
            due = created + timedelta(days=7)
        paid_date = earliest_by_invoice.get(str(inv.invoice_no).strip().lower())
        if paid_date is None:
            continue
        days_late = max(0, (paid_date - due).days)
        lates.append(days_late)
        if paid_date <= due:
            on_time_count += 1
    if not lates:
        return {
            "on_time_pct": 0.0,
            "avg_days_late": 0.0,
            "payment_consistency": 0.0,
        }
    on_time_pct = on_time_count / len(lates)
    avg_days_late = sum(lates) / len(lates)
    consistency = 1.0 - (pstdev(lates) / 14.0)
    return {
        "on_time_pct": on_time_pct,
        "avg_days_late": avg_days_late,
        "payment_consistency": _clamp(consistency, 0.0, 1.0),
    }


async def recompute_shop_score(
    db: AsyncSession, shop_id: str, *, today: date | None = None
) -> ShopScore:
    shop = await db.get(Shop, shop_id)
    if shop is None:
        raise ValueError("shop not found")
    today = today or date.today()
    tx_all = await refresh_shop_transaction_stats(db, shop)
    override_label = shop.score_override_label
    count = shop.total_transactions

    if count < NEW_THRESHOLD:
        components = {
            "transaction_count": count,
            "reason": "fewer_than_5_transactions",
            "computed_label": "New",
        }
        label = override_label or "New"
        shop.credit_score = None
        shop.avg_days_late = None
        shop.on_time_pct = None
        shop.credibility_label = label
        shop.shop_score_components_json = components
        shop.score_computed_at = utcnow()
        await db.flush()
        return ShopScore(
            shop_id=shop.id,
            score=None,
            label=label,
            computed_label="New",
            overridden=bool(override_label),
            transaction_count=count,
            on_time_pct=None,
            avg_days_late=None,
            dispute_rate=None,
            payment_consistency=None,
            recency=None,
            volume=None,
            components=components,
        )

    last12 = tx_all[:SCORE_WINDOW]
    total_paid = float(shop.total_paid_amount or 0)
    volume = min(total_paid / VOLUME_CAP_RUPEES, 1.0)

    last_dates = [
        tx.transaction_date or tx.created_at.date()
        for tx in last12
        if tx.transaction_date is not None or tx.created_at is not None
    ]
    last_tx_date = max(last_dates) if last_dates else None
    if last_tx_date is None:
        recency = 0.0
    else:
        age_days = max(0, (today - last_tx_date).days)
        if age_days <= 30:
            recency = 1.0
        elif age_days < 90:
            recency = 0.5
        elif age_days < 180:
            recency = 0.25
        else:
            recency = 0.0

    invoices = list(
        (
            await db.execute(
                select(Invoice).where(Invoice.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    recent_invoices = sorted(
        invoices,
        key=lambda inv: (
            inv.created_at or datetime.min,
            inv.due_date or date.min,
        ),
        reverse=True,
    )[:SCORE_WINDOW]
    total_invoices = len(recent_invoices)
    disputed_count = sum(1 for inv in recent_invoices if inv.status == "disputed")
    dispute_rate = min(1.0, disputed_count / max(total_invoices, 1))

    earliest_by_invoice: dict[str, date] = {}
    for tx in tx_all:
        if not tx.invoice_no or tx.transaction_date is None:
            continue
        key = str(tx.invoice_no).strip().lower()
        current = earliest_by_invoice.get(key)
        if current is None or tx.transaction_date < current:
            earliest_by_invoice[key] = tx.transaction_date

    paid_invoices = sorted(
        (
            inv
            for inv in invoices
            if inv.status == "paid"
            and str(inv.invoice_no).strip().lower() in earliest_by_invoice
        ),
        key=lambda inv: (inv.due_date or date.min, inv.created_at or date.min),
        reverse=True,
    )[:SCORE_WINDOW]

    on_time_stats = compute_on_time_stats(paid_invoices, earliest_by_invoice, today)
    on_time_pct = on_time_stats["on_time_pct"]
    avg_days_late = on_time_stats["avg_days_late"]
    consistency = on_time_stats["payment_consistency"]

    weighted = {
        "on_time": round(35 * on_time_pct, 2),
        "avg_days_late": round(20 * (1 - min(avg_days_late / 30, 1)), 2),
        "dispute": round(20 * (1 - dispute_rate), 2),
        "payment_consistency": round(15 * consistency, 2),
        "recency_volume": round(10 * (recency * 0.5 + volume * 0.5), 2),
    }
    raw_score = sum(weighted.values())
    score = int(round(_clamp(raw_score, 0, 100)))
    computed_label = label_for_score(score)
    label = override_label or computed_label

    components = {
        "transaction_count": count,
        "on_time_pct": round(on_time_pct, 4),
        "avg_days_late": round(avg_days_late, 2),
        "dispute_rate": round(dispute_rate, 4),
        "payment_consistency": round(consistency, 4),
        "recency": round(recency, 4),
        "volume": round(volume, 4),
        "weighted": weighted,
        "computed_label": computed_label,
    }
    shop.avg_days_late = round(avg_days_late, 2)
    shop.on_time_pct = round(on_time_pct, 4)
    shop.credit_score = score
    shop.credibility_label = label
    shop.shop_score_components_json = components
    shop.score_computed_at = utcnow()
    await db.flush()
    return ShopScore(
        shop_id=shop.id,
        score=score,
        label=label,
        computed_label=computed_label,
        overridden=bool(override_label),
        transaction_count=count,
        on_time_pct=round(on_time_pct, 4),
        avg_days_late=round(avg_days_late, 2),
        dispute_rate=round(dispute_rate, 4),
        payment_consistency=round(consistency, 4),
        recency=round(recency, 4),
        volume=round(volume, 4),
        components=components,
    )


async def override_shop_score(
    session: AsyncSession,
    shop_id: str,
    label: str,
    reason: str,
    *,
    overridden_by: str | None = None,
) -> Shop:
    normalized = str(label or "").strip().lower()
    if normalized not in OVERRIDE_LABELS:
        raise ValueError("label must be reliable|okay|risky")
    shop = await session.get(Shop, shop_id)
    if shop is None:
        raise ValueError("shop not found")
    title = OVERRIDE_LABELS[normalized]
    shop.score_override_label = title
    shop.score_override_reason = (reason or "").strip() or None
    shop.overridden_at = utcnow()
    shop.overridden_by = (str(overridden_by).strip() or None) if overridden_by else None
    shop.credibility_label = title
    await session.flush()
    return shop


async def reset_shop_score(session: AsyncSession, shop_id: str) -> Shop:
    shop = await session.get(Shop, shop_id)
    if shop is None:
        raise ValueError("shop not found")
    components = shop.shop_score_components_json if isinstance(
        shop.shop_score_components_json, dict
    ) else {}
    computed = components.get("computed_label")
    if not computed:
        computed = label_for_score(shop.credit_score)
    shop.score_override_label = None
    shop.score_override_reason = None
    shop.overridden_at = None
    shop.overridden_by = None
    shop.credibility_label = computed
    await session.flush()
    return shop

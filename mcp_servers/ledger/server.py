"""Ledger MCP server — deterministic read tools over shops and invoices."""

from datetime import date, timedelta

from mcp.server.mcpserver import MCPServer
from sqlalchemy import func, select

from app.models import Payment, Shop, Transaction
from app.models.base import utcnow
from app.models.db import session_scope
from app.services.credit_score import (
    label_for_score,
    override_shop_score,
    recompute_shop_score,
    reset_shop_score,
)
from app.services.shop_links import build_link_url, create_link_token
from mcp_servers.common.db import audit
from mcp_servers.common.envelope import err, ok
from mcp_servers.common.ledger_calc import (
    compute_shop_score,
    fuzzy_shops,
    invoice_balances,
    shop_outstanding_map,
)
from mcp_servers.common.money import to_rupees
from mcp_servers.common.ordering import (
    invoice_key,
    normalize_sort_mode,
    overdueness_key,
)
from mcp_servers.common.scope import business_id

mcp = MCPServer("wrang-ledger")


@mcp.tool()
async def find_shop(query: str) -> dict:
    """Find shops by fuzzy name match."""
    try:
        async with session_scope() as s:
            shops = await fuzzy_shops(s, business_id(), query)
            outs = await shop_outstanding_map(s, business_id())
            matches = []
            for shop in shops[:10]:
                label = None
                if shop.score_computed_at is not None or (shop.total_transactions or 0) > 0:
                    if shop.score_computed_at is None:
                        await recompute_shop_score(s, shop.id)
                        await s.refresh(shop)
                    label = shop.credibility_label
                if not label:
                    score = await compute_shop_score(s, shop)
                    label = score["label"]
                matches.append(
                    {
                        "shop_id": shop.id,
                        "name": shop.name,
                        "score_label": label,
                        "outstanding": to_rupees(outs.get(shop.id, 0)),
                    }
                )
            await audit(s, "tool.find_shop", details={"query": query, "matches": len(matches)})
            return ok(matches=matches)
    except Exception as exc:  # noqa: BLE001
        return err(f"find_shop failed: {exc}")


@mcp.tool()
async def get_outstanding(
    shop_id: str | None = None,
    min_days_overdue: int = 0,
    limit: int = 50,
    sort: str = "overdue",
    order_by: str | None = None,
) -> dict:
    """Outstanding invoices with aging buckets, all computed from verified payments."""
    try:
        async with session_scope() as s:
            bid = business_id()
            rows = await invoice_balances(s, bid, shop_id=shop_id)
            shop_names = dict(
                (await s.execute(select(Shop.id, Shop.name).where(Shop.business_id == bid))).all()
            )
            today = date.today()
            items = []
            total_paise = 0
            buckets = {"0-15": 0, "16-30": 0, "31-60": 0, "60+": 0}
            for row in rows:
                inv = row["invoice"]
                outstanding = row["outstanding_paise"]
                if outstanding <= 0:
                    continue
                days_overdue = max(0, (today - inv.due_date).days)
                if days_overdue < min_days_overdue:
                    continue
                total_paise += outstanding
                key = (
                    "0-15"
                    if days_overdue <= 15
                    else "16-30"
                    if days_overdue <= 30
                    else "31-60"
                    if days_overdue <= 60
                    else "60+"
                )
                buckets[key] += outstanding
                items.append(
                    {
                        "shop_id": inv.shop_id,
                        "shop_name": shop_names.get(inv.shop_id, ""),
                        "invoice_no": inv.invoice_no,
                        "amount": to_rupees(outstanding),
                        "due_date": inv.due_date.isoformat(),
                        "days_overdue": days_overdue,
                    }
                )
            mode = normalize_sort_mode(order_by or sort)
            items.sort(key=lambda x: invoice_key(x, mode))
            count = len(items)
            items = items[: max(0, int(limit))]
            await audit(s, "tool.get_outstanding", details={"shop_id": shop_id, "count": count})
            return ok(
                total=to_rupees(total_paise),
                count=count,
                buckets={k: to_rupees(v) for k, v in buckets.items()},
                items=items,
                sort=mode,
            )
    except Exception as exc:  # noqa: BLE001
        return err(f"get_outstanding failed: {exc}")


async def _shop_score_payload(s, shop: Shop) -> dict | None:
    tx_count = (
        await s.execute(
            select(func.count())
            .select_from(Transaction)
            .where(Transaction.shop_id == shop.id, Transaction.direction == "credit")
        )
    ).scalar_one()
    has_legacy_override = bool(shop.score_override_label)
    if tx_count == 0 and shop.score_computed_at is None and not has_legacy_override:
        return None
    if shop.score_computed_at is None and not has_legacy_override:
        await recompute_shop_score(s, shop.id)
        await s.refresh(shop)
    if tx_count == 0 and shop.score_computed_at is None:
        return None
    recent = list(
        (
            await s.execute(
                select(Transaction)
                .where(Transaction.shop_id == shop.id, Transaction.direction == "credit")
                .order_by(Transaction.transaction_date.desc(), Transaction.created_at.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    components = dict(shop.shop_score_components_json or {})
    label = shop.credibility_label or label_for_score(shop.credit_score)
    last_transactions = [
        {
            "date": tx.transaction_date.isoformat() if tx.transaction_date else None,
            "amount": float(tx.amount or 0),
            "method": tx.method or tx.mode,
            "invoice_no": tx.invoice_no,
            "reference": tx.reference or tx.external_id,
            "source": tx.source,
        }
        for tx in recent
    ]
    return {
        "score": shop.credit_score,
        "label": label,
        "computed_label": components.get("computed_label"),
        "overridden": bool(shop.score_override_label),
        "override_reason": shop.score_override_reason,
        "transaction_count": tx_count,
        "on_time_pct": shop.on_time_pct,
        "avg_days_late": shop.avg_days_late,
        "dispute_rate": components.get("dispute_rate"),
        "payment_consistency": components.get("payment_consistency"),
        "recency": components.get("recency"),
        "volume": components.get("volume"),
        "components": components,
        "last_transactions": last_transactions,
        "score_computed_at": shop.score_computed_at.isoformat()
        if shop.score_computed_at
        else None,
    }


@mcp.tool()
async def get_shop_score(shop_id: str) -> dict:
    """Deterministic trust score and components for one shop."""
    try:
        async with session_scope() as s:
            shop = (
                await s.execute(
                    select(Shop).where(Shop.id == shop_id, Shop.business_id == business_id())
                )
            ).scalar_one_or_none()
            if shop is None:
                return err("shop not found")
            stored = await _shop_score_payload(s, shop)
            if stored is not None:
                score_payload = stored
            else:
                score_payload = await compute_shop_score(s, shop)
                score_payload["overridden"] = bool(shop.score_override_label)
                score_payload["override_reason"] = shop.score_override_reason
                if shop.score_override_label:
                    score_payload["label"] = shop.score_override_label
                score_payload["last_transactions"] = []
                score_payload["transaction_count"] = 0
            await audit(
                s,
                "tool.get_shop_score",
                entity_id=shop_id,
                details={"score": score_payload["score"]},
            )
            return ok(**score_payload)
    except Exception as exc:  # noqa: BLE001
        return err(f"get_shop_score failed: {exc}")


@mcp.tool()
async def score_override(
    shop_id: str, label: str, reason: str, overridden_by: str | None = None
) -> dict:
    """Owner override: set label + reason without changing score_computed_at."""
    try:
        async with session_scope() as s:
            shop = (
                await s.execute(
                    select(Shop).where(Shop.id == shop_id, Shop.business_id == business_id())
                )
            ).scalar_one_or_none()
            if shop is None:
                return err("shop not found")
            try:
                await override_shop_score(
                    s, shop_id, label, reason, overridden_by=overridden_by
                )
            except ValueError as exc:
                return err(str(exc))
            await s.refresh(shop)
            await audit(
                s,
                "tool.score_override",
                entity_type="shop",
                entity_id=shop_id,
                details={"label": shop.score_override_label, "reason": reason},
            )
            return ok(
                shop_id=shop_id,
                label=shop.score_override_label,
                reason=shop.score_override_reason,
                score=shop.credit_score,
                overridden=True,
            )
    except Exception as exc:  # noqa: BLE001
        return err(f"score_override failed: {exc}")


@mcp.tool()
async def score_reset(shop_id: str) -> dict:
    """Clear owner score override and restore computed label."""
    try:
        async with session_scope() as s:
            shop = (
                await s.execute(
                    select(Shop).where(Shop.id == shop_id, Shop.business_id == business_id())
                )
            ).scalar_one_or_none()
            if shop is None:
                return err("shop not found")
            await reset_shop_score(s, shop_id)
            await s.refresh(shop)
            await audit(
                s, "tool.score_reset", entity_type="shop", entity_id=shop_id, details={}
            )
            return ok(
                shop_id=shop_id,
                label=shop.credibility_label,
                score=shop.credit_score,
                overridden=False,
            )
    except Exception as exc:  # noqa: BLE001
        return err(f"score_reset failed: {exc}")


@mcp.tool()
async def get_shop_link(shop_id: str) -> dict:
    """Create a 16-char single-use deep-link token for a shop; returns url + expires_at."""
    try:
        async with session_scope() as s:
            shop = (
                await s.execute(
                    select(Shop).where(Shop.id == shop_id, Shop.business_id == business_id())
                )
            ).scalar_one_or_none()
            if shop is None:
                return err("shop not found")
            try:
                row = await create_link_token(s, shop)
                url = build_link_url(row.token)
            except ValueError as exc:
                return err(str(exc))
            await audit(
                s,
                "tool.get_shop_link",
                entity_type="shop",
                entity_id=shop_id,
                details={"expires_at": row.expires_at.isoformat()},
            )
            return ok(url=url, expires_at=row.expires_at.isoformat())
    except Exception as exc:  # noqa: BLE001
        return err(f"get_shop_link failed: {exc}")


@mcp.tool()
async def get_business_summary() -> dict:
    """Business-wide outstanding, top overdue shops, and recovered this month."""
    try:
        async with session_scope() as s:
            bid = business_id()
            rows = await invoice_balances(s, bid)
            today = date.today()
            shops = list(
                (await s.execute(select(Shop).where(Shop.business_id == bid))).scalars().all()
            )
            shop_map = {sh.id: sh for sh in shops}
            per_shop: dict[str, dict] = {}
            total_paise = 0
            count = 0
            buckets = {"0-15": 0, "16-30": 0, "31-60": 0, "60+": 0}
            for row in rows:
                inv = row["invoice"]
                out = row["outstanding_paise"]
                if out <= 0:
                    continue
                days_overdue = max(0, (today - inv.due_date).days)
                bucket = (
                    "0-15"
                    if days_overdue <= 15
                    else "16-30"
                    if days_overdue <= 30
                    else "31-60"
                    if days_overdue <= 60
                    else "60+"
                )
                buckets[bucket] += out
                total_paise += out
                count += 1
                entry = per_shop.setdefault(
                    inv.shop_id, {"outstanding_paise": 0, "days_overdue": 0, "invoices": 0}
                )
                entry["outstanding_paise"] += out
                entry["days_overdue"] = max(entry["days_overdue"], days_overdue)
                entry["invoices"] += 1
            overdue_shops = [
                {
                    "shop_id": sid,
                    "name": shop_map[sid].name,
                    "outstanding": to_rupees(amounts["outstanding_paise"]),
                    "days_overdue": amounts["days_overdue"],
                    "invoice_count": amounts["invoices"],
                }
                for sid, amounts in per_shop.items()
                if sid in shop_map
            ]
            overdue_shops.sort(key=overdueness_key)
            top = [s for s in overdue_shops if s["days_overdue"] > 0][:5]
            month_start = date(today.year, today.month, 1)
            recovered = (
                await s.execute(
                    select(func.coalesce(func.sum(Payment.amount_paise), 0)).where(
                        Payment.business_id == bid,
                        Payment.status == "captured",
                        Payment.created_at >= month_start,
                    )
                )
            ).scalar_one()
            week_start = utcnow() - timedelta(days=7)
            recovered_week = (
                await s.execute(
                    select(func.coalesce(func.sum(Payment.amount_paise), 0)).where(
                        Payment.business_id == bid,
                        Payment.status == "captured",
                        Payment.created_at >= week_start,
                    )
                )
            ).scalar_one()
            await audit(s, "tool.get_business_summary", details={"count": count})
            return ok(
                total_outstanding=to_rupees(int(total_paise)),
                count=count,
                shop_count=len(per_shop),
                buckets={k: to_rupees(v) for k, v in buckets.items()},
                top_overdue_shops=top,
                overdue_shops=overdue_shops,
                recovered_this_month=to_rupees(int(recovered)),
                recovered_this_week=to_rupees(int(recovered_week)),
            )
    except Exception as exc:  # noqa: BLE001
        return err(f"get_business_summary failed: {exc}")


if __name__ == "__main__":
    mcp.run(transport="stdio")

"""Campaigns MCP server — plan, draft, send (approval-gated), status."""

import json
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from mcp.server.mcpserver import MCPServer
from sqlalchemy import select

from app.core.approval_gate import check_sendable, expires_at_for, pending_campaigns
from app.llm.campaign_drafter import draft_with_p4
from app.llm.sarvam import SarvamClient
from app.models import (
    Campaign,
    CampaignTarget,
    Interaction,
    Payment,
    PaymentLink,
    Shop,
    Transaction,
)
from app.models.base import utcnow
from app.models.db import session_scope
from app.obs.logging import log_event
from app.services.credit_score import label_for_score, recompute_shop_score
from app.services.razorpay_client import RazorpayClient
from app.services.shop_links import is_linked_telegram_chat_id
from mcp_servers.common.db import audit
from mcp_servers.common.dispatch import deliver
from mcp_servers.common.envelope import err, ok
from mcp_servers.common.ledger_calc import (
    compute_shop_score,
    invoice_balances,
    shop_outstanding_map,
)
from mcp_servers.common.money import format_inr, to_paise, to_rupees
from mcp_servers.common.scope import business_id

mcp = MCPServer("wrang-campaigns")

LABEL_RANK = {"Reliable": 0, "Okay": 1, "Risky": 2, "new": 3, "New": 3}


def _format_inr(value: object) -> str:
    return format_inr(value)


async def _shop_score_for_campaign(s, shop: Shop) -> dict:
    has_tx = (
        await s.execute(
            select(Transaction.id)
            .where(Transaction.shop_id == shop.id, Transaction.direction == "credit")
            .limit(1)
        )
    ).first() is not None
    if not has_tx and shop.score_computed_at is None:
        return await compute_shop_score(s, shop)
    if shop.score_computed_at is None:
        await recompute_shop_score(s, shop.id)
        await s.refresh(shop)
    components = dict(shop.shop_score_components_json or {})
    label = shop.credibility_label or label_for_score(shop.credit_score)
    return {
        "score": shop.credit_score,
        "label": label,
        "components": components,
        "transaction_count": shop.total_transactions or 0,
    }


def _discount_paise(amount_paise: int, pct: float) -> int:
    raw = Decimal(amount_paise) * Decimal(str(pct)) / Decimal(100)
    return int(raw.quantize(Decimal(1), rounding=ROUND_HALF_UP))


@mcp.tool()
async def plan_collection_campaign(target_amount: float, segment: str | None = None) -> dict:
    """Rank candidate shops by label then score x outstanding and suggest asks."""
    try:
        target_paise = to_paise(target_amount)
        if target_paise <= 0:
            return err("target_amount must be positive")
        async with session_scope() as s:
            bid = business_id()
            outs = await shop_outstanding_map(s, bid)
            shops = list(
                (await s.execute(select(Shop).where(Shop.business_id == bid))).scalars().all()
            )
            seg = (segment or "").strip().lower()
            candidates = []
            for shop in shops:
                out = outs.get(shop.id, 0)
                if out <= 0 or shop.collection_paused:
                    continue
                score = await _shop_score_for_campaign(s, shop)
                label = score["label"]
                if seg and seg != "all":
                    normalized = label.lower().replace(" ", "_")
                    if seg not in (label.lower(), normalized):
                        continue
                candidates.append((shop, out, score))
            def sort_key(row):
                rank = LABEL_RANK.get(row[2]["label"], 9)
                weighted = 0 if rank == 3 else (row[2]["score"] or 0) * row[1]
                return (rank, -weighted, -row[1])

            candidates.sort(key=sort_key)
            remaining = target_paise
            total_eligible = sum(out for _, out, _ in candidates)
            result = []
            warnings: list[str] = []
            new_count = 0
            for shop, out, score in candidates:
                ask = min(out, remaining) if remaining > 0 else 0
                remaining -= ask
                over_limit = bool(
                    shop.credit_limit and out > to_paise(shop.credit_limit)
                )
                if over_limit:
                    warnings.append(
                        f"⚠️ {shop.name}: outstanding {_format_inr(to_rupees(out))} "
                        f"over credit limit {_format_inr(shop.credit_limit)}"
                    )
                if str(score["label"] or "").strip().lower() == "new":
                    new_count += 1
                result.append(
                    {
                        "shop_id": shop.id,
                        "name": shop.name,
                        "outstanding": to_rupees(out),
                        "score": score["score"],
                        "label": score["label"],
                        "credit_limit": shop.credit_limit,
                        "risk_flag": "over_limit" if over_limit else None,
                        "suggested_ask": to_rupees(ask),
                    }
                )
            if new_count:
                warnings.append(
                    f"⚠️ {new_count} shops ka track record nahi hai (New) — "
                    "ranking sirf outstanding ke hisaab se"
                )
            shortfall = max(0, target_paise - total_eligible)
            await audit(
                s,
                "tool.plan_collection_campaign",
                details={"target": to_rupees(target_paise), "candidates": len(result)},
            )
            return ok(
                target=to_rupees(target_paise),
                candidates=result,
                shortfall=to_rupees(shortfall),
                warnings=warnings,
            )
    except Exception as exc:  # noqa: BLE001
        return err(f"plan_collection_campaign failed: {exc}")


@mcp.tool()
async def draft_campaign(shop_ids: list[str], terms: dict) -> dict:
    """Create a pending_approval campaign with deterministic discount math and drafts."""
    try:
        terms = terms or {}
        ttype = terms.get("type", "plain")
        if ttype not in ("plain", "discount"):
            return err("terms.type must be 'plain' or 'discount'")
        if not shop_ids:
            return err("shop_ids required")
        pct = float(terms.get("discount_pct") or 0)
        if ttype == "discount" and not (0 < pct <= 100):
            return err("discount_pct must be between 0 and 100")
        if ttype == "plain":
            pct = 0.0
        deadline_days = int(terms.get("deadline_days") or 7)
        if deadline_days <= 0:
            return err("deadline_days must be positive")

        async with session_scope() as s:
            bid = business_id()
            shops = {
                sh.id: sh
                for sh in (
                    await s.execute(
                        select(Shop).where(Shop.business_id == bid, Shop.id.in_(shop_ids))
                    )
                )
                .scalars()
                .all()
            }
            missing = [sid for sid in shop_ids if sid not in shops]
            if missing:
                return err(f"shop not found: {missing[0]}")
            balances = await invoice_balances(s, bid)
            today = date.today()
            shop_data = []
            for sid in shop_ids:
                shop = shops[sid]
                inv_rows = [r for r in balances if r["invoice"].shop_id == sid]
                if shop.collection_paused:
                    return err(f"shop {shop.name} is paused for collections")
                original = sum(r["outstanding_paise"] for r in inv_rows)
                if original <= 0:
                    return err(f"shop {shop.name} has no outstanding")
                days_overdue = max(
                    (
                        max(0, (today - r["invoice"].due_date).days)
                        for r in inv_rows
                        if r["outstanding_paise"] > 0
                    ),
                    default=0,
                )
                shop_data.append((shop, inv_rows, original, days_overdue))
            shop_data.sort(
                key=lambda row: (-row[3], -row[2], row[0].name.lower())
            )
            score_by_shop = {
                shop.id: await _shop_score_for_campaign(s, shop)
                for shop, _, _, _ in shop_data
            }
            biz_name = await _business_name(s, bid)
            now = utcnow()
            campaign = Campaign(
                business_id=bid,
                agent="collections",
                status="pending_approval",
                target_amount_paise=0,
                terms_json={
                    "type": ttype,
                    "discount_pct": pct,
                    "deadline_days": deadline_days,
                },
                created_at=now,
                expires_at=expires_at_for(now),
            )
            s.add(campaign)
            await s.flush()

            drafts = []
            target_total = 0
            llm = SarvamClient()
            for shop, inv_rows, original, days_overdue in shop_data:
                sid = shop.id
                discount = _discount_paise(original, pct) if ttype == "discount" else 0
                payable = original - discount
                linked = is_linked_telegram_chat_id(shop.telegram_chat_id)
                invoice_ids = [r["invoice"].id for r in inv_rows if r["outstanding_paise"] > 0]
                invoice_nos = [
                    r["invoice"].invoice_no for r in inv_rows if r["outstanding_paise"] > 0
                ]
                link_notes = {
                    "business_id": bid,
                    "shop_id": sid,
                    "invoice_ids": json.dumps(invoice_ids),
                    "campaign_id": campaign.id,
                    "original_paise": original,
                    "discount_paise": discount,
                    "payable_paise": payable,
                }
                link = await RazorpayClient().create_payment_link(
                    amount_paise=payable,
                    notes=link_notes,
                    expire_days=deadline_days,
                    description=f"{biz_name} payment for {shop.name}",
                )
                s.add(
                    PaymentLink(
                        business_id=bid,
                        shop_id=sid,
                        invoice_ids_json=invoice_ids,
                        amount_paise=payable,
                        razorpay_link_id=link["id"],
                        url=link["short_url"],
                        campaign_id=campaign.id,
                        status="pending",
                        expires_at=utcnow() + timedelta(days=deadline_days),
                        notes_json=link_notes,
                    )
                )
                message, p4_meta = await draft_with_p4(
                    llm,
                    business_name=biz_name,
                    shop_name=shop.name,
                    language_pref=shop.language_pref,
                    invoice_nos=invoice_nos,
                    original_paise=original,
                    discount_paise=discount,
                    payable_paise=payable,
                    deadline_days=deadline_days,
                    link=link["short_url"],
                )
                s.add(
                    Interaction(
                        business_id=bid,
                        shop_id=sid,
                        channel="system",
                        direction="internal",
                        role="system",
                        text="campaign_draft",
                        meta_json={"campaign_id": campaign.id, "llm": p4_meta},
                    )
                )
                math_paise = {
                    "original_paise": original,
                    "discount_paise": discount,
                    "payable_paise": payable,
                    "payment_link": link["short_url"],
                    "link_id": link["id"],
                }
                s.add(
                    CampaignTarget(
                        campaign_id=campaign.id,
                        shop_id=sid,
                        message=message,
                        math_json=math_paise,
                        status="pending",
                    )
                )
                target_total += payable
                drafts.append(
                    {
                        "shop_id": sid,
                        "name": shop.name,
                        "label": score_by_shop[sid]["label"],
                        "credibility_label": score_by_shop[sid]["label"],
                        "score": score_by_shop[sid]["score"],
                        "days_overdue": days_overdue,
                        "linked": linked,
                        "message": message,
                        "math": {
                            "original": to_rupees(original),
                            "discount": to_rupees(discount),
                            "payable": to_rupees(payable),
                        },
                    }
                )
            campaign.target_amount_paise = target_total
            await audit(
                s,
                "tool.draft_campaign",
                entity_type="campaign",
                entity_id=campaign.id,
                details={"shops": len(shop_ids), "terms": campaign.terms_json},
            )
            return ok(
                campaign_id=campaign.id,
                status="pending_approval",
                terms={
                    "type": ttype,
                    "discount_pct": pct,
                    "deadline_days": deadline_days,
                },
                drafts=drafts,
            )
    except Exception as exc:  # noqa: BLE001
        return err(f"draft_campaign failed: {exc}")


async def _business_name(session, bid: str) -> str:
    from app.models import Business

    b = (await session.execute(select(Business).where(Business.id == bid))).scalar_one_or_none()
    return b.name if b else ""


@mcp.tool()
async def send_campaign(campaign_id: str) -> dict:
    """Send an approved, unexpired campaign. Rejects anything else."""
    try:
        async with session_scope() as s:
            bid = business_id()
            now = utcnow()
            campaign = (
                await s.execute(
                    select(Campaign).where(Campaign.id == campaign_id, Campaign.business_id == bid)
                )
            ).scalar_one_or_none()
            # approved is the post-approval state this tool sends; check_sendable still
            # rejects pending, unapproved, and expired campaigns below.
            if campaign is None or campaign.status not in ("pending_approval", "approved"):
                return err(
                    "campaign_id not found or not pending approval. Call get_pending_campaigns."
                )
            gate_error = await check_sendable(s, campaign, now)
            if gate_error:
                await audit(
                    s,
                    "campaign.send_rejected",
                    entity_type="campaign",
                    entity_id=campaign.id,
                    details={"reason": gate_error},
                )
                return err(gate_error)

            targets = list(
                (
                    await s.execute(
                        select(CampaignTarget).where(CampaignTarget.campaign_id == campaign.id)
                    )
                )
                .scalars()
                .all()
            )
            shops = {
                sh.id: sh
                for sh in (await s.execute(select(Shop).where(Shop.business_id == bid)))
                .scalars()
                .all()
            }
            sent = 0
            failed = 0
            sent_shops: list[str] = []
            failed_shops: list[dict] = []
            for t in targets:
                shop = shops.get(t.shop_id)
                if shop is None:
                    failed += 1
                    failed_shops.append(
                        {"shop_id": t.shop_id, "name": None, "reason": "shop_not_found"}
                    )
                    continue
                if not is_linked_telegram_chat_id(shop.telegram_chat_id):
                    failed += 1
                    failed_shops.append(
                        {
                            "shop_id": shop.id,
                            "name": shop.name,
                            "reason": "telegram_not_linked",
                        }
                    )
                    continue
                res = await deliver("telegram_customer", shop.telegram_chat_id, t.message)
                if res.get("ok"):
                    t.status = "sent"
                    sent += 1
                    sent_shops.append(shop.name)
                else:
                    failed += 1
                    failed_shops.append(
                        {
                            "shop_id": shop.id,
                            "name": shop.name,
                            "reason": "delivery_failed",
                        }
                    )
            campaign.status = "sent"
            campaign.sent_at = now
            await audit(
                s,
                "tool.send_campaign",
                entity_type="campaign",
                entity_id=campaign.id,
                details={"sent": sent, "failed": failed},
            )
            log_event(
                "campaign_sent",
                business_id=bid,
                campaign_id=campaign.id,
                target_count=len(targets),
                sent_count=sent,
                failed_count=failed,
            )
            return ok(
                sent_count=sent,
                failed=failed,
                sent_shops=sent_shops,
                failed_shops=failed_shops,
            )
    except Exception as exc:  # noqa: BLE001
        return err(f"send_campaign failed: {exc}")


@mcp.tool()
async def get_campaign_status(campaign_id: str) -> dict:
    """Counts by target status plus verified recovered amount vs target."""
    try:
        async with session_scope() as s:
            bid = business_id()
            campaign = (
                await s.execute(
                    select(Campaign).where(Campaign.id == campaign_id, Campaign.business_id == bid)
                )
            ).scalar_one_or_none()
            if campaign is None:
                return err("campaign not found")
            targets = list(
                (
                    await s.execute(
                        select(CampaignTarget).where(CampaignTarget.campaign_id == campaign.id)
                    )
                )
                .scalars()
                .all()
            )
            counts = {"promised": 0, "paid": 0, "disputed": 0, "no_reply": 0}
            shop_ids = []
            for t in targets:
                shop_ids.append(t.shop_id)
                if t.status in counts:
                    counts[t.status] += 1
            recovered_paise = 0
            if shop_ids:
                since = campaign.sent_at or campaign.created_at
                rows = (
                    (
                        await s.execute(
                            select(Payment.amount_paise).where(
                                Payment.business_id == bid,
                                Payment.shop_id.in_(shop_ids),
                                Payment.status == "captured",
                                Payment.created_at >= since,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                recovered_paise = sum(int(a) for a in rows)
            target_paise = campaign.target_amount_paise
            recovered_vs_target = (
                round(recovered_paise / target_paise, 3) if target_paise > 0 else 0.0
            )
            await audit(s, "tool.get_campaign_status", entity_id=campaign.id)
            return ok(
                target=to_rupees(target_paise),
                promised=counts["promised"],
                paid=counts["paid"],
                disputed=counts["disputed"],
                no_reply=counts["no_reply"],
                recovered_amount=to_rupees(recovered_paise),
                recovered_vs_target=recovered_vs_target,
            )
    except Exception as exc:  # noqa: BLE001
        return err(f"get_campaign_status failed: {exc}")


@mcp.tool()
async def get_pending_campaigns() -> dict:
    """List unexpired pending_approval campaigns for this business."""
    try:
        async with session_scope() as s:
            bid = business_id()
            pending = await pending_campaigns(s, bid, utcnow())
            result = []
            for campaign in pending:
                shop_names = list(
                    (
                        await s.execute(
                            select(Shop.name)
                            .join(CampaignTarget, CampaignTarget.shop_id == Shop.id)
                            .where(CampaignTarget.campaign_id == campaign.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                result.append(
                    {
                        "campaign_id": campaign.id,
                        "shop_names": shop_names,
                        "target_amount": to_rupees(campaign.target_amount_paise),
                        "created_at": campaign.created_at.isoformat()
                        if campaign.created_at
                        else None,
                        "expires_at": campaign.expires_at.isoformat()
                        if campaign.expires_at
                        else None,
                    }
                )
            await audit(s, "tool.get_pending_campaigns", details={"count": len(result)})
            return ok(campaigns=result)
    except Exception as exc:  # noqa: BLE001
        return err(f"get_pending_campaigns failed: {exc}")


if __name__ == "__main__":
    mcp.run(transport="stdio")

from datetime import timedelta

from sqlalchemy import select

from app.core.approval_gate import record_approval
from app.models import Campaign, CampaignTarget, Shop
from app.models.base import utcnow
from app.models.db import session_scope
from mcp_servers.campaigns import server as campaigns_server


async def test_draft_has_tool_math_and_send_requires_approval(mcp_client):
    async with mcp_client() as mcp:
        found = await mcp.call("ledger", "find_shop", {"query": "Sharma Traders"})
        shop_id = found["matches"][0]["shop_id"]
        draft = await mcp.call(
            "campaigns",
            "draft_campaign",
            {
                "shop_ids": [shop_id],
                "terms": {"type": "discount", "discount_pct": 5, "deadline_days": 5},
            },
        )
        assert draft["ok"] and draft["status"] == "pending_approval"
        math = draft["drafts"][0]["math"]
        assert math == {"original": 42000, "discount": 2100, "payable": 39900}
        cid = draft["campaign_id"]

        rejected = await mcp.call("campaigns", "send_campaign", {"campaign_id": cid})
        assert rejected["ok"] is False
        assert "not approved" in rejected["error"]

        approved = await mcp.call("app", "nope", {})
        assert approved["ok"] is False

        async with session_scope() as s:
            res = await record_approval(s, "biz_demo", cid, "12345")
        assert res["ok"] and res["idempotent"] is False
        async with session_scope() as s:
            res2 = await record_approval(s, "biz_demo", cid, "12345")
        assert res2["ok"] and res2["idempotent"] is True

        sent = await mcp.call("campaigns", "send_campaign", {"campaign_id": cid})
        assert sent["ok"], sent
        assert sent["sent_count"] == 1 and sent["failed"] == 0

        status = await mcp.call("campaigns", "get_campaign_status", {"campaign_id": cid})
        assert status["ok"] and status["target"] == 39900

        async with session_scope() as s:
            camp = (await s.execute(select(Campaign).where(Campaign.id == cid))).scalar_one()
            target = (
                await s.execute(select(CampaignTarget).where(CampaignTarget.campaign_id == cid))
            ).scalar_one()
            assert camp.status == "sent"
            assert "Sharma Wholesale" in target.message
            assert "Wrang" not in target.message
            assert "rzp.io" in target.message or "/dev/pay/sim_" in target.message


async def test_approval_expires_after_60_minutes(mcp_client):
    async with mcp_client() as mcp:
        found = await mcp.call("ledger", "find_shop", {"query": "Gupta Electricals"})
        shop_id = found["matches"][0]["shop_id"]
        draft = await mcp.call(
            "campaigns",
            "draft_campaign",
            {"shop_ids": [shop_id], "terms": {"type": "plain"}},
        )
        cid = draft["campaign_id"]
        async with session_scope() as s:
            res = await record_approval(
                s, "biz_demo", cid, "12345", now=utcnow() + timedelta(minutes=61)
            )
        assert res["ok"] is False and "expired" in res["error"]
        async with session_scope() as s:
            camp = (await s.execute(select(Campaign).where(Campaign.id == cid))).scalar_one()
            assert camp.status == "expired"


async def test_pending_campaigns_and_send_validation(mcp_client):
    async with mcp_client() as mcp:
        found = await mcp.call("ledger", "find_shop", {"query": "Sharma Traders"})
        shop_id = found["matches"][0]["shop_id"]
        draft = await mcp.call(
            "campaigns",
            "draft_campaign",
            {"shop_ids": [shop_id], "terms": {"type": "plain"}},
        )
        assert draft["ok"]
        cid = draft["campaign_id"]

        pending = await mcp.call("campaigns", "get_pending_campaigns", {})
        assert pending["ok"]
        row = next(c for c in pending["campaigns"] if c["campaign_id"] == cid)
        assert row["shop_names"] == ["Sharma Traders"]
        assert row["target_amount"] == 42000
        assert row["created_at"] and row["expires_at"]

        bad = await mcp.call("campaigns", "send_campaign", {"campaign_id": "cmp_7"})
        assert bad == {
            "ok": False,
            "error": "campaign_id not found or not pending approval. "
            "Call get_pending_campaigns.",
        }


async def test_send_campaign_reports_sent_and_failed_shops(mcp_client):
    async with session_scope() as s:
        shops = {
            sh.name: sh
            for sh in (
                await s.execute(
                    select(Shop).where(Shop.name.in_(["Sharma Traders", "Gupta Electricals"]))
                )
            )
            .scalars()
            .all()
        }
        sharma = shops["Sharma Traders"]
        gupta = shops["Gupta Electricals"]
        gupta.telegram_chat_id = None
        sharma_id, gupta_id = sharma.id, gupta.id

    async with mcp_client() as mcp:
        draft = await mcp.call(
            "campaigns",
            "draft_campaign",
            {"shop_ids": [sharma_id, gupta_id], "terms": {"type": "plain"}},
        )
        assert draft["ok"], draft
        cid = draft["campaign_id"]
        async with session_scope() as s:
            res = await record_approval(s, "biz_demo", cid, "12345")
        assert res["ok"]
        sent = await mcp.call("campaigns", "send_campaign", {"campaign_id": cid})
    assert sent["ok"], sent
    assert sent["sent_count"] == 1 and sent["failed"] == 1
    assert {"sent_count", "failed", "sent_shops", "failed_shops"} <= set(sent)
    assert sent["sent_shops"] == ["Sharma Traders"]
    assert sent["failed_shops"] == [
        {"shop_id": gupta_id, "name": "Gupta Electricals", "reason": "telegram_not_linked"}
    ]


async def test_send_campaign_reports_delivery_failure_reason(db_env, monkeypatch):
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        shop_id = shop.id
        now = utcnow()
        campaign = Campaign(
            business_id="biz_demo",
            agent="collections",
            status="approved",
            target_amount_paise=42000,
            created_at=now - timedelta(minutes=1),
            approved_at=now,
            expires_at=now + timedelta(minutes=60),
        )
        s.add(campaign)
        await s.flush()
        s.add(
            CampaignTarget(
                campaign_id=campaign.id,
                shop_id=shop_id,
                message="Pay now",
                math_json={},
            )
        )
        cid = campaign.id

    async def failing_deliver(channel, chat_id, text, **kwargs):
        return {"ok": False, "error": "telegram down"}

    monkeypatch.setattr(campaigns_server, "deliver", failing_deliver)
    sent = await campaigns_server.send_campaign(cid)
    assert sent["ok"] is True
    assert sent["sent_count"] == 0 and sent["failed"] == 1
    assert sent["sent_shops"] == []
    assert sent["failed_shops"] == [
        {"shop_id": shop_id, "name": "Sharma Traders", "reason": "delivery_failed"}
    ]

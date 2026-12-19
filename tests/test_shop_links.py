from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.channels.base import InboundMessage
from app.core import owner_orchestrator
from app.core.customer_handler import handle_customer_message
from app.core.owner_orchestrator import handle_owner_message
from app.models import Shop, ShopLinkToken, Transaction
from app.models.base import utcnow
from app.models.db import session_scope
from app.services.shop_links import (
    build_link_url,
    create_link_token,
    redeem_link_token,
)


class RecordingMCP:
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, server, tool, args):
        self.calls.append((server, tool, args or {}))
        return {"ok": True}


class NoLLM:
    async def complete(self, *args, **kwargs):
        raise AssertionError("LLM must not be called for /start, /link or uploads")


async def _seed_shop_and_token(ttl_days=7):
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        token = await create_link_token(s, shop, ttl_days=ttl_days)
        return shop.id, token.token, token.expires_at


async def test_token_generation_url_and_expiry(db_env):
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        row = await create_link_token(s, shop)
        assert len(row.token) == 16 and row.token.isalnum()
        assert row.expires_at > utcnow() + timedelta(days=6)
        url = build_link_url(row.token)
        assert url == f"https://t.me/wrang_customer_bot?start=link_{row.token}"
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        row = await create_link_token(s, shop)
        row.expires_at = utcnow() - timedelta(seconds=1)
        await s.flush()
        token = row.token
    async with session_scope() as s:
        got, reason = await redeem_link_token(s, "biz_demo", token, 700001)
        assert got is None and reason == "expired"


async def test_token_is_single_use_and_links_shop_chat(db_env):
    shop_id, token, _ = await _seed_shop_and_token()
    async with session_scope() as s:
        shop, reason = await redeem_link_token(s, "biz_demo", token, 700002)
        assert reason is None and shop.id == shop_id
        assert shop.telegram_chat_id == 700002
        token_row = (
            await s.execute(select(ShopLinkToken).where(ShopLinkToken.token == token))
        ).scalar_one()
        assert token_row.used_at is not None
    async with session_scope() as s:
        shop2, reason2 = await redeem_link_token(s, "biz_demo", token, 700003)
        assert shop2 is None and reason2 == "used"
        row = (await s.execute(select(Shop).where(Shop.id == shop_id))).scalar_one()
        assert row.telegram_chat_id == 700002


async def test_customer_start_link_flow_notifies_owner(db_env):
    shop_id, token, _ = await _seed_shop_and_token()
    mcp = RecordingMCP()
    res = await handle_customer_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="800001",
            sender_id="800001",
            role="customer",
            text=f"/start link_{token}",
        ),
    )
    assert res["ok"] and res["linked"] is True and res["shop_id"] == shop_id
    assert res["reply"] == "Sharma Traders ke naam se linked ho gaya ✅"
    sent = [args for srv, tool, args in mcp.calls if tool == "send_outbound"]
    assert any(a["chat_id"] == "800001" and "linked ho gaya" in a["text"] for a in sent)
    assert any(
        a["chat_id"] == "12345" and a["text"] == "Sharma Traders linked ✅" for a in sent
    )
    async with session_scope() as s:
        shop = (await s.execute(select(Shop).where(Shop.id == shop_id))).scalar_one()
        assert shop.telegram_chat_id == 800001

    # Used token gives friendly error and does not relink.
    mcp2 = RecordingMCP()
    reuse = await handle_customer_message(
        mcp=mcp2,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="800002",
            sender_id="800002",
            role="customer",
            text=f"/start link_{token}",
        ),
    )
    assert reuse["ok"] is False and reuse["error"] == "used"
    assert "pehle use ho chuka" in reuse["reply"]
    async with session_scope() as s:
        shop = (await s.execute(select(Shop).where(Shop.id == shop_id))).scalar_one()
        assert shop.telegram_chat_id == 800001


async def test_expired_link_reply_is_friendly(db_env):
    shop_id, token, _ = await _seed_shop_and_token()
    async with session_scope() as s:
        row = (
            await s.execute(select(ShopLinkToken).where(ShopLinkToken.token == token))
        ).scalar_one()
        row.expires_at = utcnow() - timedelta(minutes=1)
    mcp = RecordingMCP()
    res = await handle_customer_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="800010",
            sender_id="800010",
            role="customer",
            text=f"/start link_{token}",
        ),
    )
    assert res["ok"] is False and res["error"] == "expired"
    assert "expire ho gaya" in res["reply"]


async def test_customer_start_without_payload_known_and_unknown(db_env):
    shop_id, token, _ = await _seed_shop_and_token()
    mcp = RecordingMCP()
    linked = await handle_customer_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="800020",
            sender_id="800020",
            role="customer",
            text=f"/start link_{token}",
        ),
    )
    assert linked["ok"]
    hello = await handle_customer_message(
        mcp=RecordingMCP(),
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="800020",
            sender_id="800020",
            role="customer",
            text="/start",
        ),
    )
    assert hello["ok"] and hello["reply"] == "Namaste Sharma Traders ji"

    mcp_unknown = RecordingMCP()
    unknown = await handle_customer_message(
        mcp=mcp_unknown,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="800099",
            sender_id="800099",
            role="customer",
            text="/start",
        ),
    )
    assert unknown["ok"] is False and unknown["error"] == "shop not found"
    assert "linked nahi hai" in unknown["reply"]
    assert any(
        args.get("chat_id") == "800099" for _, tool, args in mcp_unknown.calls
    )


async def test_owner_link_command_and_tool(db_env, mcp_client):
    async with mcp_client() as mcp:
        res = await handle_owner_message(
            mcp=mcp,
            llm=NoLLM(),
            inbound=InboundMessage(
                channel="telegram_owner",
                business_id="biz_demo",
                chat_id="12345",
                sender_id="12345",
                role="owner",
                text="/link Sharma Traders",
            ),
        )
        assert res["ok"] and res["url"].startswith(
            "https://t.me/wrang_customer_bot?start=link_"
        )
        assert "Shop ko ye link bhejo" in res["reply"]
        shop = None
        async with session_scope() as s:
            shop = (
                await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
            ).scalar_one()
            token_rows = (
                await s.execute(
                    select(ShopLinkToken).where(ShopLinkToken.shop_id == shop.id)
                )
            ).scalars().all()
            assert len(token_rows) == 1
        tool = await mcp.call("ledger", "get_shop_link", {"shop_id": shop.id})
        assert tool["ok"] and tool["url"].startswith("https://t.me/")
        assert tool["expires_at"]


class LinkMCP(RecordingMCP):
    async def call(self, server, tool, args):
        self.calls.append((server, tool, args or {}))
        if tool == "get_shop_link":
            return {
                "ok": True,
                "url": "https://t.me/wrang_customer_bot?start=link_test",
                "expires_at": "2099-01-01T00:00:00",
            }
        return {"ok": True}


async def test_link_recompute_hook_only_with_transactions(db_env, monkeypatch):
    calls: list[str] = []

    async def fake_recompute(db, shop_id, **kwargs):
        calls.append(shop_id)
        return {}

    monkeypatch.setattr(owner_orchestrator, "recompute_shop_score", fake_recompute)
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        for idx in range(5):
            s.add(
                Transaction(
                    business_id="biz_demo",
                    shop_id=shop.id,
                    transaction_date=date.today(),
                    amount=Decimal("1000"),
                    method="upi",
                    direction="credit",
                    source="import",
                    invoice_no=f"LINK-HOOK-{idx}",
                )
            )
        await s.flush()
        shop_id = shop.id
    linked = await handle_owner_message(
        mcp=LinkMCP(),
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="/link Sharma Traders",
        ),
    )
    assert linked["ok"] is True
    assert calls == [shop_id]

    calls.clear()
    without_tx = await handle_owner_message(
        mcp=LinkMCP(),
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="/link Yadav General Store",
        ),
    )
    assert without_tx["ok"] is True
    assert calls == []


async def test_customer_bot_rejects_upload_with_polite_message(db_env):
    mcp = RecordingMCP()
    res = await handle_customer_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="800050",
            sender_id="800050",
            role="customer",
            text="",
            attachments=[{"file_id": "doc1", "file_name": "ledger.xlsx"}],
        ),
    )
    assert res["ok"] is False and "uploads not supported" in res["error"]
    sent = [args for _, tool, args in mcp.calls if tool == "send_outbound"]
    assert sent and "owner bot" in sent[0]["text"]

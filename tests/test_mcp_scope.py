from datetime import date

from app.mcp_client import MCPClient
from app.models import Business, Invoice, Shop
from app.models.db import session_scope


async def test_mcp_client_injects_business_scope_into_ledger_server(db_env):
    async with session_scope() as s:
        s.add(Business(id="biz_other", name="Other Traders"))
        await s.flush()
        shop = Shop(
            business_id="biz_other",
            name="Other Only Shop",
            language_pref="en",
            responsiveness=0.5,
            telegram_chat_id=999000001,
        )
        s.add(shop)
        await s.flush()
        s.add(
            Invoice(
                business_id="biz_other",
                shop_id=shop.id,
                invoice_no="INV-OTHER-001",
                amount_paise=1234500,
                due_date=date.today(),
                status="open",
            )
        )

    async with MCPClient("biz_other", database_url=db_env) as other:
        found = await other.call("ledger", "find_shop", {"query": "Other Only Shop"})
        assert found["ok"] is True, found
        names = [m["name"] for m in found["matches"]]
        assert "Other Only Shop" in names
        assert "Sharma Traders" not in names

        summary = await other.call("ledger", "get_business_summary", {})
        assert summary["ok"] is True, summary
        assert summary["total_outstanding"] == 12345

    async with MCPClient("biz_demo", database_url=db_env) as demo:
        found = await demo.call("ledger", "find_shop", {"query": "Other Only Shop"})
        assert found["ok"] is True, found
        assert all(m["name"] != "Other Only Shop" for m in found["matches"])

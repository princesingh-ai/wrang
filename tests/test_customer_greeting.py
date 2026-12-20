from sqlalchemy import select

from app.channels.base import InboundMessage
from app.core.customer_handler import handle_customer_message
from app.models import Shop
from app.models.db import session_scope


class RecordingMCP:
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, server, tool, args):
        self.calls.append((server, tool, args or {}))
        return {"ok": True}


class NoLLM:
    async def complete(self, *args, **kwargs):
        raise AssertionError("LLM must not be called for customer greetings")


async def _shop_chat_id() -> str:
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        return str(shop.telegram_chat_id)


async def test_customer_greeting_linked_shop_skips_llm(db_env):
    chat_id = await _shop_chat_id()
    mcp = RecordingMCP()
    res = await handle_customer_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id=chat_id,
            sender_id=chat_id,
            role="customer",
            text="Hi",
        ),
    )
    assert res["ok"] is True
    assert res["intent"] == "greeting"
    assert res["reply"] == "Namaste Sharma Traders ji"
    assert "data load nahi" not in res["reply"]
    assert all(tool == "send_outbound" for _, tool, _ in mcp.calls)
    sends = [args for _, tool, args in mcp.calls if tool == "send_outbound"]
    assert len(sends) == 1
    assert sends[0]["channel"] == "telegram_customer"
    assert sends[0]["chat_id"] == chat_id
    assert sends[0]["text"] == "Namaste Sharma Traders ji"


async def test_customer_greeting_unknown_shop_returns_unknown_message(db_env):
    mcp = RecordingMCP()
    res = await handle_customer_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="800999",
            sender_id="800999",
            role="customer",
            text="Hello",
        ),
    )
    assert res["ok"] is False and res["error"] == "shop not found"
    assert "linked nahi hai" in res["reply"]
    assert "data load nahi" not in res["reply"]
    assert all(tool == "send_outbound" for _, tool, _ in mcp.calls)
    sends = [args for _, tool, args in mcp.calls if tool == "send_outbound"]
    assert sends and sends[0]["channel"] == "telegram_customer"
    assert sends[0]["chat_id"] == "800999"

from sqlalchemy import select

from app.channels.base import InboundMessage
from app.core import router as router_mod
from app.core.owner_orchestrator import handle_owner_message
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
        raise AssertionError("LLM must not be called")


async def test_owner_id_mapped_as_shop_warns_and_does_not_route_owner_bot(db_env, monkeypatch):
    warnings = []
    monkeypatch.setattr(
        router_mod,
        "log_warning",
        lambda event, **fields: warnings.append((event, fields)),
    )
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        shop.telegram_chat_id = 12345
        await s.flush()
        await router_mod.log_owner_shop_overlaps(s, "biz_demo")
        assert await router_mod.resolve_role(s, "biz_demo", "telegram_owner", "900000002") is None

    assert len(warnings) == 1
    assert warnings[0][0] == "owner_shop_id_overlap"
    assert warnings[0][1]["shop_name"] == "Sharma Traders"
    assert warnings[0][1]["telegram_id"] == 12345

    mcp = RecordingMCP()
    res = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="900000002",
            sender_id="900000002",
            role="owner",
            text="Hi",
        ),
    )
    assert res["ok"] is False and res["error"] == "unauthorized"
    sends = [args for _, tool, args in mcp.calls if tool == "send_outbound"]
    assert len(sends) == 1
    assert sends[0]["channel"] == "telegram_owner"
    assert sends[0]["chat_id"] == "900000002"

import ast
from pathlib import Path

from sqlalchemy import select

from app.channels.base import InboundMessage
from app.core import router as router_mod
from app.core.customer_handler import handle_customer_message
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


async def test_overlapping_owner_id_still_routes_by_inbound_channel(db_env):
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        shop.telegram_chat_id = 12345
        await s.flush()

    owner_mcp = RecordingMCP()
    owner_res = await handle_owner_message(
        mcp=owner_mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="Hi",
        ),
    )
    assert owner_res["ok"] is True
    owner_sends = [args for _, tool, args in owner_mcp.calls if tool == "send_outbound"]
    assert owner_sends and all(a["channel"] == "telegram_owner" for a in owner_sends)

    customer_mcp = RecordingMCP()
    customer_res = await handle_customer_message(
        mcp=customer_mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_customer",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="customer",
            text="Hi",
        ),
    )
    assert customer_res["ok"] is True
    assert customer_res["reply"] == "Namaste Sharma Traders ji"
    customer_sends = [
        args for _, tool, args in customer_mcp.calls if tool == "send_outbound"
    ]
    assert customer_sends and all(a["channel"] == "telegram_customer" for a in customer_sends)


async def test_messaging_send_requires_explicit_role_channel(mcp_client):
    async with mcp_client() as mcp:
        missing = await mcp.call(
            "messaging",
            "send_outbound",
            {"chat_id": "12345", "kind": "text", "text": "no channel"},
        )
        invalid = await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": "12345",
                "channel": "telegram",
                "kind": "text",
                "text": "bad channel",
            },
        )
        explicit = await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": "12345",
                "channel": "telegram_owner",
                "kind": "text",
                "text": "explicit",
            },
        )
    assert missing["ok"] is False
    assert "channel must be" in missing["error"]
    assert invalid["ok"] is False
    assert explicit["ok"] is True, explicit


def test_all_outbound_call_sites_pass_explicit_role_channel():
    root = Path(__file__).resolve().parents[1] / "app"
    found = 0
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "call"
                and len(node.args) >= 3
            ):
                continue
            server, tool, payload = node.args[:3]
            if not (
                isinstance(server, ast.Constant)
                and server.value == "messaging"
                and isinstance(tool, ast.Constant)
                and tool.value == "send_outbound"
            ):
                continue
            found += 1
            assert isinstance(payload, ast.Dict), f"{path}:{node.lineno} non-literal payload"
            keys = {
                key.value
                for key in payload.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            }
            assert "channel" in keys, f"{path}:{node.lineno} missing explicit channel"
            values = {
                key.value: key_node.value
                for key, key_node in zip(payload.keys, payload.values, strict=False)
                if isinstance(key, ast.Constant)
                and key.value == "channel"
                and isinstance(key_node, ast.Constant)
            }
            assert values.get("channel") in ("telegram_owner", "telegram_customer")
    assert found >= 9

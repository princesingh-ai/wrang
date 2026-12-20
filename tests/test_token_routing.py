import asyncio
from datetime import UTC, datetime

import httpx

from app.api import webhooks_telegram
from app.channels import telegram_adapter
from app.channels.base import OutboundMessage
from app.channels.factory import (
    register_adapter,
    reset_adapters,
    send_outbound,
)
from app.config import get_settings
from app.main import app


class _FakeMCP:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def call(self, server, tool, args):
        if server == "messaging" and tool == "send_outbound":
            args = args or {}
            return await send_outbound(
                OutboundMessage(
                    channel=args.get("channel", "telegram_customer"),
                    chat_id=str(args.get("chat_id", "")),
                    kind=args.get("kind", "text"),
                    text=args.get("text", ""),
                    actions=args.get("actions") or [],
                    document_url=args.get("document_url"),
                )
            )
        return {"ok": True}


def _update(update_id: int, chat_id: int, text: str) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": int(datetime.now(UTC).timestamp()),
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id, "is_bot": False, "first_name": "Test"},
            "text": text,
        },
    }


def _install_fake_telegram(monkeypatch):
    sent: list[dict] = []
    seen = asyncio.Event()

    class FakeSession:
        async def close(self):
            return None

    class FakeBot:
        def __init__(self, token=None, **kwargs):
            self.token = token
            self.id = int(str(token).split(":", 1)[0]) if token else 0
            self.session = FakeSession()

        async def send_message(self, **kwargs):
            sent.append({"token": self.token, **kwargs})
            seen.set()

        async def answer_callback_query(self, *args, **kwargs):
            return None

    monkeypatch.setattr(telegram_adapter, "Bot", FakeBot)
    reset_adapters()
    for channel, adapter in telegram_adapter.build_telegram_adapters().items():
        register_adapter(channel, adapter)
    return sent, seen


async def test_send_outbound_uses_role_specific_bot_token(isolated_test_env, monkeypatch):
    sent, _ = _install_fake_telegram(monkeypatch)
    settings = get_settings()

    owner = await send_outbound(
        OutboundMessage(channel="telegram_owner", chat_id="12345", kind="text", text="owner")
    )
    customer = await send_outbound(
        OutboundMessage(channel="telegram_customer", chat_id="12345", kind="text", text="cust")
    )

    assert owner["ok"] and customer["ok"]
    assert [item["token"] for item in sent] == [
        settings.telegram_owner_bot_token,
        settings.telegram_customer_bot_token,
    ]
    owner_adapter = telegram_adapter.build_telegram_adapters()["telegram_owner"]
    customer_adapter = telegram_adapter.build_telegram_adapters()["telegram_customer"]
    assert owner_adapter.bot is not customer_adapter.bot
    assert owner_adapter.bot.token != customer_adapter.bot.token


async def test_webhooks_route_outbound_through_correct_bot_token(
    db_env, isolated_test_env, monkeypatch
):
    sent, seen = _install_fake_telegram(monkeypatch)
    settings = get_settings()

    async def fake_owner(*, mcp, llm, inbound):
        await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": inbound.chat_id,
                "channel": inbound.channel,
                "kind": "text",
                "text": "owner reply",
            },
        )

    async def fake_customer(*, mcp, llm, inbound):
        await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": inbound.chat_id,
                "channel": inbound.channel,
                "kind": "text",
                "text": "customer reply",
            },
        )

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", fake_owner)
    monkeypatch.setattr(webhooks_telegram, "handle_customer_message", fake_customer)
    monkeypatch.setattr(webhooks_telegram, "MCPClient", lambda business_id: _FakeMCP())

    headers = {"X-Telegram-Bot-Api-Secret-Token": settings.telegram_webhook_secret}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        owner_res = await client.post(
            "/webhooks/telegram/owner", json=_update(101, 12345, "Hi"), headers=headers
        )
        assert owner_res.status_code == 200
        await asyncio.wait_for(seen.wait(), timeout=3)
        seen.clear()
        customer_res = await client.post(
            "/webhooks/telegram/customer", json=_update(102, 800001, "Hi"), headers=headers
        )
        assert customer_res.status_code == 200
        await asyncio.wait_for(seen.wait(), timeout=3)

    by_text = {item["text"]: item for item in sent}
    assert by_text["owner reply"]["token"] == settings.telegram_owner_bot_token
    assert by_text["customer reply"]["token"] == settings.telegram_customer_bot_token

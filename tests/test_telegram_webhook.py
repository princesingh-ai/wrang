from datetime import UTC, datetime

import httpx

from app.api import webhooks_telegram
from app.config import get_settings
from app.main import app


class _FakeMCP:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def call(self, server, tool, args):
        return {"ok": True}


async def test_owner_webhook_feeds_aiogram_dispatcher(db_env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_OWNER_BOT_TOKEN", "111111:AA_test_token")
    get_settings.cache_clear()
    received = []

    async def fake_handle_owner_message(*, mcp, llm, inbound):
        received.append(inbound)

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", fake_handle_owner_message)
    monkeypatch.setattr(webhooks_telegram, "MCPClient", lambda business_id: _FakeMCP())

    update = {
        "update_id": 10001,
        "message": {
            "message_id": 1,
            "date": int(datetime.now(UTC).timestamp()),
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345, "is_bot": False, "first_name": "Owner"},
            "text": "Kitna outstanding hai?",
        },
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.post(
            "/webhooks/telegram/owner",
            json=update,
            headers={"X-Telegram-Bot-Api-Secret-Token": get_settings().telegram_webhook_secret},
        )
    assert res.status_code == 200 and res.json() == {"ok": True}
    assert len(received) == 1
    assert received[0].channel == "telegram_owner"
    assert received[0].chat_id == "12345"
    assert received[0].sender_id == "12345"
    assert received[0].text == "Kitna outstanding hai?"


async def test_duplicate_update_id_is_ignored(db_env, monkeypatch):
    received = []

    async def fake_handle_owner_message(*, mcp, llm, inbound):
        received.append(inbound)

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", fake_handle_owner_message)
    monkeypatch.setattr(webhooks_telegram, "MCPClient", lambda business_id: _FakeMCP())

    update = {
        "update_id": 10002,
        "message": {
            "message_id": 2,
            "date": int(datetime.now(UTC).timestamp()),
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345, "is_bot": False, "first_name": "Owner"},
            "text": "Hi",
        },
    }
    headers = {"X-Telegram-Bot-Api-Secret-Token": get_settings().telegram_webhook_secret}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for _ in range(2):
            res = await client.post(
                "/webhooks/telegram/owner", json=update, headers=headers
            )
            assert res.status_code == 200 and res.json() == {"ok": True}
    assert len(received) == 1

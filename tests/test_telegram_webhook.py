import asyncio
from datetime import UTC, datetime

import httpx

from app.api import webhooks_telegram
from app.channels.telegram_adapter import TelegramAdapter
from app.config import get_settings
from app.core.telegram_queue import wait_telegram_idle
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
    assert await wait_telegram_idle(timeout=3)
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
    assert await wait_telegram_idle(timeout=3)
    assert len(received) == 1


def _text_update(update_id: int, text: str, chat_id: int = 12345) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": int(datetime.now(UTC).timestamp()),
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id, "is_bot": False, "first_name": "Owner"},
            "text": text,
        },
    }


def _headers() -> dict:
    return {"X-Telegram-Bot-Api-Secret-Token": get_settings().telegram_webhook_secret}


async def test_webhook_returns_before_slow_handler_runs(db_env, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    finished = False

    async def slow_handler(*, mcp, llm, inbound):
        nonlocal finished
        started.set()
        await release.wait()
        finished = True

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", slow_handler)
    monkeypatch.setattr(webhooks_telegram, "MCPClient", lambda business_id: _FakeMCP())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.post(
            "/webhooks/telegram/owner",
            json=_text_update(10003, "slow"),
            headers=_headers(),
        )
        assert res.status_code == 200 and res.json() == {"ok": True}
        assert finished is False
        await asyncio.wait_for(started.wait(), timeout=2)
        assert finished is False
        release.set()
        assert await wait_telegram_idle(timeout=3)
    assert finished is True


async def test_rapid_messages_combine_before_processing(db_env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_DEBOUNCE_SECONDS", "0.15")
    get_settings.cache_clear()
    received = []

    async def fake_handle_owner_message(*, mcp, llm, inbound):
        received.append(inbound)

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", fake_handle_owner_message)
    monkeypatch.setattr(webhooks_telegram, "MCPClient", lambda business_id: _FakeMCP())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        first = await client.post(
            "/webhooks/telegram/owner",
            json=_text_update(10004, "Early payment 2% off"),
            headers=_headers(),
        )
        second = await client.post(
            "/webhooks/telegram/owner",
            json=_text_update(10005, "3 din mai"),
            headers=_headers(),
        )
    assert first.status_code == 200 and second.status_code == 200
    assert await wait_telegram_idle(timeout=3)
    assert len(received) == 1
    assert received[0].text == "Early payment 2% off\n3 din mai"


async def test_duplicate_callback_query_id_is_ignored(db_env, monkeypatch):
    handled = []
    answered = []

    async def fake_handle_owner_message(*, mcp, llm, inbound):
        handled.append(inbound)

    async def fake_answer_callback(self, callback_query_id):
        answered.append(callback_query_id)

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", fake_handle_owner_message)
    monkeypatch.setattr(webhooks_telegram, "MCPClient", lambda business_id: _FakeMCP())
    monkeypatch.setattr(TelegramAdapter, "answer_callback", fake_answer_callback)

    base = {
        "callback_query": {
            "id": "cb-dup-1",
            "from": {"id": 12345, "is_bot": False, "first_name": "Owner"},
            "message": {"chat": {"id": 12345, "type": "private"}},
            "data": "action:approve:cmp1",
        }
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for update_id in (10006, 10007):
            res = await client.post(
                "/webhooks/telegram/owner",
                json={**base, "update_id": update_id},
                headers=_headers(),
            )
            assert res.status_code == 200
    assert await wait_telegram_idle(timeout=3)
    assert len(handled) == 1
    assert handled[0].action == "action:approve:cmp1"
    assert answered == ["cb-dup-1"]

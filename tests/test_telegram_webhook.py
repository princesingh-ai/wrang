import asyncio
import time
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import BigInteger, func, select

from app.api import webhooks_telegram
from app.channels.telegram_adapter import TelegramAdapter
from app.config import get_settings
from app.core.telegram_queue import wait_telegram_idle
from app.main import app
from app.models import TelegramUpdate
from app.models.base import utcnow
from app.models.db import session_scope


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
        started_at = time.perf_counter()
        res = await client.post(
            "/webhooks/telegram/owner",
            json=_text_update(10003, "slow"),
            headers=_headers(),
        )
        elapsed = time.perf_counter() - started_at
        assert res.status_code == 200 and res.json() == {"ok": True}
        assert elapsed < 0.5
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


async def test_invalid_secret_does_not_claim_or_enqueue(db_env, monkeypatch):
    received = []

    async def fake_handle_owner_message(*, mcp, llm, inbound):
        received.append(inbound)

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", fake_handle_owner_message)
    monkeypatch.setattr(webhooks_telegram, "MCPClient", lambda business_id: _FakeMCP())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.post(
            "/webhooks/telegram/owner",
            json=_text_update(10008, "Hi"),
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
        )
    assert res.status_code == 200 and res.json() == {"ok": False, "error": "invalid secret"}
    assert await wait_telegram_idle(timeout=1)
    assert received == []
    async with session_scope() as s:
        count = (
            await s.execute(select(func.count()).select_from(TelegramUpdate))
        ).scalar_one()
    assert count == 0


async def test_update_id_is_bigint_and_dedupe_is_role_scoped(db_env, monkeypatch):
    assert isinstance(TelegramUpdate.__table__.c.update_id.type, BigInteger)
    owner_received = []
    customer_received = []

    async def fake_owner(*, mcp, llm, inbound):
        owner_received.append(inbound)

    async def fake_customer(*, mcp, llm, inbound):
        customer_received.append(inbound)

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", fake_owner)
    monkeypatch.setattr(webhooks_telegram, "handle_customer_message", fake_customer)
    monkeypatch.setattr(webhooks_telegram, "MCPClient", lambda business_id: _FakeMCP())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        owner_res = await client.post(
            "/webhooks/telegram/owner",
            json=_text_update(10009, "owner msg", chat_id=12345),
            headers=_headers(),
        )
        customer_res = await client.post(
            "/webhooks/telegram/customer",
            json=_text_update(10009, "customer msg", chat_id=800001),
            headers=_headers(),
        )
    assert owner_res.status_code == 200 and customer_res.status_code == 200
    assert await wait_telegram_idle(timeout=3)
    assert len(owner_received) == 1 and len(customer_received) == 1


async def test_old_telegram_updates_are_purged(db_env):
    async with session_scope() as s:
        s.add(
            TelegramUpdate(
                business_id="biz_demo",
                role="owner",
                update_id=1,
                received_at=utcnow() - timedelta(days=8),
            )
        )
        s.add(
            TelegramUpdate(
                business_id="biz_demo",
                role="owner",
                update_id=2,
                received_at=utcnow() - timedelta(days=6),
            )
        )
    removed = await webhooks_telegram.purge_old_telegram_updates()
    assert removed == 1
    async with session_scope() as s:
        remaining = (
            await s.execute(select(TelegramUpdate.update_id))
        ).scalars().all()
    assert remaining == [2]


async def test_enqueue_failure_is_logged_and_webhook_acknowledges(db_env, monkeypatch):
    events = []

    def fail_enqueue(**kwargs):
        raise RuntimeError("queue down")

    monkeypatch.setattr(webhooks_telegram, "enqueue_inbound", fail_enqueue)
    monkeypatch.setattr(
        webhooks_telegram,
        "log_event",
        lambda event, **fields: events.append((event, fields)),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.post(
            "/webhooks/telegram/owner",
            json=_text_update(10010, "Hi"),
            headers=_headers(),
        )
    assert res.status_code == 200 and res.json() == {"ok": True}
    assert ("telegram_enqueue_failed", {"role": "owner", "error_class": "RuntimeError"}) in events
    async with session_scope() as s:
        count = (
            await s.execute(select(func.count()).select_from(TelegramUpdate))
        ).scalar_one()
    assert count == 1

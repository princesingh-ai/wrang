import asyncio

from app.channels.base import InboundMessage
from app.config import get_settings
from app.core.telegram_queue import (
    enqueue_inbound,
    reset_telegram_queue,
    wait_telegram_idle,
)


def _item(chat_id: str, text: str, *, action: str | None = None) -> InboundMessage:
    return InboundMessage(
        channel="telegram_owner",
        business_id="biz_demo",
        chat_id=chat_id,
        sender_id=chat_id,
        role="owner",
        text=text,
        action=action,
    )


async def test_per_chat_fifo_and_cross_chat_concurrency():
    release = asyncio.Event()
    first_started = asyncio.Event()
    events: list[tuple[str, str, str]] = []

    async def processor(role, inbound, callback_ids):
        events.append(("start", inbound.chat_id, inbound.text))
        if inbound.chat_id == "c1" and inbound.text == "first":
            first_started.set()
            await release.wait()
        events.append(("end", inbound.chat_id, inbound.text))

    reset_telegram_queue()
    enqueue_inbound(
        role="owner",
        inbound=_item("c1", "first", action="action:reject:x"),
        processor=processor,
    )
    enqueue_inbound(
        role="owner",
        inbound=_item("c1", "second", action="action:reject:x"),
        processor=processor,
    )
    enqueue_inbound(
        role="owner",
        inbound=_item("c2", "other", action="action:reject:x"),
        processor=processor,
    )

    await asyncio.wait_for(first_started.wait(), timeout=2)
    for _ in range(100):
        if ("end", "c2", "other") in events:
            break
        await asyncio.sleep(0.01)
    assert ("end", "c2", "other") in events
    assert ("start", "c1", "second") not in events

    release.set()
    assert await wait_telegram_idle(timeout=2)
    assert events.index(("end", "c1", "first")) < events.index(("start", "c1", "second"))
    reset_telegram_queue()


async def test_rapid_plain_text_messages_are_batched(monkeypatch):
    monkeypatch.setenv("TELEGRAM_DEBOUNCE_SECONDS", "0.1")
    get_settings.cache_clear()
    received: list[InboundMessage] = []

    async def processor(role, inbound, callback_ids):
        received.append(inbound)

    reset_telegram_queue()
    enqueue_inbound(
        role="owner",
        inbound=_item("c1", "Early payment 2% off"),
        processor=processor,
    )
    enqueue_inbound(role="owner", inbound=_item("c1", "3 din mai"), processor=processor)
    assert await wait_telegram_idle(timeout=2)
    assert len(received) == 1
    assert received[0].text == "Early payment 2% off\n3 din mai"


async def test_callbacks_commands_and_uploads_are_not_batched(monkeypatch):
    monkeypatch.setenv("TELEGRAM_DEBOUNCE_SECONDS", "0.2")
    get_settings.cache_clear()
    received: list[tuple[InboundMessage, list[str]]] = []

    async def processor(role, inbound, callback_ids):
        received.append((inbound, callback_ids))

    upload = InboundMessage(
        channel="telegram_owner",
        business_id="biz_demo",
        chat_id="c1",
        sender_id="c1",
        role="owner",
        text="",
        attachments=[{"file_id": "doc1"}],
    )
    reset_telegram_queue()
    enqueue_inbound(role="owner", inbound=_item("c1", "pending text"), processor=processor)
    enqueue_inbound(
        role="owner", inbound=_item("c1", "/link Sharma Traders"), processor=processor
    )
    enqueue_inbound(
        role="owner", inbound=_item("c1", "/addshop Naya shop: X, 1"), processor=processor
    )
    enqueue_inbound(
        role="owner", inbound=_item("c1", "Naya shop: Y, 2"), processor=processor
    )
    enqueue_inbound(role="owner", inbound=upload, processor=processor)
    enqueue_inbound(
        role="owner",
        inbound=_item("c1", "", action="action:approve:cmp1"),
        processor=processor,
        callback_id="cb1",
    )

    assert await wait_telegram_idle(timeout=2)
    texts = [inbound.text for inbound, _ in received]
    assert texts == [
        "pending text",
        "/link Sharma Traders",
        "/addshop Naya shop: X, 1",
        "Naya shop: Y, 2",
        "",
        "",
    ]
    assert received[4][0].attachments == [{"file_id": "doc1"}]
    assert received[5][0].action == "action:approve:cmp1"
    assert received[5][1] == ["cb1"]
    assert all(callback_ids == [] for _, callback_ids in received[:5])

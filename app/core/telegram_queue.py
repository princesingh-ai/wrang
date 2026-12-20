"""Per-chat FIFO Telegram inbound queue with a short debounce/batching window."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.channels.base import InboundMessage
from app.config import get_settings
from app.core.intents import is_noise_text
from app.obs.logging import log_warning

Processor = Callable[[str, InboundMessage, list[str]], Awaitable[Any]]
_NON_BATCHABLE_TEXT_RE = re.compile(r"^\s*(?:/|naya\s+shop\s*:)", re.IGNORECASE)


@dataclass
class _Group:
    inbound: InboundMessage
    callback_ids: list[str] = field(default_factory=list)


@dataclass
class _ChatState:
    key: tuple[str, str]
    role: str
    processor: Processor | None = None
    pending: list[InboundMessage] = field(default_factory=list)
    timer: asyncio.TimerHandle | None = None
    ready: asyncio.Queue[_Group] = field(default_factory=asyncio.Queue)
    worker: asyncio.Task[None] | None = None


_chats: dict[tuple[str, str], _ChatState] = {}


def _batchable(inbound: InboundMessage) -> bool:
    if inbound.action is not None or inbound.attachments:
        return False
    text = (inbound.text or "").strip()
    return bool(text) and not _NON_BATCHABLE_TEXT_RE.match(text)


def _same_sender(left: InboundMessage, right: InboundMessage) -> bool:
    return (
        left.channel == right.channel
        and left.business_id == right.business_id
        and left.sender_id == right.sender_id
        and left.role == right.role
    )


def _combine(items: list[InboundMessage]) -> InboundMessage:
    if len(items) == 1:
        return items[0]
    first = items[0]
    parts = [
        (item.text or "").strip()
        for item in items
        if (item.text or "").strip() and not is_noise_text(item.text or "")
    ]
    text = "\n".join(parts)
    return InboundMessage(
        channel=first.channel,
        business_id=first.business_id,
        chat_id=first.chat_id,
        sender_id=first.sender_id,
        role=first.role,
        text=text,
        attachments=[],
        action=None,
        raw=items[-1].raw,
    )


def _ensure_worker(state: _ChatState) -> None:
    if state.processor is None:
        return
    if state.worker is None or state.worker.done():
        state.worker = asyncio.create_task(_worker(state))


def _flush_pending(state: _ChatState) -> None:
    if state.timer is not None:
        state.timer.cancel()
        state.timer = None
    if not state.pending:
        return
    items = state.pending
    state.pending = []
    state.ready.put_nowait(_Group(inbound=_combine(items)))
    _ensure_worker(state)


async def _worker(state: _ChatState) -> None:
    try:
        while True:
            try:
                group = state.ready.get_nowait()
            except asyncio.QueueEmpty:
                break
            try:
                processor = state.processor
                if processor is not None:
                    await processor(state.role, group.inbound, group.callback_ids)
            except Exception as exc:  # noqa: BLE001
                log_warning(
                    "telegram_batch_failed",
                    role=state.role,
                    chat_id=group.inbound.chat_id,
                    error_class=type(exc).__name__,
                )
    finally:
        state.worker = None


def enqueue_inbound(
    *,
    role: str,
    inbound: InboundMessage,
    processor: Processor,
    callback_id: str | None = None,
) -> None:
    """Queue an inbound update for its chat; rapid text messages are batched."""
    if (
        inbound.action is None
        and not inbound.attachments
        and is_noise_text(inbound.text)
    ):
        # Pure punctuation/emoji is a no-op and must not reset a pending debounce.
        return
    key = (role, str(inbound.chat_id))
    state = _chats.get(key)
    if state is None:
        state = _ChatState(key=key, role=role)
        _chats[key] = state
    state.processor = processor

    if callback_id is not None or not _batchable(inbound):
        if state.pending:
            _flush_pending(state)
        callback_ids = [callback_id] if callback_id else []
        state.ready.put_nowait(_Group(inbound=inbound, callback_ids=callback_ids))
        _ensure_worker(state)
        return

    if state.pending and not _same_sender(state.pending[-1], inbound):
        _flush_pending(state)
    state.pending.append(inbound)
    if state.timer is not None:
        state.timer.cancel()
    delay = max(0.0, float(get_settings().telegram_debounce_seconds))
    loop = asyncio.get_running_loop()
    state.timer = loop.call_later(delay, _flush_pending, state)


async def wait_telegram_idle(timeout: float = 5.0) -> bool:
    """Wait until every chat's debounce buffer and worker queue are drained."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        busy = False
        for state in list(_chats.values()):
            if (
                state.pending
                or state.timer is not None
                or not state.ready.empty()
                or (state.worker is not None and not state.worker.done())
            ):
                busy = True
                break
        if not busy:
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.01)


def reset_telegram_queue() -> None:
    for state in _chats.values():
        if state.timer is not None:
            state.timer.cancel()
        if state.worker is not None and not state.worker.done():
            state.worker.cancel()
    _chats.clear()

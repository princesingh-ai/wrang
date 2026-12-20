"""Telegram adapter (aiogram 3.x). The only module that imports aiogram."""

import asyncio
import io
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from httpx import AsyncClient

from app.channels.base import ChannelAdapter, InboundMessage, OutboundMessage
from app.config import get_settings


class TelegramAdapter(ChannelAdapter):
    supports_edit = True

    def __init__(self, channel: str, token: str, business_id: str) -> None:
        self.channel = channel
        self.token = token
        self.business_id = business_id
        self._bot: Bot | None = None
        self._dispatcher: Dispatcher | None = None
        self._on_inbound: Callable[[InboundMessage], Awaitable[Any]] | None = None

    @property
    def bot(self) -> Bot:
        if self._bot is None:
            self._bot = Bot(token=self.token)
        return self._bot

    async def close(self) -> None:
        if self._bot is not None:
            await self._bot.session.close()
            self._bot = None

    def _keyboard(self, actions: list[dict[str, Any]]) -> InlineKeyboardMarkup:
        rows = []
        for action in actions:
            callback_data = f"action:{action['id']}:{action['entity_id']}"
            rows.append(
                [InlineKeyboardButton(text=str(action["label"]), callback_data=callback_data)]
            )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def send(self, message: OutboundMessage) -> str | None:
        chat_id = message.chat_id
        if message.edit_message_id:
            kwargs: dict[str, Any] = {
                "chat_id": chat_id,
                "message_id": int(message.edit_message_id),
                "text": message.text,
            }
            if message.kind == "buttons" and message.actions:
                kwargs["reply_markup"] = self._keyboard(message.actions)
            try:
                await self.bot.edit_message_text(**kwargs)
                return str(message.edit_message_id)
            except Exception:  # noqa: BLE001
                # Edit can fail if the ack message was deleted/too old; send a fresh one.
                pass
        if message.kind == "buttons" and message.actions:
            try:
                sent = await self.bot.send_message(
                    chat_id=chat_id,
                    text=message.text,
                    reply_markup=self._keyboard(message.actions),
                )
                return str(getattr(sent, "message_id", "")) or None
            except Exception:  # noqa: BLE001
                # Platforms without inline buttons get a numbered text menu.
                menu = "\n".join(
                    f"{i}. {a['label']}" for i, a in enumerate(message.actions, start=1)
                )
                sent = await self.bot.send_message(
                    chat_id=chat_id, text=f"{message.text}\n\n{menu}"
                )
                return str(getattr(sent, "message_id", "")) or None
        if message.kind == "document":
            if not message.document_url:
                raise ValueError("document message requires document_url")
            if message.text:
                await self.bot.send_message(chat_id=chat_id, text=message.text)
            if message.document_url.startswith(("http://", "https://")):
                # Telegram cannot fetch Quick Tunnel URLs; upload bytes ourselves.
                async with AsyncClient(timeout=20.0, follow_redirects=True) as client:
                    resp = await client.get(message.document_url)
                    resp.raise_for_status()
                filename = (
                    message.document_url.split("?", 1)[0].rsplit("/", 1)[-1] or "document"
                )
                document: Any = BufferedInputFile(resp.content, filename=filename)
            else:
                document = message.document_url
            await self.bot.send_document(chat_id=chat_id, document=document)
            return None
        sent = await self.bot.send_message(chat_id=chat_id, text=message.text)
        return str(getattr(sent, "message_id", "")) or None

    def parse_inbound(self, raw: dict[str, Any]) -> InboundMessage:
        if any(k in raw for k in ("message", "callback_query", "edited_message")):
            return self.parse_update(raw)
        return InboundMessage(
            channel=self.channel,
            business_id=raw.get("business_id", self.business_id),
            chat_id=str(raw.get("chat_id", "")),
            sender_id=str(raw.get("sender_id", raw.get("chat_id", ""))),
            role=raw.get("role", "owner" if "owner" in self.channel else "customer"),
            text=raw.get("text", "") or "",
            attachments=raw.get("attachments", []),
            action=raw.get("action"),
            raw=raw,
        )

    def parse_update(self, update: dict[str, Any]) -> InboundMessage:
        role = "owner" if "owner" in self.channel else "customer"
        if "callback_query" in update and update["callback_query"]:
            cq = update["callback_query"]
            msg = cq.get("message") or {}
            chat_id = str((msg.get("chat") or {}).get("id", ""))
            sender_id = str((cq.get("from") or {}).get("id", ""))
            return InboundMessage(
                channel=self.channel,
                business_id=self.business_id,
                chat_id=chat_id,
                sender_id=sender_id,
                role=role,
                text="",
                action=cq.get("data"),
                raw=update,
            )
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        attachments: list[Any] = []
        if message.get("document"):
            attachments.append(message["document"])
        if message.get("photo"):
            attachments.append(message["photo"])
        return InboundMessage(
            channel=self.channel,
            business_id=self.business_id,
            chat_id=str(chat.get("id", "")),
            sender_id=str(sender.get("id", "")),
            role=role,
            text=message.get("text", "") or message.get("caption", "") or "",
            attachments=attachments,
            action=None,
            raw=update,
        )

    def build_dispatcher(self) -> Dispatcher:
        if self._dispatcher is None:
            dp = Dispatcher()

            @dp.message()
            async def _on_message(message: Message, **_: Any) -> None:
                payload = message.model_dump(by_alias=True, exclude_none=True)
                await self._feed_inbound({"message": payload})

            @dp.edited_message()
            async def _on_edited_message(message: Message, **_: Any) -> None:
                payload = message.model_dump(by_alias=True, exclude_none=True)
                await self._feed_inbound({"edited_message": payload})

            @dp.callback_query()
            async def _on_callback_query(callback_query: CallbackQuery, **_: Any) -> None:
                payload = callback_query.model_dump(by_alias=True, exclude_none=True)
                await self._feed_inbound({"callback_query": payload})

            self._dispatcher = dp
        return self._dispatcher

    async def _feed_inbound(self, update: dict[str, Any]) -> None:
        if self._on_inbound is not None:
            await self._on_inbound(self.parse_update(update))

    async def feed_update(
        self,
        update: dict[str, Any],
        on_inbound: Callable[[InboundMessage], Awaitable[Any]],
        *,
        dispatcher: Dispatcher | None = None,
    ) -> None:
        self._on_inbound = on_inbound
        dp = dispatcher or self.build_dispatcher()
        await dp.feed_update(self.bot, Update.model_validate(update))

    async def download_file(self, file_id: str) -> bytes:
        tg_file = await self.bot.get_file(file_id)
        buf = io.BytesIO()
        await self.bot.download_file(tg_file.file_path, destination=buf)
        return buf.getvalue()

    async def answer_callback(self, callback_query_id: str) -> None:
        try:
            await self.bot.answer_callback_query(callback_query_id)
        except Exception:  # noqa: BLE001
            pass

    async def set_webhook(self, url: str, secret_token: str) -> None:
        await self.bot.set_webhook(url, secret_token=secret_token)

    async def poll_once(self, offset: int | None = None) -> tuple[list[dict[str, Any]], int | None]:
        updates = await self.bot.get_updates(offset=offset, timeout=20)
        max_id = offset
        payloads = []
        for u in updates:
            max_id = u.update_id + 1
            payloads.append(u.model_dump())
        return payloads, max_id

    async def poll_forever(self, on_inbound: Callable[[InboundMessage], Awaitable[Any]]) -> None:
        offset: int | None = None
        while True:
            updates, offset = await self.poll_once(offset)
            for update in updates:
                await on_inbound(self.parse_update(update))
            if not updates:
                await asyncio.sleep(0.5)


async def fetch_bot_identity(token: str) -> dict[str, Any]:
    """Return public bot identity (never log the token itself)."""
    bot = Bot(token=token)
    try:
        me = await bot.get_me()
        return {"id": me.id, "username": me.username or "", "name": me.full_name}
    finally:
        await bot.session.close()


def build_telegram_adapters() -> dict[str, TelegramAdapter]:
    settings = get_settings()
    adapters: dict[str, TelegramAdapter] = {}
    if settings.telegram_owner_bot_token:
        adapters["telegram_owner"] = TelegramAdapter(
            "telegram_owner", settings.telegram_owner_bot_token, settings.business_id
        )
    if settings.telegram_customer_bot_token:
        adapters["telegram_customer"] = TelegramAdapter(
            "telegram_customer", settings.telegram_customer_bot_token, settings.business_id
        )
    return adapters

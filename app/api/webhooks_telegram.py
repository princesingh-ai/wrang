"""Telegram webhook endpoints for owner and customer bots."""

import hmac
import time
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.channels.base import InboundMessage, OutboundMessage
from app.channels.telegram_adapter import build_telegram_adapters
from app.config import get_settings
from app.core.customer_handler import handle_customer_message
from app.core.intents import (
    is_campaign_selection_request,
    is_full_list_query,
    is_greeting,
    is_noise_text,
    is_summary_query,
    parse_overdue_query,
)
from app.core.owner_orchestrator import handle_owner_message
from app.core.telegram_queue import enqueue_inbound
from app.llm.sarvam import SarvamClient
from app.mcp_client import MCPClient
from app.models import TelegramUpdate
from app.models.base import utcnow
from app.models.business import new_id
from app.models.db import session_scope
from app.obs.logging import log_event, log_warning
from app.obs.timing import record_owner_turn, turn_timing

router = APIRouter()

TELEGRAM_UPDATE_RETENTION_DAYS = 7
_shared_mcp: Any | None = None


def set_shared_mcp(client: Any | None) -> None:
    """Share one long-lived MCP client (and its stdio sessions) across turns."""
    global _shared_mcp
    _shared_mcp = client


class _AckMCP:
    """Edits the immediate ack message in place with the first final owner reply."""

    def __init__(self, inner: Any, message_id: str) -> None:
        self._inner = inner
        self._message_id = message_id
        self._edited = False

    async def call(self, server: str, tool: str, args: dict | None = None) -> dict:
        args = args or {}
        if (
            not self._edited
            and server == "messaging"
            and tool == "send_outbound"
            and args.get("channel") == "telegram_owner"
            and not args.get("edit_message_id")
        ):
            args = {**args, "edit_message_id": self._message_id}
            result = await self._inner.call(server, tool, args)
            if isinstance(result, dict) and result.get("ok", True):
                self._edited = True
            return result
        return await self._inner.call(server, tool, args)


def _secret_ok(request: Request, expected: str) -> bool:
    got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    return bool(expected) and hmac.compare_digest(got, expected)


def _callback_id(update: dict[str, Any]) -> str | None:
    callback = update.get("callback_query")
    if isinstance(callback, dict) and callback.get("id") is not None:
        return str(callback["id"])
    return None


async def _claim_update(role: str, update: dict[str, Any]) -> bool:
    raw_update_id = update.get("update_id")
    try:
        update_id = int(raw_update_id) if raw_update_id is not None else None
    except (TypeError, ValueError):
        update_id = None
    callback_id = _callback_id(update)
    if update_id is None and callback_id is None:
        return True
    values = {
        "id": new_id(),
        "business_id": get_settings().business_id,
        "role": role,
        "update_id": update_id,
        "callback_id": callback_id,
        "received_at": utcnow(),
    }
    async with session_scope() as s:
        dialect = s.get_bind().dialect.name
        insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
        result = await s.execute(
            insert_fn(TelegramUpdate).values(**values).on_conflict_do_nothing()
        )
        inserted = bool(result.rowcount)
    if not inserted:
        log_event(
            "telegram_update_duplicate",
            role=role,
            update_id=update_id,
            callback_id=callback_id,
        )
    return inserted


async def purge_old_telegram_updates(days: int = TELEGRAM_UPDATE_RETENTION_DAYS) -> int:
    cutoff = utcnow() - timedelta(days=days)
    async with session_scope() as s:
        result = await s.execute(
            delete(TelegramUpdate).where(TelegramUpdate.received_at < cutoff)
        )
        return int(result.rowcount or 0)


def _needs_ack(role: str, inbound: InboundMessage) -> bool:
    if role != "owner" or inbound.action is not None or inbound.attachments:
        return False
    text = (inbound.text or "").strip()
    if not text or text.startswith("/") or is_noise_text(text):
        return False
    if (
        is_greeting(text)
        or is_summary_query(text)
        or is_full_list_query(text)
        or parse_overdue_query(text) is not None
    ):
        return False
    if is_campaign_selection_request(text):
        return False
    normalized = text.lower().strip(" .!")
    return normalized not in ("approve", "reject", "cancel", "yes", "no", "haan", "nahi")


async def _process_with_mcp(
    *,
    role: str,
    inbound: InboundMessage,
    adapter: Any,
    settings: Any,
    mcp: Any,
) -> Any:
    llm = SarvamClient(settings)
    max_bytes = settings.import_max_mb * 1024 * 1024
    if role == "owner" and inbound.attachments:
        docs = []
        for doc in inbound.attachments:
            if not isinstance(doc, dict) or not doc.get("file_id"):
                continue
            item = dict(doc)
            size = int(doc.get("file_size") or 0)
            if size and size > max_bytes:
                item["_too_large"] = True
            else:
                try:
                    item["_data"] = await adapter.download_file(doc["file_id"])
                except Exception:  # noqa: BLE001
                    item["_download_error"] = True
            docs.append(item)
        inbound.attachments = docs
    if role == "owner":
        return await handle_owner_message(mcp=mcp, llm=llm, inbound=inbound)
    return await handle_customer_message(mcp=mcp, llm=llm, inbound=inbound)


async def _process_batch(role: str, inbound: InboundMessage, callback_ids: list[str]) -> None:
    settings = get_settings()
    channel = "telegram_owner" if role == "owner" else "telegram_customer"
    adapter = build_telegram_adapters().get(channel)
    if adapter is None:
        return
    try:
        for callback_id in callback_ids:
            await adapter.answer_callback(callback_id)
        ack_message_id: str | None = None
        if _needs_ack(role, inbound) and getattr(adapter, "supports_edit", False):
            try:
                ack_message_id = await adapter.send(
                    OutboundMessage(
                        channel=channel,
                        chat_id=str(inbound.chat_id),
                        kind="text",
                        text="⏳ Checking...",
                    )
                )
            except Exception:  # noqa: BLE001
                ack_message_id = None

        started = time.perf_counter()
        result: Any = None
        timing = None
        mcp_for_turn: Any = None
        try:
            with turn_timing() as timing:
                if _shared_mcp is not None:
                    mcp_for_turn = (
                        _AckMCP(_shared_mcp, str(ack_message_id))
                        if ack_message_id
                        else _shared_mcp
                    )
                    result = await _process_with_mcp(
                        role=role,
                        inbound=inbound,
                        adapter=adapter,
                        settings=settings,
                        mcp=mcp_for_turn,
                    )
                else:
                    async with MCPClient(settings.business_id) as mcp:
                        mcp_for_turn = (
                            _AckMCP(mcp, str(ack_message_id)) if ack_message_id else mcp
                        )
                        result = await _process_with_mcp(
                            role=role,
                            inbound=inbound,
                            adapter=adapter,
                            settings=settings,
                            mcp=mcp_for_turn,
                        )
        except Exception as exc:  # noqa: BLE001
            log_warning(
                "telegram_batch_failed",
                role=role,
                chat_id=inbound.chat_id,
                error_class=type(exc).__name__,
                error_message=str(exc)[:500],
            )
            result = {"ok": False, "error": type(exc).__name__, "used_fast_path": False}
            if (
                ack_message_id
                and getattr(adapter, "supports_edit", False)
                and not getattr(mcp_for_turn, "_edited", False)
            ):
                try:
                    await adapter.send(
                        OutboundMessage(
                            channel=channel,
                            chat_id=str(inbound.chat_id),
                            kind="text",
                            text="Kuch galat ho gaya. Kripya dobara try karein.",
                            edit_message_id=str(ack_message_id),
                        )
                    )
                except Exception:  # noqa: BLE001
                    pass
        if role == "owner":
            result_dict = result if isinstance(result, dict) else {}
            raw = inbound.raw or {}
            record_owner_turn(
                update_id=raw.get("update_id"),
                chat_id=inbound.chat_id,
                tool_calls=len(result_dict.get("tool_calls") or []),
                used_fast_path=bool(result_dict.get("used_fast_path", True)),
                mcp_ms=timing.mcp_ms if timing else 0.0,
                llm_ms=timing.llm_ms if timing else 0.0,
                db_ms=timing.db_ms if timing else 0.0,
                turn_ms=(time.perf_counter() - started) * 1000,
            )
    finally:
        await adapter.close()


async def _accept_update(role: str, request: Request) -> dict:
    settings = get_settings()
    if not _secret_ok(request, settings.telegram_webhook_secret):
        return {"ok": False, "error": "invalid secret"}
    update = await request.json()
    if not await _claim_update(role, update):
        return {"ok": True}
    channel = "telegram_owner" if role == "owner" else "telegram_customer"
    adapter = build_telegram_adapters().get(channel)
    if adapter is None:
        return {"ok": True}
    inbound = adapter.parse_update(update)
    try:
        enqueue_inbound(
            role=role,
            inbound=inbound,
            callback_id=_callback_id(update),
            processor=_process_batch,
        )
    except Exception as exc:  # noqa: BLE001
        log_event(
            "telegram_enqueue_failed",
            role=role,
            error_class=type(exc).__name__,
        )
    return {"ok": True}


@router.post("/webhooks/telegram/owner")
async def telegram_owner_webhook(request: Request) -> dict:
    return await _accept_update("owner", request)


@router.post("/webhooks/telegram/customer")
async def telegram_customer_webhook(request: Request) -> dict:
    return await _accept_update("customer", request)

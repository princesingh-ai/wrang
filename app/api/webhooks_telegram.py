"""Telegram webhook endpoints for owner and customer bots."""

import hmac
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy.exc import IntegrityError

from app.channels.base import InboundMessage
from app.channels.telegram_adapter import build_telegram_adapters
from app.config import get_settings
from app.core.customer_handler import handle_customer_message
from app.core.owner_orchestrator import handle_owner_message
from app.core.telegram_queue import enqueue_inbound
from app.llm.sarvam import SarvamClient
from app.mcp_client import MCPClient
from app.models import TelegramUpdate
from app.models.db import session_scope
from app.obs.logging import log_event

router = APIRouter()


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
    try:
        async with session_scope() as s:
            s.add(
                TelegramUpdate(
                    business_id=get_settings().business_id,
                    role=role,
                    update_id=update_id,
                    callback_id=callback_id,
                )
            )
        return True
    except IntegrityError:
        log_event(
            "telegram_update_duplicate",
            role=role,
            update_id=update_id,
            callback_id=callback_id,
        )
        return False


async def _process_batch(role: str, inbound: InboundMessage, callback_ids: list[str]) -> None:
    settings = get_settings()
    channel = "telegram_owner" if role == "owner" else "telegram_customer"
    adapter = build_telegram_adapters().get(channel)
    if adapter is None:
        return
    try:
        for callback_id in callback_ids:
            await adapter.answer_callback(callback_id)
        llm = SarvamClient(settings)
        max_bytes = settings.import_max_mb * 1024 * 1024
        async with MCPClient(settings.business_id) as mcp:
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
                await handle_owner_message(mcp=mcp, llm=llm, inbound=inbound)
            else:
                await handle_customer_message(mcp=mcp, llm=llm, inbound=inbound)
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
    enqueue_inbound(
        role=role,
        inbound=inbound,
        callback_id=_callback_id(update),
        processor=_process_batch,
    )
    return {"ok": True}


@router.post("/webhooks/telegram/owner")
async def telegram_owner_webhook(request: Request) -> dict:
    return await _accept_update("owner", request)


@router.post("/webhooks/telegram/customer")
async def telegram_customer_webhook(request: Request) -> dict:
    return await _accept_update("customer", request)

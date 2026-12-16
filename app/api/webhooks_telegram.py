"""Telegram webhook endpoints for owner and customer bots."""

import hmac
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request

from app.channels.telegram_adapter import build_telegram_adapters
from app.config import get_settings
from app.core.customer_handler import handle_customer_message
from app.core.owner_orchestrator import handle_owner_message
from app.llm.sarvam import SarvamClient
from app.mcp_client import MCPClient
from app.models.db import session_scope
from app.services.ledger_import import import_bytes

router = APIRouter()


def _secret_ok(request: Request, expected: str) -> bool:
    got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    return bool(expected) and hmac.compare_digest(got, expected)


async def _dispatch(role: str, update: dict[str, Any]) -> None:
    settings = get_settings()
    adapters = build_telegram_adapters()
    channel = "telegram_owner" if role == "owner" else "telegram_customer"
    adapter = adapters.get(channel)
    if adapter is None:
        return
    llm = SarvamClient(settings)
    async with MCPClient(settings.business_id) as mcp:

        async def on_inbound(inbound) -> None:
            if role == "owner" and inbound.attachments:
                doc = inbound.attachments[0]
                if isinstance(doc, dict) and doc.get("file_id"):
                    data = await adapter.download_file(doc["file_id"])
                    async with session_scope() as s:
                        summary = await import_bytes(
                            s, settings.business_id, doc.get("file_name", "ledger.csv"), data
                        )
                    text = (
                        f"Ledger import ho gaya: {summary['shops_created']} nayi shops, "
                        f"{summary['invoices_created']} nayi invoices, "
                        f"{summary['skipped']} skipped."
                    )
                    await mcp.call(
                        "messaging",
                        "send_outbound",
                        {"chat_id": inbound.chat_id, "kind": "text", "text": text},
                    )
                else:
                    await handle_owner_message(mcp=mcp, llm=llm, inbound=inbound)
            elif role == "owner":
                await handle_owner_message(mcp=mcp, llm=llm, inbound=inbound)
            else:
                await handle_customer_message(mcp=mcp, llm=llm, inbound=inbound)

        await adapter.feed_update(update, on_inbound)
    await adapter.close()


@router.post("/webhooks/telegram/owner")
async def telegram_owner_webhook(request: Request, background: BackgroundTasks) -> dict:
    settings = get_settings()
    if not _secret_ok(request, settings.telegram_webhook_secret):
        return {"ok": False, "error": "invalid secret"}
    update = await request.json()
    if "callback_query" in update:
        adapter = build_telegram_adapters().get("telegram_owner")
        if adapter is not None:
            await adapter.answer_callback(update["callback_query"]["id"])
    background.add_task(_dispatch, "owner", update)
    return {"ok": True}


@router.post("/webhooks/telegram/customer")
async def telegram_customer_webhook(request: Request, background: BackgroundTasks) -> dict:
    settings = get_settings()
    if not _secret_ok(request, settings.telegram_webhook_secret):
        return {"ok": False, "error": "invalid secret"}
    update = await request.json()
    if "callback_query" in update:
        adapter = build_telegram_adapters().get("telegram_customer")
        if adapter is not None:
            await adapter.answer_callback(update["callback_query"]["id"])
    background.add_task(_dispatch, "customer", update)
    return {"ok": True}

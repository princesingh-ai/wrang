"""Drive the customer handler with scripted replies (uses Sarvam if configured)."""

import asyncio
import json

from sqlalchemy import select

from app.channels.base import InboundMessage
from app.config import get_settings
from app.core.customer_handler import handle_customer_message
from app.llm.sarvam import SarvamClient
from app.mcp_client import MCPClient
from app.models import Invoice, Shop
from app.models.db import session_scope

SCRIPT = [
    ("kal tak pay kar dunga", "promise_pay"),
    ("maine payment kar diya hai UTR 555", "paid_claimed"),
    ("bill galat hai", "dispute_invoice"),
]


class ScriptedLLM:
    """Deterministic offline stand-in used when SARVAM_API_KEY is absent."""

    def __init__(self) -> None:
        self.queue: list[str] = []

    def set_intent(self, intent: str) -> None:
        self.queue = [
            json.dumps(
                {
                    "intent": intent,
                    "date": None,
                    "amount": 1000,
                    "percent": None,
                    "invoice_no": None,
                    "note": "scripted",
                }
            ),
            json.dumps(
                {
                    "reply_text": "Aapka message mil gaya. Hum check karke reply karenge.",
                    "escalate": intent in ("dispute_invoice", "dispute_amount", "abusive"),
                    "escalate_reason": intent if intent.startswith("dispute") else None,
                }
            ),
        ]

    async def complete(self, messages, temperature=0.2):
        return self.queue.pop(0) if self.queue else '{"intent":"other"}'


async def main() -> None:
    settings = get_settings()
    use_real = bool(settings.sarvam_api_key)
    async with session_scope() as s:
        shop_id = (
            await s.execute(select(Invoice.shop_id).where(Invoice.status == "open").limit(1))
        ).scalar_one()
        shop = (await s.execute(select(Shop).where(Shop.id == shop_id))).scalar_one()
        chat_id = str(shop.telegram_chat_id)
    async with MCPClient(settings.business_id) as mcp:
        for text, intent in SCRIPT:
            if use_real:
                llm = SarvamClient(settings)
            else:
                llm = ScriptedLLM()
                llm.set_intent(intent)
            res = await handle_customer_message(
                mcp=mcp,
                llm=llm,
                inbound=InboundMessage(
                    channel="telegram_customer",
                    business_id=settings.business_id,
                    chat_id=chat_id,
                    sender_id=chat_id,
                    role="shop",
                    text=text,
                ),
            )
            print(text, "->", res.get("intent"), "|", res.get("reply"))


if __name__ == "__main__":
    asyncio.run(main())

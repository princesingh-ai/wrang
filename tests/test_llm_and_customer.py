import json

from sqlalchemy import select

from app.channels.base import InboundMessage
from app.core.customer_handler import handle_customer_message
from app.llm.orchestrator_loop import run_owner_loop
from app.llm.prompts import (
    P1_OWNER_PROMPT,
    P1_PROMPT_VERSION,
    P2_CLASSIFIER_PROMPT,
    P2_PROMPT_VERSION,
    P3_DRAFTER_PROMPT,
    P3_PROMPT_VERSION,
    P4_CAMPAIGN_PROMPT,
    P4_PROMPT_VERSION,
    P5_FALLBACK_PROMPT,
    P5_PROMPT_VERSION,
)
from app.llm.sarvam import parse_json
from app.models import Interaction, Invoice, PaymentClaim, Shop
from app.models.db import session_scope


def test_restored_prompts_and_versions():
    assert P1_PROMPT_VERSION == "v1.1"
    assert {
        P2_PROMPT_VERSION,
        P3_PROMPT_VERSION,
        P4_PROMPT_VERSION,
        P5_PROMPT_VERSION,
    } == {"v1.0"}
    assert "Collection Operator" in P1_OWNER_PROMPT
    assert "get_unverified_claims" in P1_OWNER_PROMPT
    assert "get_pending_campaigns" in P1_OWNER_PROMPT
    assert "mark_paid{" not in P1_OWNER_PROMPT
    assert "cmp_EXAMPLE" in P1_OWNER_PROMPT and "cmp_7" in P1_OWNER_PROMPT
    assert '"campaign_id":"cmp_7"' not in P1_OWNER_PROMPT
    assert "promise_date" in P2_CLASSIFIER_PROMPT
    assert "UPI link" in P3_DRAFTER_PROMPT
    assert "WhatsApp utility-template style" in P4_CAMPAIGN_PROMPT
    assert "campaign_approve" in P5_FALLBACK_PROMPT


def test_parse_json_handles_fences_and_prose():
    assert parse_json('```json\n{"a":1}\n```') == {"a": 1}
    assert parse_json('Here you go: {"a":2} done') == {"a": 2}
    assert parse_json("not json") is None


async def test_double_malformed_falls_back_to_p5():
    class FakeLLM:
        def __init__(self):
            self.outputs = ["nope", "still nope", '{"intent":"business_summary"}']
            self.i = 0

        async def complete(self, messages, temperature=0.2, **kwargs):
            out = self.outputs[min(self.i, len(self.outputs) - 1)]
            self.i += 1
            return out

    class FakeMCP:
        async def call(self, server, tool, args):
            return {
                "ok": True,
                "total_outstanding": 100,
                "count": 2,
                "recovered_this_month": 10,
            }

    res = await run_owner_loop(
        llm=FakeLLM(),
        mcp=FakeMCP(),
        business_id="biz_demo",
        business_name="Sharma Wholesale",
        owner_text="summary",
    )
    assert res.fallback_used is True
    assert "100" in res.message
    assert all(
        m["prompt_version"] == ("v1.1" if m["prompt"] == "P1" else "v1.0")
        for m in res.meta
        if "prompt" in m
    )


class QueueLLM:
    def __init__(self, outputs):
        self.outputs = list(outputs)

    async def complete(self, messages, temperature=0.2, **kwargs):
        return self.outputs.pop(0)


async def test_paid_claim_never_settles_and_sanitizes_brand(mcp_client):
    async with mcp_client() as mcp:
        async with session_scope() as s:
            inv = (
                await s.execute(
                    select(Invoice)
                    .where(Invoice.status == "open")
                    .order_by(Invoice.due_date.asc())
                    .limit(1)
                )
            ).scalar_one()
            shop = (await s.execute(select(Shop).where(Shop.id == inv.shop_id))).scalar_one()
            shop.telegram_chat_id = 7000000002
            await s.flush()
            inv_id = inv.id
            chat_id = str(shop.telegram_chat_id)
            inv_no = inv.invoice_no
            amount = inv.amount_paise // 100

        llm = QueueLLM(
            [
                json.dumps(
                    {
                        "intent": "paid_claimed",
                        "date": None,
                        "amount": amount,
                        "percent": None,
                        "invoice_no": inv_no,
                        "note": "UTR999",
                    }
                ),
                json.dumps(
                    {
                        "reply_text": "Payment claim mil gaya. Wrang verify karega.",
                        "escalate": False,
                        "escalate_reason": None,
                    }
                ),
            ]
        )
        res = await handle_customer_message(
            mcp=mcp,
            llm=llm,
            inbound=InboundMessage(
                channel="telegram_customer",
                business_id="biz_demo",
                chat_id=chat_id,
                sender_id=chat_id,
                role="shop",
                text="maine paisa pay kar diya UTR999",
            ),
        )
        assert res["intent"] == "paid_claimed"
        assert res["facts"]["claim_recorded"] is True
        assert "Wrang" not in res["reply"]
        assert "Sharma Wholesale" in res["reply"]
        async with session_scope() as s:
            inv_row = (await s.execute(select(Invoice).where(Invoice.id == inv_id))).scalar_one()
            claims = (await s.execute(select(PaymentClaim))).scalars().all()
            outbound = (
                await s.execute(
                    select(Interaction).where(Interaction.direction == "outbound")
                )
            ).scalars().one()
        assert inv_row.status != "paid"
        assert len(claims) == 1 and claims[0].status == "open"
        assert outbound.meta_json["p2"][0]["prompt_version"] == "v1.0"
        assert outbound.meta_json["p3"][0]["prompt_version"] == "v1.0"
        assert outbound.meta_json["p2"][0]["raw"]
        assert outbound.meta_json["p3"][0]["raw"]


async def test_dispute_pauses_shop_and_escalates(mcp_client):
    async with mcp_client() as mcp:
        async with session_scope() as s:
            inv = (
                await s.execute(select(Invoice).where(Invoice.status == "open").limit(1))
            ).scalar_one()
            shop = (await s.execute(select(Shop).where(Shop.id == inv.shop_id))).scalar_one()
            shop.telegram_chat_id = 7000000003
            await s.flush()
            chat_id = str(shop.telegram_chat_id)
            inv_no = inv.invoice_no
            shop_id = shop.id
            inv_id = inv.id
        llm = QueueLLM(
            [
                json.dumps(
                    {
                        "intent": "dispute_invoice",
                        "date": None,
                        "amount": None,
                        "percent": None,
                        "invoice_no": inv_no,
                        "note": "galat bill",
                    }
                ),
                json.dumps(
                    {
                        "reply_text": "Ji, hum check karke batayenge.",
                        "escalate": True,
                        "escalate_reason": "dispute",
                    }
                ),
            ]
        )
        res = await handle_customer_message(
            mcp=mcp,
            llm=llm,
            inbound=InboundMessage(
                channel="telegram_customer",
                business_id="biz_demo",
                chat_id=chat_id,
                sender_id=chat_id,
                role="shop",
                text="bill galat hai",
            ),
        )
        assert res["intent"] == "dispute_invoice"
        assert res["escalate"] is True
        async with session_scope() as s:
            shop_row = (await s.execute(select(Shop).where(Shop.id == shop_id))).scalar_one()
            inv_row = (await s.execute(select(Invoice).where(Invoice.id == inv_id))).scalar_one()
        assert shop_row.collection_paused is True
        assert inv_row.status == "disputed"

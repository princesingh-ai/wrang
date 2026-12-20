from datetime import timedelta

from app.channels.base import InboundMessage
from app.core.intents import guard_owner_tool_call, is_greeting
from app.core.owner_orchestrator import _approve_and_send, handle_owner_message
from app.llm.orchestrator_loop import run_owner_loop
from app.models import Campaign
from app.models.base import utcnow
from app.models.db import session_scope


class RecordingMCP:
    def __init__(self, result=None):
        self.calls: list[tuple[str, str, dict]] = []
        self.result = result or {"ok": True}

    async def call(self, server, tool, args):
        self.calls.append((server, tool, args or {}))
        return self.result


class QueueLLM:
    def __init__(self, outputs):
        self.outputs = list(outputs)

    async def complete(self, messages, temperature=0.2, **kwargs):
        return self.outputs.pop(0)


class NoLLM:
    async def complete(self, *args, **kwargs):
        raise AssertionError("LLM must not be called for greetings")


def test_greeting_detection_and_guard_are_narrow():
    assert is_greeting("Hi")
    assert is_greeting("Hello ji!")
    assert is_greeting("Namaste")
    assert not is_greeting("Hi, kitna outstanding hai?")
    assert guard_owner_tool_call(
        "Kitne logo ka payment baki hai?", "campaigns", "draft_campaign", {"shop_ids": ["x"]}
    ) == ("ledger", "get_outstanding", {})
    assert guard_owner_tool_call(
        "Mera business summary batao", "campaigns", "draft_campaign", {}
    ) == ("ledger", "get_business_summary", {})
    assert guard_owner_tool_call(
        "Ramesh Pharma ko plain reminder draft karo",
        "campaigns",
        "draft_campaign",
        {"shop_ids": ["x"]},
    ) == ("campaigns", "draft_campaign", {"shop_ids": ["x"]})
    assert guard_owner_tool_call(
        "2 lakh ke liye kitne shops ko discount bhejna hai, draft banao",
        "campaigns",
        "draft_campaign",
        {"shop_ids": ["x"]},
    ) == ("campaigns", "draft_campaign", {"shop_ids": ["x"]})
    assert guard_owner_tool_call(
        "Kitne pending hain? campaign banao",
        "campaigns",
        "draft_campaign",
        {"shop_ids": ["x"]},
    ) == ("campaigns", "draft_campaign", {"shop_ids": ["x"]})
    assert guard_owner_tool_call(
        "Hi, kitne pending hai?",
        "campaigns",
        "draft_campaign",
        {},
    ) == ("ledger", "get_outstanding", {})
    assert is_greeting("Hi") and not is_greeting("Hi, kitne pending hai?")


async def test_summary_query_never_calls_draft_campaign():
    llm = QueueLLM(
        [
            '{"type":"tool_call","tool":"draft_campaign",'
            '"args":{"shop_ids":["sh_001"],"terms":{"type":"plain"}}}',
            '{"type":"final","message":"Total pending bataya."}',
        ]
    )
    mcp = RecordingMCP({"ok": True, "total": 100, "count": 2})
    res = await run_owner_loop(
        llm=llm,
        mcp=mcp,
        business_id="biz_demo",
        business_name="Sharma Wholesale",
        owner_text="Kitne logo ka payment baki hai?",
    )
    assert res.tool_calls[0]["tool"] == "get_outstanding"
    assert mcp.calls == [("ledger", "get_outstanding", {})]


async def test_explicit_reminder_draft_is_allowed():
    llm = QueueLLM(
        [
            '{"type":"tool_call","tool":"draft_campaign",'
            '"args":{"shop_ids":["sh_001"],"terms":{"type":"plain"}}}',
            '{"type":"final","message":"Draft ready."}',
        ]
    )
    mcp = RecordingMCP({"ok": True, "campaign_id": "cmp1"})
    res = await run_owner_loop(
        llm=llm,
        mcp=mcp,
        business_id="biz_demo",
        business_name="Sharma Wholesale",
        owner_text="Ramesh Pharma ko plain reminder draft karo",
    )
    assert res.tool_calls[0]["tool"] == "draft_campaign"
    assert mcp.calls[0][:2] == ("campaigns", "draft_campaign")


async def test_explicit_draft_intent_with_count_keyword_is_allowed():
    llm = QueueLLM(
        [
            '{"type":"tool_call","tool":"draft_campaign",'
            '"args":{"shop_ids":["sh_001"],"terms":{"type":"discount","discount_pct":5}}}',
            '{"type":"final","message":"Draft ready."}',
        ]
    )
    mcp = RecordingMCP({"ok": True, "campaign_id": "cmp2"})
    res = await run_owner_loop(
        llm=llm,
        mcp=mcp,
        business_id="biz_demo",
        business_name="Sharma Wholesale",
        owner_text="2 lakh ke liye kitne shops ko discount bhejna hai, draft banao",
    )
    assert res.tool_calls[0]["tool"] == "draft_campaign"
    assert mcp.calls[0][:2] == ("campaigns", "draft_campaign")


async def test_hi_with_pending_question_still_answers_query():
    llm = QueueLLM(
        [
            '{"type":"tool_call","tool":"draft_campaign","args":{}}',
            '{"type":"final","message":"2 invoices pending hain."}',
        ]
    )
    mcp = RecordingMCP({"ok": True, "total": 200, "count": 2})
    res = await run_owner_loop(
        llm=llm,
        mcp=mcp,
        business_id="biz_demo",
        business_name="Sharma Wholesale",
        owner_text="Hi, kitne pending hai?",
    )
    assert res.tool_calls[0]["tool"] == "get_outstanding"
    assert mcp.calls == [("ledger", "get_outstanding", {})]
    assert res.fallback_used is False


async def test_owner_greeting_returns_short_reply_without_tools(db_env):
    mcp = RecordingMCP()
    res = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="Hi",
        ),
    )
    assert res["ok"] is True
    assert res["tool_calls"] == []
    assert res["fallback_used"] is False
    assert "Namaste" in res["reply"] and len(res["reply"]) < 120
    assert "data load" not in res["reply"].lower()
    assert [tool for _, tool, _ in mcp.calls] == ["send_outbound"]
    assert mcp.calls[0][2]["channel"] == "telegram_owner"


async def test_combined_terms_reach_owner_llm_in_order(db_env):
    seen: list[str] = []

    class OneShotLLM:
        async def complete(self, messages, **kwargs):
            seen.append(messages[-1]["content"])
            return '{"type":"final","message":"Draft terms mil gaye."}'

    mcp = RecordingMCP()
    res = await handle_owner_message(
        mcp=mcp,
        llm=OneShotLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="Early payment 2% off\n3 din mai",
        ),
    )
    assert res["ok"] is True
    assert seen == ["Early payment 2% off\n3 din mai"]


async def test_data_load_error_only_on_backend_failure():
    class FailingLLM:
        async def complete(self, *args, **kwargs):
            raise RuntimeError("sarvam unreachable")

    mcp = RecordingMCP()
    res = await run_owner_loop(
        llm=FailingLLM(),
        mcp=mcp,
        business_id="biz_demo",
        business_name="Sharma Wholesale",
        owner_text="Kitne pending hain?",
    )
    assert "Abhi data load nahi ho paya" in res.message
    assert res.tool_calls == []


async def test_approve_and_send_partial_reply_guides_linking(db_env):
    async with session_scope() as s:
        campaign = Campaign(
            business_id="biz_demo",
            agent="collections",
            status="pending_approval",
            target_amount_paise=42000,
            expires_at=utcnow() + timedelta(minutes=60),
        )
        s.add(campaign)
        await s.flush()
        cid = campaign.id

    class PartialMCP(RecordingMCP):
        async def call(self, server, tool, args):
            self.calls.append((server, tool, args or {}))
            if server == "campaigns" and tool == "send_campaign":
                return {
                    "ok": True,
                    "sent_count": 1,
                    "failed": 2,
                    "sent_shops": ["Sharma Traders"],
                    "failed_shops": [
                        {
                            "shop_id": "sh_2",
                            "name": "Gupta Electricals",
                            "reason": "telegram_not_linked",
                        },
                        {
                            "shop_id": "sh_3",
                            "name": "Balaji Hardware",
                            "reason": "delivery_failed",
                        },
                    ],
                }
            return {"ok": True}

    mcp = PartialMCP()
    res = await _approve_and_send(mcp, "biz_demo", "12345", "12345", cid, via="button")
    assert res["ok"] is True
    reply = res["reply"]
    assert "❌ 1 sent, 1 not linked to Telegram." in reply
    assert "Unlinked: Gupta Electricals" in reply
    assert "/link Gupta Electricals (ya har shop ka /link)." in reply
    assert "/link Balaji Hardware" not in reply
    assert "Delivery failed: Balaji Hardware." in reply
    sent = [args for _, tool, args in mcp.calls if tool == "send_outbound"]
    assert sent and sent[-1]["text"] == reply
    assert sent[-1]["channel"] == "telegram_owner"

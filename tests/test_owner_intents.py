from app.channels.base import InboundMessage
from app.core.intents import guard_owner_tool_call, is_greeting
from app.core.owner_orchestrator import handle_owner_message
from app.llm.orchestrator_loop import run_owner_loop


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
    assert [tool for _, tool, _ in mcp.calls] == ["send_outbound"]

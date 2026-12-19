from pathlib import Path

from app.llm.campaign_drafter import draft_with_p4
from app.llm.orchestrator_loop import run_owner_loop
from app.mcp_client import ALLOWED_TOOLS

ROOT = Path(__file__).resolve().parent.parent


def test_aiogram_only_imported_inside_channels():
    offenders = []
    for base in ("app", "mcp_servers"):
        for path in (ROOT / base).rglob("*.py"):
            if "channels" in path.parts:
                continue
            text = path.read_text()
            if "import aiogram" in text or "from aiogram" in text:
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_no_mark_paid_tool_exists():
    for tools in ALLOWED_TOOLS.values():
        assert "mark_paid" not in tools


async def test_p4_mismatched_llm_math_is_rejected():
    class FakeLLM:
        async def complete(self, messages, temperature=0.2, **kwargs):
            return '{"message":"Pay now","math":{"original":45000,"discount":1,"payable":44999}}'

    msg, meta = await draft_with_p4(
        FakeLLM(),
        business_name="Sharma Wholesale",
        shop_name="Sharma Traders",
        language_pref="hinglish",
        invoice_nos=["INV-1"],
        original_paise=4500000,
        discount_paise=225000,
        payable_paise=4275000,
        deadline_days=5,
        link="https://rzp.io/l/x",
    )
    assert meta.get("fallback") is True
    assert meta.get("prompt_version") == "v1.0"
    assert "42750" in msg


async def test_orchestrator_refuses_tool_calls_beyond_four():
    class FakeLLM:
        def __init__(self):
            self.n = 0

        async def complete(self, messages, temperature=0.2, **kwargs):
            self.n += 1
            if self.n <= 5:
                return '{"type":"tool_call","tool":"get_outstanding","args":{}}'
            return '{"type":"final","message":"done"}'

    class FakeMCP:
        async def call(self, server, tool, args):
            return {"ok": True, "total": 1, "count": 1}

    res = await run_owner_loop(
        llm=FakeLLM(),
        mcp=FakeMCP(),
        business_id="biz_demo",
        business_name="Sharma Wholesale",
        owner_text="outstanding",
    )
    assert len(res.tool_calls) == 4

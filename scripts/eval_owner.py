"""Eval harness: 20 owner utterances -> expected MCP tool calls."""

import asyncio
import sys

from app.config import get_settings
from app.llm.orchestrator_loop import run_owner_loop
from app.llm.sarvam import SarvamClient
from app.mcp_client import MCPClient

CASES: list[dict] = [
    {
        "utterance": "Kitna paisa outstanding hai?",
        "tool": "get_outstanding",
        "args": {},
        "any_of": [
            {"tool": "get_outstanding", "args": {}},
            {"tool": "get_business_summary", "args": {}},
        ],
    },
    {
        "utterance": "Total outstanding aur is mahine ka recovery batao",
        "tool": "get_business_summary",
        "args": {},
    },
    {
        "utterance": "Sharma Traders ka hisaab dikhao",
        "tool": "find_shop",
        "args": {},
    },
    {
        "utterance": "Gupta Electricals ka trust score kya hai?",
        "tool": "get_shop_score",
        "args": {},
    },
    {
        "utterance": "60 din se zyada purane overdue invoices dikhao",
        "tool": "get_outstanding",
        "args": {"min_days_overdue": 60},
    },
    {"utterance": "Balaji Hardware ke pending invoices", "tool": "get_outstanding", "args": {}},
    {
        "utterance": "50 hazar target ke liye campaign plan karo",
        "tool": "plan_collection_campaign",
        "args": {"target_amount": 50000},
    },
    {
        "utterance": "Sirf reliable shops ko target karke 1 lakh ka plan banao",
        "tool": "plan_collection_campaign",
        "args": {"target_amount": 100000},
    },
    {
        "utterance": "Ramesh Pharma ko plain reminder draft karo",
        "tool": "draft_campaign",
        "args": {"terms": {"type": "plain"}},
    },
    {
        "utterance": "Verma Traders ko 5% discount ke saath 7 din ka reminder draft karo",
        "tool": "draft_campaign",
        "args": {"terms": {"discount_pct": 5}},
    },
    {
        "utterance": "Approve karo",
        "tool": "get_pending_campaigns",
        "args": {},
        "any_of": [
            {"tool": "get_pending_campaigns", "args": {}},
            {"tool": "send_campaign", "args": {}, "require_nonempty": ["campaign_id"]},
        ],
        "accept_clarify": True,
    },
    {"utterance": "Campaign ka status batao", "tool": "get_campaign_status", "args": {}},
    {
        "utterance": "Kaun kaun payment claim kar raha hai?",
        "tool": "get_unverified_claims",
        "args": {},
    },
    {
        "utterance": "Invoice ka payment status check karo",
        "tool": "get_payment_status",
        "args": {},
        "accept_clarify": True,
    },
    {"utterance": "Mera business summary batao", "tool": "get_business_summary", "args": {}},
    {
        "utterance": "Sood Enterprises ke kitne invoices pending hain?",
        "tool": "get_outstanding",
        "args": {},
    },
    {
        "utterance": "20 hazar recover karna hai, kise poochhein?",
        "tool": "plan_collection_campaign",
        "args": {"target_amount": 20000},
    },
    {"utterance": "Mehra Store ka score aur label", "tool": "get_shop_score", "args": {}},
    {
        "utterance": "Arora Traders ko discount offer bhejne ka draft banao",
        "tool": "draft_campaign",
        "args": {},
        "accept_clarify": True,
    },
    {"utterance": "Is mahine kitna wasool hua?", "tool": "get_business_summary", "args": {}},
]


def _args_match(actual: dict, expected: dict) -> bool:
    for key, value in expected.items():
        if isinstance(value, dict):
            if not _args_match(actual.get(key) or {}, value):
                return False
        elif key not in actual or actual[key] != value:
            return False
    return True


def _tool_matches(
    call: dict, tool: str, args: dict, require_nonempty: list[str] | None = None
) -> bool:
    if str(call.get("tool", "")).split(".")[-1] != tool:
        return False
    if not _args_match(call.get("args") or {}, args):
        return False
    actual = call.get("args") or {}
    return all(bool(actual.get(key)) for key in (require_nonempty or []))


def _clarifying(res) -> bool:
    if "?" not in (res.message or ""):
        return False
    lookups = {"find_shop", "get_pending_campaigns"}
    return all(
        str(tc.get("tool", "")).split(".")[-1] in lookups for tc in res.tool_calls
    )


def _case_passed(case: dict, res) -> bool:
    specs = case["any_of"] if "any_of" in case else [case]
    for spec in specs:
        if any(
            _tool_matches(
                tc, spec["tool"], spec.get("args") or {}, spec.get("require_nonempty")
            )
            for tc in res.tool_calls
        ):
            return True
    return bool(case.get("accept_clarify")) and _clarifying(res)


async def main() -> int:
    settings = get_settings()
    if not settings.sarvam_api_key:
        print("SARVAM_API_KEY not set — skipping live owner eval (20 cases loaded).")
        return 0
    llm = SarvamClient(settings)
    passed = 0
    async with MCPClient(settings.business_id) as mcp:
        for i, case in enumerate(CASES, start=1):
            res = await run_owner_loop(
                llm=llm,
                mcp=mcp,
                business_id=settings.business_id,
                business_name=settings.business_name,
                owner_text=case["utterance"],
            )
            ok = _case_passed(case, res)
            passed += ok
            expected = case.get("tool") or case["any_of"][0]["tool"]
            print(f"{i:02d} {'PASS' if ok else 'FAIL'} {case['utterance']!r} -> {expected}")
    print(f"\n{passed}/{len(CASES)} passed")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

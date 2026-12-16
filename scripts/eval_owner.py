"""Eval harness: 20 owner utterances -> expected MCP tool calls."""

import asyncio
import sys

from app.config import get_settings
from app.llm.orchestrator_loop import run_owner_loop
from app.llm.sarvam import SarvamClient
from app.mcp_client import MCPClient

CASES: list[dict] = [
    {"utterance": "Kitna paisa outstanding hai?", "tool": "get_outstanding", "args": {}},
    {
        "utterance": "Total outstanding aur is mahine ka recovery batao",
        "tool": "get_business_summary",
        "args": {},
    },
    {
        "utterance": "Sharma Traders ka hisaab dikhao",
        "tool": "find_shop",
        "args": {"query": "Sharma"},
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
    {"utterance": "Approve karo", "tool": "draft_campaign", "args": {}},
    {"utterance": "Campaign ka status batao", "tool": "get_campaign_status", "args": {}},
    {
        "utterance": "Kaun kaun payment claim kar raha hai?",
        "tool": "get_unverified_claims",
        "args": {},
    },
    {"utterance": "Invoice ka payment status check karo", "tool": "get_payment_status", "args": {}},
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
            ok = any(
                str(tc.get("tool", "")).split(".")[-1] == case["tool"]
                and _args_match(tc.get("args") or {}, case["args"])
                for tc in res.tool_calls
            )
            passed += ok
            print(f"{i:02d} {'PASS' if ok else 'FAIL'} {case['utterance']!r} -> {case['tool']}")
    print(f"\n{passed}/{len(CASES)} passed")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

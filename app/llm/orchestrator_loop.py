"""Bounded owner orchestrator loop: max 4 MCP tool calls, P5 fallback on double bad JSON."""

import json
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.intents import guard_owner_tool_call
from app.llm.prompts import (
    P1_OWNER_PROMPT,
    P1_PROMPT_VERSION,
    P5_FALLBACK_PROMPT,
    P5_PROMPT_VERSION,
    render,
)
from app.llm.sarvam import parse_json
from app.mcp_client import ALLOWED_TOOLS, TOOL_CATALOG
from app.models.base import utcnow
from app.obs.logging import log_warning

IST = timezone(timedelta(hours=5, minutes=30))
MAX_TOOL_CALLS = 4


def today_ist() -> str:
    return datetime.now(IST).date().isoformat()


@dataclass
class LoopResult:
    message: str
    tool_calls: list[dict] = field(default_factory=list)
    fallback_used: bool = False
    meta: list[dict] = field(default_factory=list)


def resolve_tool(name: str) -> tuple[str, str] | None:
    raw = (name or "").strip()
    if "." in raw:
        server, tool = raw.split(".", 1)
        if tool in ALLOWED_TOOLS.get(server, set()):
            return server, tool
        return None
    for server, tools in ALLOWED_TOOLS.items():
        if raw in tools:
            return server, raw
    return None


async def run_owner_loop(
    *,
    llm: Any,
    mcp: Any,
    business_id: str,
    business_name: str,
    owner_text: str,
    history: list[dict] | None = None,
    max_tool_calls: int = MAX_TOOL_CALLS,
) -> LoopResult:
    today = today_ist()
    catalog = "\n".join(f"- {line}" for line in TOOL_CATALOG.values())
    system = render(
        P1_OWNER_PROMPT, today=today, business_name=business_name, tool_catalog=catalog
    )
    messages: list[dict] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": owner_text})

    meta: list[dict] = []
    tool_calls: list[dict] = []
    malformed = 0
    finalize_prompted = False

    async def record(prompt_name: str, raw: str, parsed: dict | None, temp: float) -> None:
        meta.append(
            {
                "prompt": prompt_name,
                "prompt_version": P1_PROMPT_VERSION,
                "model": getattr(getattr(llm, "settings", None), "sarvam_model", "unknown"),
                "temperature": temp,
                "raw": raw,
                "parsed": parsed,
                "at": utcnow().isoformat(),
            }
        )

    while True:
        try:
            raw = await llm.complete(
                messages,
                temperature=0.2,
                max_tokens=768,
                prompt_version=P1_PROMPT_VERSION,
            )
        except Exception as exc:  # noqa: BLE001
            log_warning(
                "llm_call_failed",
                prompt="P1",
                prompt_version=P1_PROMPT_VERSION,
                error_class=type(exc).__name__,
                error_message=str(exc)[:500],
                traceback=traceback.format_exc(),
            )
            return LoopResult(
                message="Abhi data load nahi ho paya. Kripya thodi der baad dobara try karein.",
                tool_calls=tool_calls,
                fallback_used=False,
                meta=meta + [{"error": str(exc)}],
            )
        parsed = parse_json(raw)
        valid = isinstance(parsed, dict) and parsed.get("type") in ("tool_call", "final")
        if parsed is not None and parsed.get("type") == "tool_call":
            valid = bool(parsed.get("tool"))
        await record("P1", raw, parsed, 0.2)

        if not valid:
            malformed += 1
            if malformed >= 2:
                return await run_p5_fallback(
                    llm=llm, mcp=mcp, owner_text=owner_text, meta=meta, tool_calls=tool_calls
                )
            messages.append({"role": "assistant", "content": raw})
            messages.append(
                {
                    "role": "user",
                    "content": "Invalid response. Return exactly one valid JSON object.",
                }
            )
            continue
        malformed = 0

        if parsed["type"] == "final":
            return LoopResult(
                message=str(parsed.get("message", "")).strip(),
                tool_calls=tool_calls,
                fallback_used=False,
                meta=meta,
            )

        resolved = resolve_tool(str(parsed.get("tool", "")))
        args = parsed.get("args") if isinstance(parsed.get("args"), dict) else {}
        if len(tool_calls) >= max_tool_calls:
            if finalize_prompted:
                return LoopResult(
                    message=(
                        "Tool limit reach ho gaya. Kripya apna sawal dobara short mein poochein."
                    ),
                    tool_calls=tool_calls,
                    fallback_used=False,
                    meta=meta,
                )
            finalize_prompted = True
            messages.append({"role": "assistant", "content": raw})
            messages.append(
                {
                    "role": "user",
                    "content": "Tool call limit reached. Respond now with "
                    '{"type":"final","message":"..."} using only data already returned.',
                }
            )
            continue

        if resolved is None:
            result: dict = {"ok": False, "error": f"unknown tool: {parsed.get('tool')}"}
            recorded_tool = parsed.get("tool")
        else:
            server, tool = resolved
            guarded = guard_owner_tool_call(owner_text, server, tool, args)
            if guarded != (server, tool, args):
                server, tool, args = guarded
                recorded_tool = tool
                meta[-1]["tool_guard"] = {
                    "from": parsed.get("tool"),
                    "to": tool,
                }
            else:
                recorded_tool = parsed.get("tool")
            result = await mcp.call(server, tool, args)
        tool_calls.append({"tool": recorded_tool, "args": args, "result": result})
        meta[-1]["tool_result"] = result
        messages.append({"role": "assistant", "content": raw})
        messages.append(
            {
                "role": "user",
                "content": "TOOL_RESULT " + json.dumps(result, ensure_ascii=False),
            }
        )


async def run_p5_fallback(
    *,
    llm: Any,
    mcp: Any,
    owner_text: str,
    meta: list[dict],
    tool_calls: list[dict],
) -> LoopResult:
    today = today_ist()
    messages = [
        {"role": "system", "content": render(P5_FALLBACK_PROMPT, today=today)},
        {"role": "user", "content": owner_text},
    ]
    raw = ""
    try:
        raw = await llm.complete(
            messages, temperature=0.0, max_tokens=512, prompt_version=P5_PROMPT_VERSION
        )
    except Exception as exc:  # noqa: BLE001
        log_warning(
            "llm_call_failed",
            prompt="P5",
            prompt_version=P5_PROMPT_VERSION,
            error_class=type(exc).__name__,
            error_message=str(exc)[:500],
            traceback=traceback.format_exc(),
        )
        meta.append(
            {
                "prompt": "P5",
                "prompt_version": P5_PROMPT_VERSION,
                "model": getattr(getattr(llm, "settings", None), "sarvam_model", "unknown"),
                "raw": "",
                "parsed": None,
                "error": str(exc),
            }
        )
        return LoopResult(
            message="Data load nahi ho paya. Kripya dobara try karein.",
            tool_calls=tool_calls,
            fallback_used=True,
            meta=meta,
        )
    parsed = parse_json(raw) or {}
    meta.append(
        {
            "prompt": "P5",
            "prompt_version": P5_PROMPT_VERSION,
            "model": getattr(getattr(llm, "settings", None), "sarvam_model", "unknown"),
            "temperature": 0.0,
            "raw": raw,
            "parsed": parsed,
        }
    )
    message = await _execute_fallback_intent(
        mcp=mcp, parsed=parsed, tool_calls=tool_calls, meta=meta
    )
    return LoopResult(
        message=message,
        tool_calls=tool_calls,
        fallback_used=True,
        meta=meta,
    )


async def _tool(mcp: Any, server: str, tool: str, args: dict, tool_calls: list, meta: list) -> dict:
    result = await mcp.call(server, tool, args)
    tool_calls.append({"tool": f"{server}.{tool}", "args": args, "result": result})
    meta.append({"tool_result": result})
    return result


def _failed(result: dict) -> bool:
    return not result.get("ok")


async def _execute_fallback_intent(*, mcp: Any, parsed: dict, tool_calls: list, meta: list) -> str:
    intent = str(parsed.get("intent") or "unknown")
    shop_name = parsed.get("shop_name")
    if intent in ("list_outstanding", "outstanding"):
        res = await _tool(mcp, "ledger", "get_outstanding", {}, tool_calls, meta)
        if _failed(res):
            return "Data load nahi hua. Kripya dobara try karein."
        return f"Total outstanding Rs.{res['total']} hai, {res['count']} invoices par."
    if intent in ("business_summary", "summary"):
        res = await _tool(mcp, "ledger", "get_business_summary", {}, tool_calls, meta)
        if _failed(res):
            return "Data load nahi hua. Kripya dobara try karein."
        return (
            f"Total outstanding Rs.{res['total_outstanding']} ({res['count']} invoices). "
            f"Is mahine recovered: Rs.{res['recovered_this_month']}."
        )
    if intent == "shop_score":
        if not shop_name:
            return "Kis shop ka score chahiye? Shop ka naam batayein."
        found = await _tool(mcp, "ledger", "find_shop", {"query": shop_name}, tool_calls, meta)
        if _failed(found) or not found.get("matches"):
            return "Woh shop nahi mili. Naam dobara check karein."
        shop = found["matches"][0]
        score = await _tool(
            mcp, "ledger", "get_shop_score", {"shop_id": shop["shop_id"]}, tool_calls, meta
        )
        if _failed(score):
            return "Data load nahi hua. Kripya dobara try karein."
        return f"{shop['name']}: {score['label']}, score {score['score']}."
    if intent == "campaign_plan":
        amount = parsed.get("amount")
        if not amount:
            return "Target amount batayein, phir main plan banata hoon."
        res = await _tool(
            mcp,
            "campaigns",
            "plan_collection_campaign",
            {"target_amount": amount},
            tool_calls,
            meta,
        )
        if _failed(res):
            return "Data load nahi hua. Kripya dobara try karein."
        names = ", ".join(c["name"] for c in res.get("candidates", [])[:5])
        return f"Target Rs.{res['target']}. Top candidates: {names}."
    if intent == "payment_claim":
        res = await _tool(mcp, "payments", "get_unverified_claims", {}, tool_calls, meta)
        if _failed(res):
            return "Data load nahi hua. Kripya dobara try karein."
        return f"{len(res.get('claims', []))} open payment claims hain."
    if intent == "mark_paid":
        return (
            "Payment mark karne ka tool nahi hai; "
            "Razorpay webhook verify hone par hi invoice settle hota hai."
        )
    if intent in ("approve", "campaign_approve"):
        return "Pending campaign approve karne ke liye 'approve' bhejein."
    if intent == "campaign_cancel":
        return "Pending campaign reject karne ke liye Reject button dabayein."
    if intent == "pause_shop":
        return "Shop pause karne ke liye dispute note karein; collections pause ho jayega."
    if intent == "campaign_status":
        return "Campaign ID ke saath status check karein."
    if intent in ("campaign_draft", "campaign_terms"):
        return "Campaign draft karne ke liye target aur shops batayein."
    if intent in ("help", "smalltalk"):
        return "Outstanding, shop score, campaign plan ya payment claims pooch sakte hain."
    return "Samajh nahi aaya. Kripya dobara batayein."

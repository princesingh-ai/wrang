"""Deterministic greeting and owner intent guards (independent of prompt text)."""

import re
from typing import Any

_GREETING_RE = re.compile(
    r"^\s*(?:hi+|hello+|hey+|namaste|namaskar|hola|yo|ram\s+ram|"
    r"good\s+(?:morning|afternoon|evening))(?:\s+(?:ji|there))?\s*[!.?]*\s*$",
    re.IGNORECASE,
)
_DRAFT_COMMAND_RE = re.compile(
    r"\b(?:drafts?|drafting|reminders?|remind\w*|yaad\s+dila\w*|terms?)\b",
    re.IGNORECASE,
)
_CAMPAIGN_RE = re.compile(r"\bcampaigns?\b", re.IGNORECASE)
_TERMS_RE = re.compile(
    r"\b(?:discounts?|offers?|percent|deadlines?|early\s+payment)\b|%",
    re.IGNORECASE,
)
_SUMMARY_RE = re.compile(
    r"\b(?:summary|total|recovery|recovered|recover\w*|wasool|vasool|overview)\b|"
    r"\bis\s+mahine\b",
    re.IGNORECASE,
)
_OUTSTANDING_RE = re.compile(
    r"\b(?:kitne|kitna|kaun\s+kaun|pending|baki|baaki|outstanding|"
    r"kis\s+kis|kaunse|konse|hisaab|hisab)\b",
    re.IGNORECASE,
)
_CLAIM_RE = re.compile(r"\bclaims?\b", re.IGNORECASE)


def is_greeting(text: str) -> bool:
    return bool(_GREETING_RE.match(text or ""))


def _summary_call(text: str) -> tuple[str, str, dict[str, Any]]:
    if _CLAIM_RE.search(text):
        return "payments", "get_unverified_claims", {}
    if _SUMMARY_RE.search(text):
        return "ledger", "get_business_summary", {}
    if _OUTSTANDING_RE.search(text):
        return "ledger", "get_outstanding", {}
    return "ledger", "get_business_summary", {}


def guard_owner_tool_call(
    owner_text: str, server: str, tool: str, args: dict[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    """Block summary/count misroutes to draft_campaign; allow only explicit draft intent."""
    if tool != "draft_campaign":
        return server, tool, args
    text = owner_text or ""
    has_count_summary = bool(_SUMMARY_RE.search(text) or _OUTSTANDING_RE.search(text))
    has_draft_command = bool(_DRAFT_COMMAND_RE.search(text))
    if has_count_summary and not has_draft_command:
        return _summary_call(text)
    if has_draft_command or _CAMPAIGN_RE.search(text) or _TERMS_RE.search(text):
        return server, tool, args
    return _summary_call(text)

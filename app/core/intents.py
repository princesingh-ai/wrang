"""Deterministic greeting and owner intent guards (independent of prompt text)."""

import re
import unicodedata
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
_DRAFT_TERMS_BLOCK_RE = re.compile(
    r"\b(?:drafts?|drafting|reminders?|campaigns?|discounts?|offers?|terms?|percent)\b|%",
    re.IGNORECASE,
)
_SHOP_SPECIFIC_RE = re.compile(
    r"\b\w+\s+(?:ka|ke|ki)\s+(?:hisaab|hisab|pending|outstanding|score|invoice|invoices|details?)\b",
    re.IGNORECASE,
)
_OVERDUE_LIST_RE = re.compile(
    r"^\s*(?:top\s+|largest\s+|oldest\s+)?(?:(\d+)\s+)?overdue"
    r"(?:\s+(?:shops?|list|dikhao|batao|by\s+amount|amount\s+wise|largest|highest))*"
    r"\s*[?.!]*\s*$",
    re.IGNORECASE,
)
_TOP_AMOUNT_RE = re.compile(
    r"^\s*(?:top\s+)?(\d+)\s+(?:by\s+amount|largest|highest\s+amount)"
    r"(?:\s+overdue)?\s*[?.!]*\s*$",
    re.IGNORECASE,
)
_OVERDUE_AMOUNT_RE = re.compile(
    r"\b(?:by\s+amount|amount\s+wise|largest|highest\s+amount|sabse\s+zyada\s+amount)\b",
    re.IGNORECASE,
)
_FULL_LIST_RE = re.compile(
    r"\b(?:kis\s+kis|kaun\s+kaun|kinko|"
    r"full\s+(?:overdue\s+)?list|all\s+pending(?:\s+invoices?)?|"
    r"sab\s+ka\s+baki|sabki\s+(?:baki|list)|sab\s+ke\s+baki)\b",
    re.IGNORECASE,
)
_CAMPAIGN_SELECTION_RE = re.compile(
    r"(?:\b(?:bhejo|bhej\s+do|send(?:\s+kar\s+do)?)\s+"
    r"(?:(?:them|these|those|it|inhe|unhe|sabko|sab\s+ko)\s+)?"
    r"(?:a\s+)?(?:payment\s+requests?|requests?|messages?|msgs?|reminders?)\b)"
    r"|(?:\b(?:payment\s+requests?|requests?|messages?|msgs?|reminders?)\s+"
    r"(?:bhejo|bhej\s+do|send\s+kar\s+do|bhej\s+dein)\b)"
    r"|(?:\b(?:inhe|unhe|inn\s+sabh\w*|in\s+sab\w*)\s+"
    r"(?:se\s+)?(?:paise|paisa|payment)\s+(?:mang\w*|maang\w*)\b)"
    r"|(?:\b(?:inhe|unhe)\s+(?:message|msg|reminder)\s+bhejo\b)",
    re.IGNORECASE,
)
_CAMPAIGN_ACTION_RE = re.compile(
    r"\b(?:draft|reminder|message|msg|bhejo|bhej\s+do|campaign)\b", re.IGNORECASE
)


def is_greeting(text: str) -> bool:
    return bool(_GREETING_RE.match(text or ""))


def is_noise_text(text: str) -> bool:
    """True for pure punctuation/emoji/whitespace messages that deserve no reply."""
    raw = (text or "").strip()
    if not raw:
        return False
    for ch in raw:
        category = unicodedata.category(ch)
        if category[0] in ("P", "S", "Z", "C") or category in ("Mn", "Me", "Cf"):
            continue
        return False
    return True


def is_summary_query(text: str) -> bool:
    raw = (text or "").strip().lower()
    if not raw or is_noise_text(raw) or _DRAFT_TERMS_BLOCK_RE.search(raw):
        return False
    if _SHOP_SPECIFIC_RE.search(raw) or re.search(r"\b(?:score|link|import|template)\b", raw):
        return False
    if re.search(r"\b(?:summary|overview)\b", raw):
        return True
    if re.search(r"\b(?:kitne|kitna|total)\b", raw) and re.search(
        r"\b(?:pending|baki|baaki|outstanding|payments?)\b", raw
    ):
        return True
    return False


def is_full_list_query(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or is_noise_text(raw) or _DRAFT_TERMS_BLOCK_RE.search(raw):
        return False
    if _SHOP_SPECIFIC_RE.search(raw):
        return False
    return bool(_FULL_LIST_RE.search(raw))


def parse_overdue_query(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw or is_noise_text(raw) or _DRAFT_TERMS_BLOCK_RE.search(raw):
        return None
    match = _OVERDUE_LIST_RE.match(raw)
    if match:
        limit = int(match.group(1)) if match.group(1) else 5
        mode = "amount" if _OVERDUE_AMOUNT_RE.search(raw) else "overdue"
        if re.search(r"^\s*(?:largest|highest\s+amount)\b", raw, re.IGNORECASE):
            mode = "amount"
        return {"limit": max(1, min(limit, 50)), "mode": mode}
    amount_match = _TOP_AMOUNT_RE.match(raw)
    if amount_match:
        limit = int(amount_match.group(1))
        return {"limit": max(1, min(limit, 50)), "mode": "amount"}
    return None


def is_campaign_selection_request(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or is_noise_text(raw):
        return False
    return bool(_CAMPAIGN_SELECTION_RE.search(raw))


def parse_draft_overdue_query(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw or is_noise_text(raw):
        return None
    if not re.search(r"\boverdue\b", raw, re.IGNORECASE):
        return None
    if is_campaign_selection_request(raw):
        return None
    terms = parse_quick_terms(raw)
    has_action = bool(_CAMPAIGN_ACTION_RE.search(raw))
    if not has_action and terms is None:
        return None
    cleaned = re.sub(
        r"\b(?:draft|reminder|message|msg|bhejo|bhej\s+do|campaign)\b",
        "",
        raw,
        flags=re.IGNORECASE,
    )
    query = parse_overdue_query(cleaned)
    if query is None:
        match = re.search(r"(?:top\s+)?(\d+)\s+overdue", raw, re.IGNORECASE)
        if not match:
            if not has_action:
                return None
            query = {"limit": 5, "mode": "overdue"}
        else:
            query = {
                "limit": max(1, min(int(match.group(1)), 50)),
                "mode": "amount" if _OVERDUE_AMOUNT_RE.search(raw) else "overdue",
            }
    query["terms"] = terms
    return query


def parse_quick_terms(text: str) -> dict[str, Any] | None:
    from app.core.owner_cards import parse_custom_terms

    return parse_custom_terms(text)


def is_quick_owner_text(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    if is_noise_text(raw) or is_greeting(raw):
        return True
    if raw.startswith("/"):
        return True
    if is_summary_query(raw) or parse_overdue_query(raw) is not None:
        return True
    if is_full_list_query(raw):
        return True
    if parse_draft_overdue_query(raw) is not None:
        return True
    return is_campaign_selection_request(raw)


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
    """Block summary/count misroutes to draft_campaign; explicit draft terms win."""
    if tool != "draft_campaign":
        return server, tool, args
    text = owner_text or ""
    has_campaign_intent = bool(
        _DRAFT_COMMAND_RE.search(text)
        or _CAMPAIGN_RE.search(text)
        or _TERMS_RE.search(text)
    )
    if has_campaign_intent:
        return server, tool, args
    return _summary_call(text)

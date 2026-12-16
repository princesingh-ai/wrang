# ruff: noqa: E501
PROMPT_VERSION = "v1.0"

P5_FALLBACK_PROMPT = """
Classify the owner's Telegram message into exactly one intent:
outstanding | shop_score | campaign_plan | campaign_terms | campaign_approve | campaign_cancel | campaign_status | summary | mark_paid | pause_shop | smalltalk | unclear

Output JSON only:
{"intent":"...","shop_name":"..."|null,"amount":number|null,"percent":number|null,"days":number|null}
"""

"""Shared deterministic overdue ordering used by summary, listings and campaign drafts."""

from __future__ import annotations

from typing import Any


def overdueness_key(item: dict[str, Any], amount_key: str = "outstanding") -> tuple:
    """Default order: days_overdue DESC, amount DESC, shop_name ASC."""
    return (
        -int(item.get("days_overdue") or 0),
        -float(item.get(amount_key) or 0),
        str(item.get("name") or item.get("shop_name") or "").lower(),
    )


def amount_key(item: dict[str, Any], amount_key: str = "outstanding") -> tuple:
    """Amount order: amount DESC, days_overdue DESC, shop_name ASC."""
    return (
        -float(item.get(amount_key) or 0),
        -int(item.get("days_overdue") or 0),
        str(item.get("name") or item.get("shop_name") or "").lower(),
    )


def invoice_key(item: dict[str, Any], mode: str = "overdue") -> tuple:
    if mode == "amount":
        return (
            -float(item.get("amount") or 0),
            -int(item.get("days_overdue") or 0),
            str(item.get("shop_name") or "").lower(),
            str(item.get("invoice_no") or ""),
        )
    return (
        -int(item.get("days_overdue") or 0),
        -float(item.get("amount") or 0),
        str(item.get("shop_name") or "").lower(),
        str(item.get("invoice_no") or ""),
    )


def normalize_sort_mode(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    if raw in ("amount", "amount_desc", "largest", "by_amount", "top_amount"):
        return "amount"
    return "overdue"

"""Deterministic owner-facing cards and inline-button payloads."""

from __future__ import annotations

import re
from typing import Any

from app.channels.base import action_button
from mcp_servers.common.money import format_inr, format_inr_compact


def format_summary_card(summary: dict[str, Any]) -> tuple[str, list[dict]]:
    total = format_inr(summary.get("total_outstanding", 0))
    count = int(summary.get("count") or 0)
    shops = int(summary.get("shop_count") or 0)
    buckets = summary.get("buckets") or {}
    lines = [f"📋 Pending: {total} ({count} invoices, {shops} shops)"]
    lines.append(
        " | ".join(
            [
                f"0–15d: {format_inr(buckets.get('0-15', 0))}",
                f"16–30d: {format_inr(buckets.get('16-30', 0))}",
                f"31–60d: {format_inr(buckets.get('31-60', 0))}",
                f"60+d: {format_inr(buckets.get('60+', 0))}",
            ]
        )
    )
    top = summary.get("top_overdue_shops") or []
    if top:
        top_text = ", ".join(
            f"{item.get('name', '')} {format_inr_compact(item.get('outstanding', 0))} "
            f"({int(item.get('days_overdue') or 0)}d)"
            for item in top
        )
    else:
        top_text = "koi nahi"
    lines.append(f"Top overdue: {top_text}")
    recovered = summary.get("recovered_this_week", summary.get("recovered_this_month", 0))
    lines.append(f"Recovered this week: {format_inr(recovered)}")
    actions = [
        action_button("Top 5 overdue", "top_overdue", "5"),
        action_button("All overdue", "all_overdue", "all"),
        action_button("Full list", "full_list", "all"),
    ]
    return "\n".join(lines), actions


def format_overdue_shop_list(
    shops: list[dict[str, Any]], *, limit: int | None, mode: str = "overdue"
) -> str:
    ordered = list(shops)
    if limit is not None:
        ordered = ordered[:limit]
    if mode == "amount":
        order_text = "amount desc, days overdue desc, shop name"
        title = "Top overdue by amount"
    else:
        order_text = "days overdue desc, amount desc, shop name"
        title = f"Top {limit} overdue" if limit else "All overdue shops"
    lines = [f"{title} — order: {order_text}"]
    if not ordered:
        lines.append("Koi overdue shop nahi hai.")
        return "\n".join(lines)
    for idx, shop in enumerate(ordered, start=1):
        lines.append(
            f"{idx}. {shop.get('name', '')} — {format_inr(shop.get('outstanding', 0))} — "
            f"{int(shop.get('days_overdue') or 0)}d overdue"
        )
    return "\n".join(lines)


def format_overdue_invoice_list(outstanding: dict[str, Any]) -> str:
    items = outstanding.get("items") or []
    lines = ["All pending invoices — order: days overdue desc, amount desc, shop name"]
    if not items:
        lines.append("Koi pending invoice nahi hai.")
        return "\n".join(lines)
    overdue = [item for item in items if int(item.get("days_overdue") or 0) > 0]
    upcoming = [item for item in items if int(item.get("days_overdue") or 0) <= 0]
    idx = 1
    if overdue:
        lines.append(f"Overdue ({len(overdue)})")
        for item in overdue:
            lines.append(
                f"{idx}. {item.get('invoice_no', '')} — {item.get('shop_name', '')} — "
                f"{format_inr(item.get('amount', 0))} — "
                f"{int(item.get('days_overdue') or 0)}d overdue"
            )
            idx += 1
    if upcoming:
        lines.append(f"Due today / upcoming ({len(upcoming)})")
        for item in upcoming:
            lines.append(
                f"{idx}. {item.get('invoice_no', '')} — {item.get('shop_name', '')} — "
                f"{format_inr(item.get('amount', 0))} — due today"
            )
            idx += 1
    return "\n".join(lines)


def format_draft_card(draft_result: dict[str, Any]) -> tuple[str, list[dict]]:
    drafts = draft_result.get("drafts") or []
    terms = draft_result.get("terms") or {}
    deadline = int(terms.get("deadline_days") or 7)
    discount_pct = float(terms.get("discount_pct") or 0)
    total_payable = sum(float((d.get("math") or {}).get("payable") or 0) for d in drafts)
    linked_count = sum(1 for d in drafts if d.get("linked"))
    summary_line = (
        f"{len(drafts)} shops — {format_inr(total_payable)} — deadline {deadline} din — "
        f"{linked_count} linked"
    )
    lines = [f"📋 Campaign draft — {summary_line}"]
    for idx, draft in enumerate(drafts, start=1):
        math = draft.get("math") or {}
        original = float(math.get("original") or 0)
        discount = float(math.get("discount") or 0)
        payable = float(math.get("payable") or original)
        if discount > 0 and discount_pct > 0:
            amount_text = (
                f"{format_inr(original)} - {discount_pct:g}% = {format_inr(payable)}"
            )
        else:
            amount_text = format_inr(payable if discount > 0 else original)
        label = draft.get("label") or draft.get("credibility_label") or "New"
        days = int(draft.get("days_overdue") or 0)
        link_text = "🔗 linked" if draft.get("linked") else "not linked"
        lines.append(
            f"{idx}. {draft.get('name', '')} ({label}) — {amount_text} — "
            f"{days}d overdue — {link_text}"
        )
    cid = str(draft_result.get("campaign_id") or "")
    actions = [
        action_button("Approve", "approve", cid),
        action_button("Edit terms", "edit_terms", cid),
        action_button("Cancel", "reject", cid),
    ]
    return "\n".join(lines), actions


def format_link_commands(unlinked: list[str]) -> str:
    if not unlinked:
        return "Sab shops Telegram par linked hain ✅"
    lines = ["Unlinked shops ke liye /link commands:"]
    lines.extend(f"/link {name}" for name in unlinked)
    return "\n".join(lines)


def format_selection_prompt(total_shops: int, overdue_shops: int) -> tuple[str, list[dict]]:
    text = "Kis shops ko message bhejna hai?"
    actions = [
        action_button("Top 5 overdue", "campaign_select", "top5"),
        action_button(f"All {total_shops}", "campaign_select", "all"),
        action_button(f"Overdue {overdue_shops}", "campaign_select", "overdue"),
        action_button("Cancel", "campaign_cancel", "cancel"),
    ]
    return text, actions


def format_terms_prompt() -> tuple[str, list[dict]]:
    text = "Terms chunein:"
    actions = [
        action_button("Plain request", "campaign_terms", "plain"),
        action_button("2% / 3 din", "campaign_terms", "discount_2_3"),
        action_button("2% / 7 din", "campaign_terms", "discount_2_7"),
        action_button("Custom", "campaign_terms", "custom"),
    ]
    return text, actions


def format_preapproval_warning(
    unlinked_count: int, total: int, campaign_id: str
) -> tuple[str, list[dict]]:
    text = (
        f"⚠️ {unlinked_count}/{total} shops not linked to Telegram. "
        "Approve anyway to save draft?"
    )
    actions = [
        action_button("Approve", "approve_anyway", campaign_id),
        action_button("Cancel", "reject", campaign_id),
        action_button("Show /link commands", "show_links", campaign_id),
    ]
    return text, actions


def format_send_result(send_res: dict[str, Any]) -> str:
    sent = int(send_res.get("sent_count") or 0)
    failed_shops = send_res.get("failed_shops") or []
    unlinked = [
        str(item.get("name") or item.get("shop_id"))
        for item in failed_shops
        if item.get("reason") == "telegram_not_linked"
    ]
    delivery_failed = [
        str(item.get("name") or item.get("shop_id"))
        for item in failed_shops
        if item.get("reason") != "telegram_not_linked"
    ]
    if unlinked:
        header = f"❌ {sent} sent, {len(unlinked)} not linked to Telegram."
    elif delivery_failed:
        header = f"❌ {sent} sent, {len(delivery_failed)} failed."
    else:
        header = f"✅ {sent} sent."
    lines = [header]
    if unlinked:
        lines.append("Unlinked: " + ", ".join(unlinked))
        lines.append(
            f"Link karne ke liye bhejein: /link {unlinked[0]} (ya har shop ka /link)."
        )
    if delivery_failed:
        lines.append("Delivery failed: " + ", ".join(delivery_failed) + ".")
    return "\n".join(lines)


def parse_custom_terms(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip().lower()
    if not raw:
        return None
    if re.search(r"\b(?:plain|no\s+discount|bina\s+discount)\b", raw):
        days_match = re.search(r"(\d+)\s*(?:din|days?)", raw)
        return {
            "type": "plain",
            "discount_pct": 0,
            "deadline_days": int(days_match.group(1)) if days_match else 7,
        }
    pct_match = re.search(r"(\d+(?:\.\d+)?)\s*%", raw)
    if not pct_match:
        pct_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:percent|pratishat)", raw)
    days_match = re.search(r"(\d+)\s*(?:din|days?)", raw)
    if not pct_match:
        return None
    days = int(days_match.group(1)) if days_match else 7
    if days <= 0:
        return None
    return {
        "type": "discount",
        "discount_pct": float(pct_match.group(1)),
        "deadline_days": days,
    }

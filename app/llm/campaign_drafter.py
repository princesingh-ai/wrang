"""P4 campaign message drafting with deterministic fallback and math validation."""

import json
from datetime import date, timedelta
from typing import Any

from app.llm.prompts import P4_CAMPAIGN_PROMPT, P4_PROMPT_VERSION, render
from app.llm.sarvam import parse_json
from mcp_servers.common.money import to_rupees


def format_rupees(paise: int) -> str:
    rupees = to_rupees(paise)
    if isinstance(rupees, int):
        return str(rupees)
    return f"{rupees:.2f}"


def build_message(
    *,
    business_name: str,
    shop_name: str,
    language_pref: str,
    invoice_nos: list[str],
    original_paise: int,
    discount_paise: int,
    payable_paise: int,
    deadline_days: int,
    link: str | None = None,
    today: date | None = None,
) -> str:
    today = today or date.today()
    deadline = (today + timedelta(days=deadline_days)).isoformat()
    invoices = ", ".join(invoice_nos)
    orig = format_rupees(original_paise)
    disc = format_rupees(discount_paise)
    payable = format_rupees(payable_paise)
    link_line = link or "(payment link)"
    if language_pref == "en":
        lines = [
            f"Hello {shop_name},",
            f"{business_name}: invoices {invoices} total Rs.{orig}, due {deadline}.",
        ]
        if discount_paise > 0:
            lines.append(
                f"Pay now: Original Rs.{orig} - Discount Rs.{disc} = Payable Rs.{payable}."
            )
        else:
            lines.append(f"Please pay Rs.{payable} by {deadline}.")
        lines.append(f"Pay here: {link_line}")
        lines.append("Koi sawal ho to reply karein.")
        return "\n".join(lines)
    lines = [
        f"Namaste {shop_name} ji,",
        f"{business_name} se reminder: invoice {invoices} ka total Rs.{orig}, deadline {deadline}.",
    ]
    if discount_paise > 0:
        lines.append(
            f"Aaj pay karein: Original Rs.{orig} - Discount Rs.{disc} = Payable Rs.{payable}."
        )
    else:
        lines.append(f"Kripya Rs.{payable} payment {deadline} tak karein.")
    lines.append(f"Payment link: {link_line}")
    lines.append("Koi sawal ho to reply karein.")
    return "\n".join(lines)


async def draft_with_p4(
    llm: Any,
    *,
    business_name: str,
    shop_name: str,
    language_pref: str,
    invoice_nos: list[str],
    original_paise: int,
    discount_paise: int,
    payable_paise: int,
    deadline_days: int,
    link: str,
    today: date | None = None,
) -> tuple[str, dict]:
    """Call P4, accept only if its math matches tool-computed values; else fallback."""
    today = today or date.today()
    deadline = (today + timedelta(days=deadline_days)).isoformat()
    computed = {
        "original": to_rupees(original_paise),
        "discount": to_rupees(discount_paise),
        "payable": to_rupees(payable_paise),
    }
    fallback_msg = build_message(
        business_name=business_name,
        shop_name=shop_name,
        language_pref=language_pref,
        invoice_nos=invoice_nos,
        original_paise=original_paise,
        discount_paise=discount_paise,
        payable_paise=payable_paise,
        deadline_days=deadline_days,
        link=link,
        today=today,
    )
    payload = {
        "shop_name": shop_name,
        "language_pref": language_pref,
        "invoice_numbers": invoice_nos,
        "original": computed["original"],
        "discount": computed["discount"],
        "payable": computed["payable"],
        "deadline": deadline,
        "payment_link": link,
    }
    messages = [
        {"role": "system", "content": render(P4_CAMPAIGN_PROMPT, business_name=business_name)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    meta: dict = {
        "prompt": "P4",
        "prompt_version": P4_PROMPT_VERSION,
        "model": getattr(getattr(llm, "settings", None), "sarvam_model", "unknown"),
        "temperature": 0.5,
        "computed": computed,
    }
    try:
        raw = await llm.complete(
            messages, temperature=0.5, max_tokens=768, prompt_version=P4_PROMPT_VERSION
        )
    except Exception as exc:  # noqa: BLE001
        meta["error"] = str(exc)
        meta["fallback"] = True
        return fallback_msg, meta
    parsed = parse_json(raw)
    meta["raw"] = raw
    meta["parsed"] = parsed
    if not parsed or not isinstance(parsed.get("message"), str) or not parsed["message"].strip():
        meta["fallback"] = True
        return fallback_msg, meta
    math = parsed.get("math") or {}
    try:
        numbers_ok = all(
            abs(float(math.get(k)) - float(computed[k])) < 0.01
            for k in ("original", "discount", "payable")
        )
    except (TypeError, ValueError):
        numbers_ok = False
    if not numbers_ok:
        meta["fallback"] = True
        meta["rejected"] = "llm math did not match tool math"
        return fallback_msg, meta
    text = parsed["message"].strip()
    if "wrang" in text.lower():
        for variant in ("Wrang", "wrang"):
            text = text.replace(variant, business_name)
    return text, meta

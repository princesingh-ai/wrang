"""Customer (shop) reply handler: P2 classify -> deterministic actions -> P3 reply."""

import json
from typing import Any

from sqlalchemy import select

from app.channels.base import InboundMessage
from app.config import get_settings
from app.core.audit import log_audit
from app.core.intents import is_greeting
from app.core.router import shop_for_chat, warn_owner_shop_overlap
from app.llm.orchestrator_loop import today_ist
from app.llm.prompts import (
    P2_CLASSIFIER_PROMPT,
    P2_PROMPT_VERSION,
    P3_DRAFTER_PROMPT,
    P3_PROMPT_VERSION,
    render,
)
from app.llm.sarvam import parse_json
from app.models import (
    Business,
    Campaign,
    CampaignTarget,
    Interaction,
    Invoice,
    OwnerUser,
    Shop,
)
from app.models.db import session_scope
from app.obs.sentry import set_scope_tags
from app.services.shop_links import normalize_command, redeem_link_token, resolve_shop

VALID_INTENTS = {
    "promise_pay",
    "paid_claimed",
    "dispute_invoice",
    "dispute_amount",
    "partial_pay_offer",
    "question",
    "wrong_person",
    "abusive",
    "other",
}


async def _classify(llm: Any, text: str) -> tuple[dict, list[dict]]:
    meta: list[dict] = []
    messages = [
        {"role": "system", "content": render(P2_CLASSIFIER_PROMPT, today=today_ist())},
        {"role": "user", "content": text},
    ]
    parsed = None
    for attempt in range(2):
        raw = await llm.complete(
            messages, temperature=0.2, max_tokens=384, prompt_version=P2_PROMPT_VERSION
        )
        parsed = parse_json(raw)
        meta.append(
            {
                "prompt": "P2",
                "prompt_version": P2_PROMPT_VERSION,
                "model": getattr(getattr(llm, "settings", None), "sarvam_model", "unknown"),
                "temperature": 0.2,
                "raw": raw,
                "parsed": parsed,
            }
        )
        if parsed and parsed.get("intent") in VALID_INTENTS:
            return parsed, meta
        if attempt == 0:
            messages.append({"role": "assistant", "content": raw})
            messages.append(
                {"role": "user", "content": "Invalid. Return one valid JSON object with an intent."}
            )
    return {"intent": "other", "note": "classifier_malformed"}, meta


async def _draft(
    llm: Any,
    *,
    business_name: str,
    shop_name: str,
    language_pref: str,
    conversation: str,
    classifier: dict,
    facts: dict,
) -> tuple[dict, list[dict]]:
    meta: list[dict] = []
    user_payload = {
        "shop_name": shop_name,
        "language_pref": language_pref,
        "conversation": conversation,
        "classifier_result": classifier,
        "ledger_facts": facts,
    }
    messages = [
        {"role": "system", "content": render(P3_DRAFTER_PROMPT, business_name=business_name)},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    fallback = {
        "reply_text": "Aapka message mil gaya. Hum check karke reply karenge.",
        "escalate": classifier.get("intent") in ("dispute_invoice", "dispute_amount", "abusive"),
        "escalate_reason": classifier.get("intent"),
    }
    try:
        raw = await llm.complete(
            messages, temperature=0.5, max_tokens=512, prompt_version=P3_PROMPT_VERSION
        )
    except Exception as exc:  # noqa: BLE001
        meta.append(
            {
                "prompt": "P3",
                "prompt_version": P3_PROMPT_VERSION,
                "model": getattr(getattr(llm, "settings", None), "sarvam_model", "unknown"),
                "temperature": 0.5,
                "raw": None,
                "parsed": None,
                "error": str(exc),
            }
        )
        return fallback, meta
    parsed = parse_json(raw)
    meta.append(
        {
            "prompt": "P3",
            "prompt_version": P3_PROMPT_VERSION,
            "model": getattr(getattr(llm, "settings", None), "sarvam_model", "unknown"),
            "temperature": 0.5,
            "raw": raw,
            "parsed": parsed,
        }
    )
    if not parsed or not isinstance(parsed.get("reply_text"), str) or not parsed["reply_text"]:
        return fallback, meta
    return parsed, meta


def _sanitize(text: str, business_name: str) -> str:
    product = get_settings().product_name
    if product and product.lower() in text.lower():
        for variant in (product, product.lower()):
            text = text.replace(variant, business_name)
    return text


async def _latest_open_invoice(session, shop_id: str, invoice_no: str | None) -> Invoice | None:
    rows = list(
        (
            await session.execute(
                select(Invoice)
                .where(Invoice.shop_id == shop_id, Invoice.status.in_(("open", "partial")))
                .order_by(Invoice.due_date.asc())
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return None
    if invoice_no:
        target = invoice_no.strip().lower()
        for inv in rows:
            if inv.invoice_no.lower() == target or target in inv.invoice_no.lower():
                return inv
    return rows[0]


async def _update_target(
    session,
    shop_id: str,
    status: str,
    promised_amount_paise: int | None = None,
    dispute_note: str | None = None,
) -> str | None:
    row = (
        await session.execute(
            select(CampaignTarget)
            .join(Campaign, Campaign.id == CampaignTarget.campaign_id)
            .where(CampaignTarget.shop_id == shop_id, Campaign.status == "sent")
            .order_by(Campaign.sent_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    row.status = status
    if promised_amount_paise is not None:
        row.promised_amount_paise = promised_amount_paise
    if dispute_note:
        meta = dict(row.math_json or {})
        meta["dispute_note"] = dispute_note
        row.math_json = meta
    return row.campaign_id


def _numeric_id(value: object) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return -1


async def _send_customer(mcp: Any, chat_id: str, text: str) -> dict:
    return await mcp.call(
        "messaging",
        "send_outbound",
        {
            "chat_id": chat_id,
            "channel": "telegram_customer",
            "kind": "text",
            "text": text,
        },
    )


async def _handle_start_or_dev(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    inbound: InboundMessage,
    command: str,
    arg: str,
) -> dict:
    settings = get_settings()
    numeric = _numeric_id(inbound.sender_id or inbound.chat_id)
    if numeric == -1 and chat_id.lstrip("-").isdigit():
        numeric = int(chat_id)

    if command == "/dev_link":
        if settings.env != "dev":
            reply = "Yeh command available nahi hai."
            await _send_customer(mcp, chat_id, reply)
            return {"ok": False, "error": "dev only", "reply": reply}
        async with session_scope() as s:
            shop = await resolve_shop(s, bid, arg)
            if shop is None:
                reply = "Shop nahi mili. Use: /dev_link <shop name ya id>"
                await _send_customer(mcp, chat_id, reply)
                return {"ok": False, "error": "shop not found", "reply": reply}
            shop.telegram_chat_id = numeric
            shop_id, shop_name = shop.id, shop.name
            await log_audit(
                s,
                bid,
                "customer.dev_link",
                actor_type="dev",
                actor_id=str(numeric),
                entity_type="shop",
                entity_id=shop_id,
            )
            warn_owner_shop_overlap(business_id=bid, telegram_id=numeric, shop=shop)
        reply = f"Dev link ho gaya: {shop_name}"
        await _send_customer(mcp, chat_id, reply)
        return {"ok": True, "linked": True, "shop_id": shop_id, "reply": reply}

    if arg.startswith("link_"):
        token = arg[5:].strip()
        async with session_scope() as s:
            shop, reason = await redeem_link_token(s, bid, token, numeric)
            if shop is None:
                shop_id, shop_name = None, None
                await log_audit(
                    s,
                    bid,
                    "customer.link_failed",
                    actor_type="unknown",
                    actor_id=str(numeric),
                    details={"reason": reason},
                )
            else:
                shop_id, shop_name = shop.id, shop.name
                warn_owner_shop_overlap(business_id=bid, telegram_id=numeric, shop=shop)
                await log_audit(
                    s,
                    bid,
                    "customer.linked",
                    actor_type="shop",
                    actor_id=shop_id,
                    entity_type="shop",
                    entity_id=shop_id,
                    details={"telegram_id": numeric},
                )
        if shop is None:
            reply = {
                "expired": "Yeh link expire ho gaya hai. Kripya owner se naya link maangein.",
                "used": "Yeh link pehle use ho chuka hai. Kripya owner se naya link maangein.",
                "invalid": "Yeh link valid nahi hai. Kripya owner se naya link maangein.",
            }.get(str(reason), "Yeh link valid nahi hai.")
            await _send_customer(mcp, chat_id, reply)
            return {"ok": False, "error": reason, "reply": reply}
        reply = f"{shop_name} ke naam se linked ho gaya ✅"
        await _send_customer(mcp, chat_id, reply)
        async with session_scope() as s:
            s.add(
                Interaction(
                    business_id=bid,
                    shop_id=shop_id,
                    channel=inbound.channel,
                    direction="inbound",
                    role="shop",
                    text=inbound.text or "",
                    meta_json={"sender_id": str(inbound.sender_id), "linked": True},
                )
            )
            owners = list(
                (
                    await s.execute(
                        select(OwnerUser.telegram_id).where(
                            OwnerUser.business_id == bid, OwnerUser.role == "owner"
                        )
                    )
                )
                .scalars()
                .all()
            )
        for owner_tg in owners:
            await mcp.call(
                "messaging",
                "send_outbound",
                {
                    "chat_id": str(owner_tg),
                    "channel": "telegram_owner",
                    "kind": "text",
                    "text": f"{shop_name} linked ✅",
                },
            )
        return {"ok": True, "linked": True, "shop_id": shop_id, "reply": reply}

    async with session_scope() as s:
        shop = await shop_for_chat(s, bid, numeric)
        if shop is None:
            await log_audit(
                s, bid, "customer.unknown_chat", actor_type="unknown", actor_id=chat_id
            )
            reply = (
                "Namaste! Aapka shop humare paas linked nahi hai. "
                "Kripya owner se apna link maangein."
            )
            await _send_customer(mcp, chat_id, reply)
            return {"ok": False, "error": "shop not found", "reply": reply}
        shop_id, shop_name = shop.id, shop.name
        warn_owner_shop_overlap(business_id=bid, telegram_id=numeric, shop=shop)
        await log_audit(
            s,
            bid,
            "customer.start",
            actor_type="shop",
            actor_id=shop_id,
            details={"telegram_id": numeric},
        )
    reply = f"Namaste {shop_name} ji"
    await _send_customer(mcp, chat_id, reply)
    return {"ok": True, "linked": False, "shop_id": shop_id, "reply": reply}


async def handle_customer_message(
    *,
    mcp: Any,
    llm: Any,
    inbound: InboundMessage,
    business_id: str | None = None,
) -> dict:
    settings = get_settings()
    bid = business_id or settings.business_id
    set_scope_tags(business_id=bid, channel="customer")
    chat_id = str(inbound.chat_id)
    text = (inbound.text or "").strip()

    if inbound.attachments:
        reply_text = "Yeh customer bot hai. Ledger file owner ko owner bot par bhejein."
        await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": chat_id,
                "channel": "telegram_customer",
                "kind": "text",
                "text": reply_text,
            },
        )
        async with session_scope() as s:
            await log_audit(
                s,
                bid,
                "customer.upload_rejected",
                actor_type="unknown",
                actor_id=chat_id,
                details={"attachments": len(inbound.attachments)},
            )
        return {"ok": False, "error": "uploads not supported on customer bot", "reply": reply_text}

    command, command_arg = normalize_command(text)
    if command in ("/start", "/dev_link"):
        return await _handle_start_or_dev(
            mcp=mcp, bid=bid, chat_id=chat_id, inbound=inbound, command=command, arg=command_arg
        )

    async with session_scope() as s:
        try:
            numeric = int(str(inbound.sender_id or inbound.chat_id))
        except ValueError:
            numeric = -1
        shop = await shop_for_chat(s, bid, numeric)
        if shop is None:
            # Caller may have used chat_id as the shop mapping.
            shop = await shop_for_chat(
                s, bid, int(chat_id) if chat_id.lstrip("-").isdigit() else -1
            )
        if shop is None:
            await log_audit(s, bid, "customer.unknown_chat", actor_type="unknown", actor_id=chat_id)
            reply = (
                "Namaste! Aapka shop humare paas linked nahi hai. "
                "Kripya owner se apna link maangein."
            )
            await _send_customer(mcp, chat_id, reply)
            return {"ok": False, "error": "shop not found", "reply": reply}
        business = (
            await s.execute(select(Business).where(Business.id == bid))
        ).scalar_one_or_none()
        business_name = business.name if business else settings.business_name
        shop_id, shop_name = shop.id, shop.name
        warn_owner_shop_overlap(business_id=bid, telegram_id=numeric, shop=shop)
        language_pref = shop.language_pref
        s.add(
            Interaction(
                business_id=bid,
                shop_id=shop_id,
                channel=inbound.channel,
                direction="inbound",
                role="shop",
                text=text,
                meta_json={"sender_id": str(inbound.sender_id)},
            )
        )
        await log_audit(
            s,
            bid,
            "customer.message",
            actor_type="shop",
            actor_id=shop_id,
            details={"text": text[:500]},
        )

    if is_greeting(text):
        reply = f"Namaste {shop_name} ji"
        send_res = await _send_customer(mcp, chat_id, reply)
        if not isinstance(send_res, dict):
            send_res = {"ok": True}
        async with session_scope() as s:
            s.add(
                Interaction(
                    business_id=bid,
                    shop_id=shop_id,
                    channel=inbound.channel,
                    direction="outbound",
                    role="shop",
                    text=reply,
                    meta_json={"intent": "greeting", "send": send_res},
                )
            )
            await log_audit(
                s,
                bid,
                "customer.greeting",
                actor_type="system",
                actor_id=shop_id,
                details={"sent": bool(send_res.get("ok"))},
            )
        return {
            "ok": True,
            "intent": "greeting",
            "reply": reply,
            "escalate": False,
            "sent": bool(send_res.get("ok")),
            "facts": {"intent": "greeting"},
        }

    classifier, p2_meta = await _classify(llm, text)
    intent = classifier.get("intent", "other")
    parsed_amount = classifier.get("amount")
    if parsed_amount is None:
        parsed_amount = classifier.get("promised_amount")
    parsed_percent = classifier.get("percent")
    parsed_date = classifier.get("date") or classifier.get("promise_date")
    invoice_no = classifier.get("invoice_no")

    facts: dict = {"intent": intent}

    if intent == "paid_claimed":
        async with session_scope() as s:
            inv = await _latest_open_invoice(s, shop_id, invoice_no)
            inv_id = inv.id if inv else None
            inv_no = inv.invoice_no if inv else None
        if inv_id is None:
            facts = {"intent": intent, "note": "no open invoice found"}
        else:
            amount = parsed_amount
            if amount is None:
                outs = await mcp.call("ledger", "get_outstanding", {"shop_id": shop_id})
                if outs.get("ok"):
                    match = next(
                        (i for i in outs.get("items", []) if i.get("invoice_no") == inv_no), None
                    )
                    if match:
                        amount = match.get("amount")
                        facts["invoice_no"] = inv_no
                        facts["outstanding"] = match.get("amount")
                else:
                    facts = {"intent": intent, "error": "data did not load"}
            if amount is not None:
                claim = await mcp.call(
                    "payments",
                    "record_payment_claim",
                    {
                        "shop_id": shop_id,
                        "invoice_id": inv_id,
                        "amount": amount,
                        "claimed_reference": classifier.get("note"),
                        "method": "upi",
                    },
                )
                facts["claim_result"] = claim
                if claim.get("ok"):
                    facts["claim_recorded"] = True
                    facts["note"] = "payment not verified; claim only"
                    async with session_scope() as s:
                        await _update_target(s, shop_id, "paid")
                        await log_audit(
                            s,
                            bid,
                            "payment_claim.created",
                            actor_type="shop",
                            actor_id=shop_id,
                            entity_type="invoice",
                            entity_id=inv_id,
                            details={"amount": amount},
                        )
                else:
                    facts["error"] = claim.get("error")

    elif intent == "promise_pay":
        amount = parsed_amount
        async with session_scope() as s:
            await _update_target(
                s,
                shop_id,
                "promised",
                promised_amount_paise=int(round(float(amount) * 100)) if amount else None,
            )
            await log_audit(
                s,
                bid,
                "customer.promise_pay",
                actor_type="shop",
                actor_id=shop_id,
                details={"amount": amount, "date": parsed_date},
            )
        facts.update({"promised_amount": amount, "promised_date": parsed_date})

    elif intent in ("dispute_invoice", "dispute_amount"):
        async with session_scope() as s:
            inv = await _latest_open_invoice(s, shop_id, invoice_no)
            campaign_id = await _update_target(
                s, shop_id, "disputed", dispute_note=classifier.get("note") or intent
            )
            shop_row = (
                await s.execute(select(Shop).where(Shop.id == shop_id))
            ).scalar_one_or_none()
            if shop_row is not None:
                shop_row.collection_paused = True
                await log_audit(
                    s,
                    bid,
                    "shop.collection_paused",
                    actor_type="shop",
                    actor_id=shop_id,
                    details={"reason": "dispute"},
                )
            if inv is not None:
                inv.status = "disputed"
                await log_audit(
                    s,
                    bid,
                    "invoice.disputed",
                    actor_type="shop",
                    actor_id=shop_id,
                    entity_type="invoice",
                    entity_id=inv.id,
                    details={"note": classifier.get("note"), "campaign_id": campaign_id},
                )
            facts = {"intent": intent, "note": classifier.get("note")}

    elif intent == "partial_pay_offer":
        async with session_scope() as s:
            await _update_target(
                s,
                shop_id,
                "promised",
                promised_amount_paise=(
                    int(round(float(parsed_amount) * 100)) if parsed_amount else None
                ),
            )
            await log_audit(
                s,
                bid,
                "customer.partial_pay_offer",
                actor_type="shop",
                actor_id=shop_id,
                details={"amount": parsed_amount, "percent": parsed_percent},
            )
        facts.update({"offered_amount": parsed_amount, "offered_percent": parsed_percent})

    elif intent == "abusive":
        async with session_scope() as s:
            await _update_target(s, shop_id, "disputed", dispute_note="abusive")
            await log_audit(s, bid, "customer.abusive", actor_type="shop", actor_id=shop_id)

    elif intent == "wrong_person":
        async with session_scope() as s:
            await log_audit(s, bid, "customer.wrong_person", actor_type="shop", actor_id=shop_id)

    draft, p3_meta = await _draft(
        llm,
        business_name=business_name,
        shop_name=shop_name,
        language_pref=language_pref,
        conversation=text,
        classifier=classifier,
        facts=facts,
    )
    reply_text = _sanitize(str(draft.get("reply_text", "")).strip(), business_name)
    if not reply_text:
        reply_text = "Aapka message mil gaya. Hum check karke reply karenge."
    escalate = bool(draft.get("escalate")) or intent in (
        "dispute_invoice",
        "dispute_amount",
        "abusive",
    )

    send_res = await mcp.call(
        "messaging",
        "send_outbound",
        {
            "chat_id": chat_id,
            "channel": "telegram_customer",
            "kind": "text",
            "text": reply_text,
        },
    )

    async with session_scope() as s:
        shop = (await s.execute(select(Shop).where(Shop.id == shop_id))).scalar_one_or_none()
        if shop is not None:
            shop.responsiveness = round(shop.responsiveness + (1 - shop.responsiveness) * 0.1, 3)
        s.add(
            Interaction(
                business_id=bid,
                shop_id=shop_id,
                channel=inbound.channel,
                direction="outbound",
                role="shop",
                text=reply_text,
                meta_json={
                    "intent": intent,
                    "p2": p2_meta,
                    "p3": p3_meta,
                    "facts": facts,
                    "send": send_res,
                    "escalate": escalate,
                    "escalate_reason": draft.get("escalate_reason"),
                },
            )
        )
        await log_audit(
            s,
            bid,
            "customer.reply",
            actor_type="system",
            actor_id=shop_id,
            details={"intent": intent, "escalate": escalate, "sent": bool(send_res.get("ok"))},
        )
        if escalate:
            owner = (
                (
                    await s.execute(
                        select(OwnerUser).where(
                            OwnerUser.business_id == bid, OwnerUser.role == "owner"
                        )
                    )
                )
                .scalars()
                .first()
            )
            owner_tg = owner.telegram_id if owner else None
            await log_audit(
                s,
                bid,
                "customer.escalated",
                actor_type="system",
                actor_id=shop_id,
                details={"reason": draft.get("escalate_reason") or intent},
            )
    if escalate and owner_tg:
        await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": str(owner_tg),
                "channel": "telegram_owner",
                "kind": "text",
                "text": f"Escalation from {shop_name}: {draft.get('escalate_reason') or intent}",
            },
        )

    return {
        "ok": True,
        "intent": intent,
        "reply": reply_text,
        "escalate": escalate,
        "sent": bool(send_res.get("ok")),
        "facts": facts,
    }

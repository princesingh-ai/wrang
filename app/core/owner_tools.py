"""Owner bot quick commands: /addshop, /template, /import history, re-preview."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select

from app.channels.base import action_button
from app.config import get_settings
from app.core import owner_import
from app.core.audit import log_audit
from app.models import Import, Shop, Transaction
from app.models.db import session_scope
from app.services.credit_score import recompute_shop_score
from app.services.ledger_import import normalize_phone, validate_email
from app.services.shop_links import resolve_shop


async def handle_addshop(
    *, mcp: Any, bid: str, chat_id: str, sender_id: str, arg: str
) -> dict:
    raw = re.sub(r"^(naya\s+shop\s*:?\s*)", "", (arg or "").strip(), flags=re.IGNORECASE)
    parts = [p.strip() for p in re.split(r"[,;]", raw) if p.strip()]
    if not parts:
        reply = "Use: /addshop Naya shop: Sharma Traders, 9876543210, sharma@x.com"
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    name = parts[0][:200]
    phone_raw = parts[1] if len(parts) > 1 else None
    email_raw = parts[2] if len(parts) > 2 else None
    try:
        phone = normalize_phone(phone_raw) if phone_raw else None
    except ValueError:
        reply = "Phone invalid hai. 10 digits ka mobile number bhejein."
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply, "error": "phone invalid"}
    try:
        email = validate_email(email_raw) if email_raw else None
    except ValueError:
        reply = "Email invalid hai. Sahi email bhejein."
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply, "error": "email invalid"}

    async with session_scope() as s:
        shops = list(
            (await s.execute(select(Shop).where(Shop.business_id == bid))).scalars().all()
        )
        existing = next(
            (sh for sh in shops if sh.name.strip().lower() == name.lower()), None
        )
        if existing is None:
            shop = Shop(
                business_id=bid,
                name=name,
                phone=phone,
                email=email,
                language_pref="hinglish",
                responsiveness=0.5,
            )
            s.add(shop)
            await s.flush()
            action = "shop.quick_added"
            created = True
        else:
            shop = existing
            if phone:
                shop.phone = phone
            if email:
                shop.email = email
            action = "shop.quick_updated"
            created = False
        has_tx = (
            await s.execute(
                select(Transaction.id)
                .where(Transaction.shop_id == shop.id, Transaction.direction == "credit")
                .limit(1)
            )
        ).first() is not None
        if has_tx:
            await recompute_shop_score(s, shop.id)
        shop_id = shop.id
        await log_audit(
            s,
            bid,
            action,
            actor_type="owner",
            actor_id=sender_id,
            entity_type="shop",
            entity_id=shop_id,
            details={"name": name, "phone": phone, "email": email},
        )
    label = "add ho gaya" if created else "pehle se tha, contacts update kar diye"
    reply = f"{name} {label} ✅"
    if phone:
        reply += f"\n📱 {phone}"
    if email:
        reply += f"\n✉️ {email}"
    reply += f"\nLink bhejne ke liye: /link {name}"
    await owner_import.send_owner(mcp, chat_id, reply)
    return {"ok": True, "reply": reply, "shop_id": shop_id, "created": created}


async def handle_template(*, mcp: Any, chat_id: str) -> dict:
    base = get_settings().public_base_url.rstrip("/")
    await owner_import.send_owner(mcp, chat_id, "Sample ledger templates:")
    urls = []
    for name in ("sample_ledger.xlsx", "sample_ledger.csv"):
        url = f"{base}/dev/{name}"
        urls.append(url)
        await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": chat_id,
                "channel": "telegram_owner",
                "kind": "document",
                "text": f"Template: {name}",
                "document_url": url,
            },
        )
    return {"ok": True, "urls": urls}


async def handle_import_list(
    *, mcp: Any, bid: str, chat_id: str, sender_id: str, arg: str
) -> dict:
    import_id = (arg or "").strip()
    if import_id:
        async with session_scope() as s:
            imp = (
                await s.execute(
                    select(Import).where(
                        Import.id == import_id, Import.business_id == bid
                    )
                )
            ).scalar_one_or_none()
        if imp is None:
            reply = f"Import nahi mila: {import_id}"
            await owner_import.send_owner(mcp, chat_id, reply)
            return {"ok": False, "reply": reply}
        return await owner_import.preview_and_show(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            sender_id=sender_id,
            file_id=imp.id,
            import_type=imp.type,
            filename=imp.file_name,
        )
    res = await mcp.call("imports", "list_imports", {"limit": 5})
    if not res.get("ok"):
        reply = f"Imports load nahi hue: {res.get('error', 'unknown error')}"
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    rows = res.get("imports") or []
    if not rows:
        reply = "Abhi koi import nahi hai. File bhejein ya /template se sample lein."
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": True, "reply": reply, "imports": []}
    lines = ["Recent imports:"]
    for idx, row in enumerate(rows, start=1):
        created = str(row.get("created_at", ""))[:10]
        lines.append(
            f"{idx}. {row.get('file_name')} — {row.get('type')} — "
            f"{row.get('status')} — {created}\n   id: {row.get('import_id')}"
        )
    lines.append("Re-preview ke liye /import <import_id> ya button dabayein.")
    actions = [
        action_button("Re-preview", "import_preview", str(row.get("import_id")))
        for row in rows
        if row.get("status") in ("previewed", "failed")
    ]
    reply = "\n".join(lines)
    await owner_import.send_owner(mcp, chat_id, reply, actions or None)
    return {"ok": True, "reply": reply, "imports": rows}


async def _resolve_shop_or_reply(
    *, mcp: Any, bid: str, chat_id: str, query: str, usage: str
) -> tuple[Shop | None, dict | None]:
    if not query.strip():
        reply = f"Use: {usage}"
        await owner_import.send_owner(mcp, chat_id, reply)
        return None, {"ok": False, "reply": reply}
    async with session_scope() as s:
        shop = await resolve_shop(s, bid, query)
        if shop is None:
            reply = f"Shop nahi mili: {query}"
            await owner_import.send_owner(mcp, chat_id, reply)
            return None, {"ok": False, "reply": reply}
        return shop, None


async def handle_score(*, mcp: Any, bid: str, chat_id: str, query: str) -> dict:
    shop, failed = await _resolve_shop_or_reply(
        mcp=mcp, bid=bid, chat_id=chat_id, query=query, usage="/score <shop>"
    )
    if failed is not None:
        return failed
    res = await mcp.call("ledger", "get_shop_score", {"shop_id": shop.id})
    if not res.get("ok"):
        reply = f"Score nahi mila: {res.get('error', 'unknown error')}"
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    label = res.get("label") or "New"
    score = res.get("score")
    score_text = f"{score}/100" if score is not None else "— (New)"
    lines = [f"{shop.name} — {label}", f"Score: {score_text}"]
    if res.get("overridden"):
        reason = res.get("override_reason") or "owner override"
        lines.append(f"Override: {label} ({reason})")
    on_time = res.get("on_time_pct")
    avg_late = res.get("avg_days_late")
    dispute = res.get("dispute_rate")
    if on_time is not None:
        lines.append(
            f"On-time: {float(on_time) * 100:.0f}% | Avg late: {float(avg_late or 0):.1f} days"
            f" | Disputes: {float(dispute or 0) * 100:.0f}%"
        )
    comps = res.get("components") or {}
    weighted = comps.get("weighted") or {}
    if weighted:
        lines.append(
            "Components: "
            + ", ".join(f"{k}={v}" for k, v in weighted.items())
        )
    txs = res.get("last_transactions") or []
    lines.append("Last transactions:" if txs else "Last transactions: koi nahi")
    for tx in txs[:5]:
        amt = owner_import.format_inr(float(tx.get("amount") or 0))
        parts = [str(tx.get("date") or "—"), amt, str(tx.get("method") or "—")]
        if tx.get("invoice_no"):
            parts.append(f"inv {tx['invoice_no']}")
        lines.append("- " + " · ".join(parts))
    reply = "\n".join(lines)
    await owner_import.send_owner(mcp, chat_id, reply)
    return {"ok": True, "reply": reply, "score": res}


async def handle_score_override(
    *, mcp: Any, bid: str, chat_id: str, sender_id: str, arg: str
) -> dict:
    usage = "/score_override <shop> <label> <reason>"
    tokens = (arg or "").strip().split()
    label_idx = next(
        (
            idx
            for idx in range(1, len(tokens) - 1)
            if tokens[idx].lower() in ("reliable", "okay", "risky")
        ),
        None,
    )
    if label_idx is None:
        if len(tokens) >= 3:
            reply = (
                "Label valid nahi hai. Sirf reliable, okay, ya risky allowed hain.\n"
                f"Use: {usage}"
            )
        else:
            reply = f"Use: {usage}"
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    query = " ".join(tokens[:label_idx]).strip()
    label = tokens[label_idx]
    reason = " ".join(tokens[label_idx + 1 :]).strip()
    shop, failed = await _resolve_shop_or_reply(
        mcp=mcp, bid=bid, chat_id=chat_id, query=query, usage=usage
    )
    if failed is not None:
        return failed
    if shop.business_id != bid:
        reply = "Yeh shop is business ki nahi hai."
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    old_label = shop.credibility_label
    res = await mcp.call(
        "ledger",
        "score_override",
        {
            "shop_id": shop.id,
            "label": label,
            "reason": reason,
            "overridden_by": sender_id,
        },
    )
    if not res.get("ok"):
        reply = f"Override nahi hua: {res.get('error', 'unknown error')}"
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    new_label = res.get("label")
    async with session_scope() as s:
        await log_audit(
            s,
            bid,
            "score_override",
            actor_type="owner",
            actor_id=sender_id,
            entity_type="shop",
            entity_id=shop.id,
            details={
                "shop_id": shop.id,
                "old_label": old_label,
                "new_label": new_label,
                "reason": reason,
                "owner_telegram_id": sender_id,
            },
        )
    reply = (
        f"{shop.name}: label ab {new_label} (override)\n"
        f"Reason: {reason}\nScore value same hai; reset ke liye /score_reset {shop.name}"
    )
    await owner_import.send_owner(mcp, chat_id, reply)
    return {"ok": True, "reply": reply, "overridden": True, **res}


async def handle_score_reset(
    *, mcp: Any, bid: str, chat_id: str, sender_id: str, query: str
) -> dict:
    shop, failed = await _resolve_shop_or_reply(
        mcp=mcp, bid=bid, chat_id=chat_id, query=query, usage="/score_reset <shop>"
    )
    if failed is not None:
        return failed
    if shop.business_id != bid:
        reply = "Yeh shop is business ki nahi hai."
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    old_label = shop.credibility_label
    res = await mcp.call("ledger", "score_reset", {"shop_id": shop.id})
    if not res.get("ok"):
        reply = f"Reset nahi hua: {res.get('error', 'unknown error')}"
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    new_label = res.get("label")
    async with session_scope() as s:
        await log_audit(
            s,
            bid,
            "score_reset",
            actor_type="owner",
            actor_id=sender_id,
            entity_type="shop",
            entity_id=shop.id,
            details={
                "shop_id": shop.id,
                "old_label": old_label,
                "new_label": new_label,
                "reason": None,
                "owner_telegram_id": sender_id,
            },
        )
    reply = f"{shop.name}: override hat gaya, label {new_label}"
    await owner_import.send_owner(mcp, chat_id, reply)
    return {"ok": True, "reply": reply, "overridden": False, **res}


async def handle_repreview_action(
    *, mcp: Any, bid: str, chat_id: str, sender_id: str, import_id: str
) -> dict:
    async with session_scope() as s:
        imp = (
            await s.execute(
                select(Import).where(Import.id == import_id, Import.business_id == bid)
            )
        ).scalar_one_or_none()
    if imp is None:
        reply = "Import nahi mila."
        await owner_import.send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    return await owner_import.preview_and_show(
        mcp=mcp,
        bid=bid,
        chat_id=chat_id,
        sender_id=sender_id,
        file_id=imp.id,
        import_type=imp.type,
        filename=imp.file_name,
    )

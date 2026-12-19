"""Owner bot quick commands: /addshop, /template, /import history, re-preview."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select

from app.channels.base import action_button
from app.config import get_settings
from app.core import owner_import
from app.core.audit import log_audit
from app.models import Import, Shop
from app.models.db import session_scope
from app.services.ledger_import import normalize_phone, validate_email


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

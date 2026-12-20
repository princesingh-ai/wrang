"""Owner assistant flow: allowlist, approval buttons/typed approval, P1 loop, audit."""

import re
from typing import Any

from sqlalchemy import select

from app.channels.base import InboundMessage, action_button
from app.config import get_settings
from app.core import owner_import, owner_tools
from app.core.approval_gate import pending_campaigns, record_approval
from app.core.audit import log_audit
from app.core.intents import is_greeting
from app.core.router import owner_for_telegram
from app.llm.orchestrator_loop import LoopResult, run_owner_loop
from app.models import Business, Campaign, Interaction, Transaction
from app.models.db import session_scope
from app.obs.logging import log_event
from app.obs.sentry import set_scope_tags
from app.services.credit_score import recompute_shop_score
from app.services.shop_links import normalize_command, resolve_shop

APPROVE_WORDS = {"approve", "approved", "haan", "ha", "yes", "ok", "ok approve"}
REJECT_WORDS = {"reject", "rejected", "cancel", "no", "nahi"}


def _parse_action(action: str) -> tuple[str, str] | None:
    """Parse callback_data 'action:<id>:<entity_id>' (or '<id>:<entity_id>')."""
    if not action:
        return None
    parts = action.split(":")
    if len(parts) >= 3 and parts[0] == "action":
        return parts[1], parts[2]
    if len(parts) >= 2:
        return parts[0], parts[1]
    return None


async def _send_owner(mcp: Any, chat_id: str, text: str, actions: list | None = None) -> None:
    kind = "buttons" if actions else "text"
    await mcp.call(
        "messaging",
        "send_outbound",
        {
            "chat_id": chat_id,
            "channel": "telegram_owner",
            "kind": kind,
            "text": text,
            "actions": actions or [],
        },
    )


async def handle_owner_message(
    *,
    mcp: Any,
    llm: Any,
    inbound: InboundMessage,
    business_id: str | None = None,
) -> dict:
    settings = get_settings()
    bid = business_id or settings.business_id
    set_scope_tags(business_id=bid, channel="owner")
    text = (inbound.text or "").strip()
    chat_id = str(inbound.chat_id)
    sender_id = str(inbound.sender_id)

    async with session_scope() as s:
        try:
            tg_id = int(sender_id)
        except ValueError:
            tg_id = -1
        owner = await owner_for_telegram(s, bid, tg_id)
        business = (
            await s.execute(select(Business).where(Business.id == bid))
        ).scalar_one_or_none()
        if owner is None or owner.role != "owner":
            s.add(
                Interaction(
                    business_id=bid,
                    channel=inbound.channel,
                    direction="inbound",
                    role="owner",
                    text=text,
                    meta_json={"sender_id": sender_id, "unauthorized": True},
                )
            )
            await log_audit(
                s,
                bid,
                "owner.unauthorized",
                actor_type="unknown",
                actor_id=sender_id,
                details={"channel": inbound.channel},
            )
            await _send_owner(mcp, chat_id, "Oops! Aap is business ke owner nahi hain.")
            return {"ok": False, "error": "unauthorized"}

        # Prior conversation for P1 context.
        history_rows = (
            (
                await s.execute(
                    select(Interaction)
                    .where(
                        Interaction.business_id == bid,
                        Interaction.role == "owner",
                        Interaction.direction.in_(("inbound", "outbound")),
                    )
                    .order_by(Interaction.created_at.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        history = [
            {
                "role": "user" if row.direction == "inbound" else "assistant",
                "content": row.text,
            }
            for row in reversed(history_rows)
        ]
        s.add(
            Interaction(
                business_id=bid,
                channel=inbound.channel,
                direction="inbound",
                role="owner",
                text=text,
                meta_json={"sender_id": sender_id, "action": inbound.action},
            )
        )
        await log_audit(
            s,
            bid,
            "owner.message",
            actor_type="owner",
            actor_id=sender_id,
            details={"text": text[:500], "action": inbound.action},
        )
        business_name = business.name if business else settings.business_name

    if inbound.attachments:
        return await owner_import.handle_owner_document(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            sender_id=sender_id,
            inbound=inbound,
        )

    command, command_arg = normalize_command(text)
    if inbound.action is None and command == "/link":
        return await _handle_link_command(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            sender_id=sender_id,
            query=command_arg,
        )
    if inbound.action is None and command == "/template":
        return await owner_tools.handle_template(mcp=mcp, chat_id=chat_id)
    if inbound.action is None and command == "/score":
        return await owner_tools.handle_score(
            mcp=mcp, bid=bid, chat_id=chat_id, query=command_arg
        )
    if inbound.action is None and command == "/score_override":
        return await owner_tools.handle_score_override(
            mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id, arg=command_arg
        )
    if inbound.action is None and command == "/score_reset":
        return await owner_tools.handle_score_reset(
            mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id, query=command_arg
        )
    if inbound.action is None and command == "/import":
        return await owner_tools.handle_import_list(
            mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id, arg=command_arg
        )
    if inbound.action is None and (
        command == "/addshop" or re.match(r"^naya\s+shop\s*:", text, re.IGNORECASE)
    ):
        arg = command_arg if command == "/addshop" else text
        return await owner_tools.handle_addshop(
            mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id, arg=arg
        )

    action = _parse_action(inbound.action or "")
    if action is not None:
        return await _handle_action(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            sender_id=sender_id,
            action=action[0],
            entity_id=action[1],
            business_name=business_name,
        )

    normalized = text.lower().strip(" .!")
    if normalized in owner_import.TYPE_CHOICES:
        pending = await owner_import.latest_awaiting_type(bid)
        if pending is not None:
            return await owner_import.handle_type_choice(
                mcp=mcp,
                bid=bid,
                chat_id=chat_id,
                sender_id=sender_id,
                pending=pending,
                import_type=owner_import.TYPE_CHOICES[normalized],
            )
    if normalized in APPROVE_WORDS:
        return await _typed_approve(mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id)
    if normalized in REJECT_WORDS:
        return await _typed_reject(mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id)

    if is_greeting(text):
        result = LoopResult(
            message=(
                "Namaste! Kaise help karun? Outstanding, shop score ya campaign "
                "ke liye pooch sakte hain."
            )
        )
    else:
        result = await run_owner_loop(
            llm=llm,
            mcp=mcp,
            business_id=bid,
            business_name=business_name,
            owner_text=text,
            history=history,
        )
    reply = result.message or "Abhi koi jawab nahi bana. Kripya dobara try karein."
    warnings: list[str] = []
    for tool_call in result.tool_calls:
        tool_result = tool_call.get("result") if isinstance(tool_call, dict) else None
        if not isinstance(tool_result, dict):
            continue
        for warning in tool_result.get("warnings") or []:
            line = str(warning).strip()
            if line and line not in warnings:
                warnings.append(line)
    if warnings:
        reply = "\n".join(warnings) + "\n\n" + reply

    actions: list[dict] = []
    async with session_scope() as s:
        pending = await pending_campaigns(s, bid)
        pending_ids = [c.id for c in pending]
        created_draft = any(
            str(tc.get("tool", "")).endswith("draft_campaign") for tc in result.tool_calls
        )
        if len(pending_ids) == 1 and (
            created_draft or "approv" in reply.lower() or "approve" in reply.lower()
        ):
            cid = pending_ids[0]
            actions = [
                action_button("Approve", "approve", cid),
                action_button("Reject", "reject", cid),
            ]
        s.add(
            Interaction(
                business_id=bid,
                channel=inbound.channel,
                direction="outbound",
                role="owner",
                text=reply,
                meta_json={
                    "tool_calls": result.tool_calls,
                    "fallback_used": result.fallback_used,
                    "llm": result.meta,
                    "actions": actions,
                },
            )
        )
        await log_audit(
            s,
            bid,
            "owner.reply",
            actor_type="system",
            details={"tool_calls": len(result.tool_calls), "fallback": result.fallback_used},
        )

    await _send_owner(mcp, chat_id, reply, actions or None)
    return {
        "ok": True,
        "reply": reply,
        "actions": actions,
        "tool_calls": result.tool_calls,
        "fallback_used": result.fallback_used,
    }


async def _approve_and_send(
    mcp: Any, bid: str, chat_id: str, sender_id: str, campaign_id: str, via: str
) -> dict:
    async with session_scope() as s:
        res = await record_approval(s, bid, campaign_id, approved_by=sender_id)
    if res.get("ok"):
        log_event(
            "owner_approval",
            business_id=bid,
            campaign_id=campaign_id,
            action="approve",
            via=via,
        )
    if not res.get("ok"):
        reply = f"Approve nahi ho paya: {res.get('error', 'unknown error')}"
        await _send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    if res.get("idempotent"):
        if res.get("status") == "sent":
            reply = "Yeh campaign pehle hi approve aur send ho chuka hai."
        else:
            reply = "Yeh campaign pehle hi approve ho chuka hai."
        await _send_owner(mcp, chat_id, reply)
        return {"ok": True, "idempotent": True, "reply": reply}

    send_res = await mcp.call("campaigns", "send_campaign", {"campaign_id": campaign_id})
    if send_res.get("ok"):
        reply = (
            f"Campaign approve ho gaya. Sent: {send_res.get('sent_count')}, "
            f"failed: {send_res.get('failed')}."
        )
        failed_shops = send_res.get("failed_shops") or []
        unlinked = [
            str(item.get("name") or item.get("shop_id"))
            for item in failed_shops
            if item.get("reason") == "telegram_not_linked"
        ]
        if unlinked:
            links = ", ".join(f"/link {name}" for name in unlinked)
            reply += (
                f"\nLinked nahi hain: {', '.join(unlinked)}. "
                f"Pehle link karein: {links}"
            )
        other_failed = [
            str(item.get("name") or item.get("shop_id"))
            for item in failed_shops
            if item.get("reason") != "telegram_not_linked"
        ]
        if other_failed:
            reply += f"\nSend fail hue: {', '.join(other_failed)}."
    else:
        reply = f"Approve ho gaya lekin send fail hua: {send_res.get('error')}"
    async with session_scope() as s:
        s.add(
            Interaction(
                business_id=bid,
                channel="telegram_owner",
                direction="outbound",
                role="owner",
                text=reply,
                meta_json={"approval": campaign_id, "send_result": send_res},
            )
        )
        await log_audit(
            s,
            bid,
            "campaign.approval_flow",
            actor_type="owner",
            actor_id=sender_id,
            entity_type="campaign",
            entity_id=campaign_id,
            details={"send_ok": bool(send_res.get("ok"))},
        )
    await _send_owner(mcp, chat_id, reply)
    return {"ok": bool(send_res.get("ok")), "reply": reply, "send_result": send_res}


async def _handle_action(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    sender_id: str,
    action: str,
    entity_id: str,
    business_name: str,
) -> dict:
    if action == "import_preview":
        return await owner_tools.handle_repreview_action(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            sender_id=sender_id,
            import_id=entity_id,
        )
    if action in ("import_confirm", "import_cancel", "import_errors_csv"):
        return await owner_import.handle_import_action(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            sender_id=sender_id,
            action=action,
            import_id=entity_id,
        )
    if action == "approve":
        return await _approve_and_send(
            mcp, bid, chat_id, sender_id, entity_id, via="button"
        )
    if action == "reject":
        async with session_scope() as s:
            campaign = (
                await s.execute(
                    select(Campaign).where(Campaign.id == entity_id, Campaign.business_id == bid)
                )
            ).scalar_one_or_none()
            if campaign is None:
                reply = "Campaign nahi mila."
                ok = False
            elif campaign.status in ("expired", "closed"):
                reply = "Yeh campaign already closed hai."
                ok = True
            elif campaign.status != "pending_approval":
                reply = f"Yeh campaign {campaign.status} hai, reject nahi kar sakte."
                ok = False
            else:
                campaign.status = "expired"
                await log_audit(
                    s,
                    bid,
                    "campaign.rejected",
                    actor_type="owner",
                    actor_id=sender_id,
                    entity_type="campaign",
                    entity_id=campaign.id,
                )
                reply = "Campaign reject kar diya gaya."
                ok = True
                log_event(
                    "owner_approval",
                    business_id=bid,
                    campaign_id=campaign.id,
                    action="cancel",
                    via="button",
                )
        await _send_owner(mcp, chat_id, reply)
        return {"ok": ok, "reply": reply}
    reply = "Yeh action samajh nahi aaya."
    await _send_owner(mcp, chat_id, reply)
    return {"ok": False, "reply": reply}


async def _handle_link_command(
    *, mcp: Any, bid: str, chat_id: str, sender_id: str, query: str
) -> dict:
    if not query:
        reply = "Use: /link <shop name ya id>"
        await _send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    async with session_scope() as s:
        shop = await resolve_shop(s, bid, query)
        if shop is not None:
            has_tx = (
                await s.execute(
                    select(Transaction.id)
                    .where(Transaction.shop_id == shop.id, Transaction.direction == "credit")
                    .limit(1)
                )
            ).first() is not None
            if has_tx:
                await recompute_shop_score(s, shop.id)
        await log_audit(
            s,
            bid,
            "shop.link_requested",
            actor_type="owner",
            actor_id=sender_id,
            entity_type="shop",
            entity_id=shop.id if shop else None,
            details={"query": query},
        )
    if shop is None:
        reply = f"Shop nahi mili: {query}"
        await _send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    res = await mcp.call("ledger", "get_shop_link", {"shop_id": shop.id})
    if not res.get("ok"):
        reply = f"Link nahi bana: {res.get('error', 'unknown error')}"
        await _send_owner(mcp, chat_id, reply)
        return {"ok": False, "reply": reply}
    reply = (
        f"{shop.name} ka link:\n{res['url']}\n\n"
        "Shop ko ye link bhejo. Link 7 din se pehle ek baar use ho sakta hai."
    )
    await _send_owner(mcp, chat_id, reply)
    return {"ok": True, "reply": reply, "url": res["url"], "expires_at": res["expires_at"]}


async def _typed_approve(mcp: Any, bid: str, chat_id: str, sender_id: str) -> dict:
    async with session_scope() as s:
        pending = await pending_campaigns(s, bid)
        if len(pending) != 1:
            reply = (
                "Koi pending campaign nahi hai."
                if not pending
                else "Ek se zyada campaigns pending hain — button se approve karein."
            )
            await log_audit(
                s,
                bid,
                "campaign.approve_ambiguous",
                actor_type="owner",
                actor_id=sender_id,
                details={"pending": len(pending)},
            )
            await _send_owner(mcp, chat_id, reply)
            return {"ok": False, "reply": reply}
        campaign_id = pending[0].id
    return await _approve_and_send(
        mcp, bid, chat_id, sender_id, campaign_id, via="text"
    )


async def _typed_reject(mcp: Any, bid: str, chat_id: str, sender_id: str) -> dict:
    async with session_scope() as s:
        pending = await pending_campaigns(s, bid)
        if len(pending) != 1:
            reply = (
                "Koi pending campaign nahi hai."
                if not pending
                else "Ek se zyada campaigns pending hain — button se reject karein."
            )
            await _send_owner(mcp, chat_id, reply)
            return {"ok": False, "reply": reply}
        campaign = pending[0]
        campaign.status = "expired"
        await log_audit(
            s,
            bid,
            "campaign.rejected",
            actor_type="owner",
            actor_id=sender_id,
            entity_type="campaign",
            entity_id=campaign.id,
        )
        reply = "Campaign reject kar diya gaya."
        log_event(
            "owner_approval",
            business_id=bid,
            campaign_id=campaign.id,
            action="cancel",
            via="text",
        )
    await _send_owner(mcp, chat_id, reply)
    return {"ok": True, "reply": reply}

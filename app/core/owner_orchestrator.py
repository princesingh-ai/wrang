"""Owner assistant flow: allowlist, approval buttons/typed approval, P1 loop, audit."""

import re
import time
from typing import Any

from sqlalchemy import select

from app.channels.base import InboundMessage, action_button
from app.config import get_settings
from app.core import owner_import, owner_tools
from app.core.approval_gate import pending_campaigns, record_approval
from app.core.audit import log_audit
from app.core.intents import (
    is_campaign_selection_request,
    is_full_list_query,
    is_greeting,
    is_noise_text,
    is_summary_query,
    parse_draft_overdue_query,
    parse_overdue_query,
)
from app.core.owner_cards import (
    format_draft_card,
    format_link_commands,
    format_overdue_invoice_list,
    format_overdue_shop_list,
    format_preapproval_warning,
    format_selection_prompt,
    format_send_result,
    format_summary_card,
    format_terms_prompt,
    parse_custom_terms,
)
from app.core.router import owner_for_telegram
from app.llm.orchestrator_loop import run_owner_loop
from app.models import Business, Campaign, CampaignTarget, Interaction, Shop, Transaction
from app.models.base import utcnow
from app.models.db import session_scope
from app.obs.logging import log_event
from app.obs.sentry import set_scope_tags
from app.obs.timing import recent_latency_summary
from app.services.credit_score import recompute_shop_score
from app.services.shop_links import (
    is_linked_telegram_chat_id,
    normalize_command,
    resolve_shop,
)
from mcp_servers.common.ordering import amount_key, overdueness_key

APPROVE_WORDS = {"approve", "approved", "haan", "ha", "yes", "ok", "ok approve"}
REJECT_WORDS = {"reject", "rejected", "cancel", "no", "nahi"}
PLAIN_TERMS = {"type": "plain", "discount_pct": 0, "deadline_days": 7}
TERM_CHOICES = {
    "plain": PLAIN_TERMS,
    "discount_2_3": {"type": "discount", "discount_pct": 2, "deadline_days": 3},
    "discount_2_7": {"type": "discount", "discount_pct": 2, "deadline_days": 7},
}


GREETING_REPLY = (
    "Namaste! Kaise help karun? Outstanding, shop score ya campaign "
    "ke liye pooch sakte hain."
)
USAGE_REPLY = (
    "Commands: /link <shop>, /score <shop>, /template, /import, "
    "/addshop, /debug_latency. Ya seedha sawal poochein."
)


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


def _owner_state_text(chat_id: str) -> str:
    return f"owner_state:{chat_id}"


async def _load_owner_state(bid: str, chat_id: str) -> dict[str, Any] | None:
    async with session_scope() as s:
        row = (
            await s.execute(
                select(Interaction)
                .where(
                    Interaction.business_id == bid,
                    Interaction.channel == "telegram_owner",
                    Interaction.role == "owner",
                    Interaction.direction == "internal",
                    Interaction.text == _owner_state_text(chat_id),
                )
                .order_by(Interaction.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        state = (row.meta_json or {}).get("state")
        if not isinstance(state, dict) or not state:
            return None
        updated = float(state.get("updated_at_epoch") or 0)
        if updated and time.time() - updated > 3600:
            return None
        return state


async def _save_owner_state(bid: str, chat_id: str, state: dict[str, Any] | None) -> None:
    async with session_scope() as s:
        row = (
            await s.execute(
                select(Interaction)
                .where(
                    Interaction.business_id == bid,
                    Interaction.channel == "telegram_owner",
                    Interaction.role == "owner",
                    Interaction.direction == "internal",
                    Interaction.text == _owner_state_text(chat_id),
                )
                .order_by(Interaction.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        payload = {
            "state": state,
            "updated_at": utcnow().isoformat(),
        }
        if state is not None:
            state = {**state, "updated_at_epoch": time.time()}
            payload["state"] = state
        if row is None:
            s.add(
                Interaction(
                    business_id=bid,
                    channel="telegram_owner",
                    direction="internal",
                    role="owner",
                    text=_owner_state_text(chat_id),
                    meta_json=payload,
                )
            )
        else:
            row.meta_json = payload
            row.created_at = utcnow()


async def _reply_owner(
    mcp: Any,
    bid: str,
    chat_id: str,
    text: str,
    *,
    actions: list[dict] | None = None,
    tool_calls: list[dict] | None = None,
    used_fast_path: bool = True,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    actions = actions or []
    tool_calls = tool_calls or []
    async with session_scope() as s:
        s.add(
            Interaction(
                business_id=bid,
                channel="telegram_owner",
                direction="outbound",
                role="owner",
                text=text,
                meta_json={
                    "tool_calls": tool_calls,
                    "actions": actions,
                    "used_fast_path": used_fast_path,
                },
            )
        )
    await _send_owner(mcp, chat_id, text, actions or None)
    result: dict[str, Any] = {
        "ok": True,
        "reply": text,
        "actions": actions,
        "tool_calls": tool_calls,
        "fallback_used": False,
        "used_fast_path": used_fast_path,
    }
    if extra:
        result.update(extra)
    return result


def _mark_fast(res: dict[str, Any]) -> dict[str, Any]:
    res.setdefault("used_fast_path", True)
    res.setdefault("tool_calls", [])
    return res


def _ordered_overdue_shops(
    summary: dict[str, Any], mode: str = "overdue", *, only_overdue: bool = True
) -> list[dict[str, Any]]:
    shops = list(summary.get("overdue_shops") or summary.get("top_overdue_shops") or [])
    if only_overdue:
        shops = [s for s in shops if int(s.get("days_overdue") or 0) > 0]
    key = amount_key if mode == "amount" else overdueness_key
    shops.sort(key=key)
    return shops


async def _summary_tool_call(mcp: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    args: dict[str, Any] = {}
    res = await mcp.call("ledger", "get_business_summary", args)
    return res, {"tool": "get_business_summary", "args": args, "result": res}


async def _reply_summary(
    *, mcp: Any, bid: str, chat_id: str, used_fast_path: bool = True
) -> dict[str, Any]:
    res, tool_call = await _summary_tool_call(mcp)
    if not res.get("ok"):
        reply = "Abhi data load nahi ho paya. Kripya thodi der baad dobara try karein."
        return await _reply_owner(
            mcp,
            bid,
            chat_id,
            reply,
            tool_calls=[tool_call],
            used_fast_path=used_fast_path,
        )
    reply, actions = format_summary_card(res)
    return await _reply_owner(
        mcp,
        bid,
        chat_id,
        reply,
        actions=actions,
        tool_calls=[tool_call],
        used_fast_path=used_fast_path,
    )


async def _reply_overdue_shops(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    limit: int | None,
    mode: str = "overdue",
    used_fast_path: bool = True,
) -> dict[str, Any]:
    res, tool_call = await _summary_tool_call(mcp)
    if not res.get("ok"):
        reply = "Abhi data load nahi ho paya. Kripya thodi der baad dobara try karein."
        return await _reply_owner(
            mcp,
            bid,
            chat_id,
            reply,
            tool_calls=[tool_call],
            used_fast_path=used_fast_path,
        )
    shops = _ordered_overdue_shops(res, mode)
    reply = format_overdue_shop_list(shops, limit=limit, mode=mode)
    selected = shops[:limit] if limit is not None else shops
    shop_ids = [str(s["shop_id"]) for s in selected if s.get("shop_id")]
    if shop_ids:
        await _save_owner_state(
            bid,
            chat_id,
            {
                "kind": "campaign_select",
                "stage": "pending_selection",
                "shop_ids": shop_ids,
                "mode": mode,
                "limit": limit,
            },
        )
    return await _reply_owner(
        mcp,
        bid,
        chat_id,
        reply,
        tool_calls=[tool_call],
        used_fast_path=used_fast_path,
    )


async def _reply_full_list(
    *, mcp: Any, bid: str, chat_id: str, used_fast_path: bool = True
) -> dict[str, Any]:
    args = {"limit": 200}
    res = await mcp.call("ledger", "get_outstanding", args)
    tool_call = {"tool": "get_outstanding", "args": args, "result": res}
    if not res.get("ok"):
        reply = "Abhi data load nahi ho paya. Kripya thodi der baad dobara try karein."
    else:
        reply = format_overdue_invoice_list(res)
    return await _reply_owner(
        mcp,
        bid,
        chat_id,
        reply,
        tool_calls=[tool_call],
        used_fast_path=used_fast_path,
    )


async def _campaign_link_status(
    bid: str, campaign_id: str
) -> tuple[int, int, list[str], list[str]]:
    async with session_scope() as s:
        rows = (
            await s.execute(
                select(Shop.id, Shop.name, Shop.telegram_chat_id)
                .join(CampaignTarget, CampaignTarget.shop_id == Shop.id)
                .where(
                    CampaignTarget.campaign_id == campaign_id,
                    Shop.business_id == bid,
                )
            )
        ).all()
    unlinked = [
        str(name) for _, name, chat_id in rows if not is_linked_telegram_chat_id(chat_id)
    ]
    linked = len(rows) - len(unlinked)
    all_names = [str(name) for _, name, _ in rows]
    return linked, len(rows), unlinked, all_names


async def _campaign_shop_ids(bid: str, campaign_id: str) -> list[str]:
    async with session_scope() as s:
        rows = (
            await s.execute(
                select(CampaignTarget.shop_id)
                .join(Shop, Shop.id == CampaignTarget.shop_id)
                .where(
                    CampaignTarget.campaign_id == campaign_id,
                    Shop.business_id == bid,
                )
            )
        ).scalars().all()
    return [str(x) for x in rows]


async def _create_draft_reply(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    shop_ids: list[str],
    terms: dict[str, Any],
    used_fast_path: bool = True,
) -> dict[str, Any]:
    args = {"shop_ids": shop_ids, "terms": terms}
    res = await mcp.call("campaigns", "draft_campaign", args)
    tool_call = {"tool": "draft_campaign", "args": args, "result": res}
    if not res.get("ok"):
        reply = f"Draft nahi bana: {res.get('error', 'unknown error')}"
        await _send_owner(mcp, chat_id, reply)
        return {
            "ok": False,
            "reply": reply,
            "actions": [],
            "tool_calls": [tool_call],
            "fallback_used": False,
            "used_fast_path": used_fast_path,
        }
    if not res.get("terms"):
        res["terms"] = terms
    reply, actions = format_draft_card(res)
    cid = str(res.get("campaign_id") or "")
    await _save_owner_state(
        bid,
        chat_id,
        {
            "kind": "campaign_draft",
            "stage": "draft_ready",
            "campaign_id": cid,
            "shop_ids": list(shop_ids),
            "terms": res.get("terms") or terms,
        },
    )
    return await _reply_owner(
        mcp,
        bid,
        chat_id,
        reply,
        actions=actions,
        tool_calls=[tool_call],
        used_fast_path=used_fast_path,
        extra={"campaign_id": cid, "draft": res},
    )


async def _approve_or_warn(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    sender_id: str,
    campaign_id: str,
    via: str,
    force: bool = False,
) -> dict[str, Any]:
    if not force:
        _, total, unlinked, _ = await _campaign_link_status(bid, campaign_id)
        if total and unlinked:
            text, actions = format_preapproval_warning(len(unlinked), total, campaign_id)
            return await _reply_owner(
                mcp,
                bid,
                chat_id,
                text,
                actions=actions,
                used_fast_path=True,
                extra={"needs_confirmation": True, "campaign_id": campaign_id},
            )
    return await _approve_and_send(mcp, bid, chat_id, sender_id, campaign_id, via=via)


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
        return _mark_fast(
            await owner_import.handle_owner_document(
                mcp=mcp,
                bid=bid,
                chat_id=chat_id,
                sender_id=sender_id,
                inbound=inbound,
            )
        )

    command, command_arg = normalize_command(text)
    if inbound.action is None and command == "/start":
        return _mark_fast(await _reply_owner(mcp, bid, chat_id, GREETING_REPLY))
    if inbound.action is None and command == "/debug_latency":
        if settings.env != "dev":
            reply = "Yeh command dev-only hai."
        else:
            reply = recent_latency_summary()
        await _send_owner(mcp, chat_id, reply)
        return _mark_fast({"ok": True, "reply": reply})
    if inbound.action is None and command == "/link":
        return _mark_fast(
            await _handle_link_command(
                mcp=mcp,
                bid=bid,
                chat_id=chat_id,
                sender_id=sender_id,
                query=command_arg,
            )
        )
    if inbound.action is None and command == "/template":
        return _mark_fast(await owner_tools.handle_template(mcp=mcp, chat_id=chat_id))
    if inbound.action is None and command == "/score":
        return _mark_fast(
            await owner_tools.handle_score(
                mcp=mcp, bid=bid, chat_id=chat_id, query=command_arg
            )
        )
    if inbound.action is None and command == "/score_override":
        return _mark_fast(
            await owner_tools.handle_score_override(
                mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id, arg=command_arg
            )
        )
    if inbound.action is None and command == "/score_reset":
        return _mark_fast(
            await owner_tools.handle_score_reset(
                mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id, query=command_arg
            )
        )
    if inbound.action is None and command == "/import":
        return _mark_fast(
            await owner_tools.handle_import_list(
                mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id, arg=command_arg
            )
        )
    if inbound.action is None and (
        command == "/addshop" or re.match(r"^naya\s+shop\s*:", text, re.IGNORECASE)
    ):
        arg = command_arg if command == "/addshop" else text
        return _mark_fast(
            await owner_tools.handle_addshop(
                mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id, arg=arg
            )
        )
    if inbound.action is None and command:
        return _mark_fast(await _reply_owner(mcp, bid, chat_id, USAGE_REPLY))

    action = _parse_action(inbound.action or "")
    if action is not None:
        return _mark_fast(
            await _handle_action(
                mcp=mcp,
                bid=bid,
                chat_id=chat_id,
                sender_id=sender_id,
                action=action[0],
                entity_id=action[1],
                business_name=business_name,
            )
        )

    if inbound.action is None and is_noise_text(text):
        return {
            "ok": True,
            "reply": "",
            "actions": [],
            "tool_calls": [],
            "fallback_used": False,
            "used_fast_path": True,
            "ignored": True,
        }

    normalized = text.lower().strip(" .!")
    if normalized in owner_import.TYPE_CHOICES:
        pending = await owner_import.latest_awaiting_type(bid)
        if pending is not None:
            return _mark_fast(
                await owner_import.handle_type_choice(
                    mcp=mcp,
                    bid=bid,
                    chat_id=chat_id,
                    sender_id=sender_id,
                    pending=pending,
                    import_type=owner_import.TYPE_CHOICES[normalized],
                )
            )
    if normalized in APPROVE_WORDS:
        return _mark_fast(
            await _typed_approve(mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id)
        )
    if normalized in REJECT_WORDS:
        return _mark_fast(
            await _typed_reject(mcp=mcp, bid=bid, chat_id=chat_id, sender_id=sender_id)
        )

    state = await _load_owner_state(bid, chat_id)
    if state is not None and inbound.action is None:
        shop_ids = [str(x) for x in (state.get("shop_ids") or [])]
        if state.get("stage") == "awaiting_custom_terms":
            terms = parse_custom_terms(text)
            if terms is not None and shop_ids:
                return await _create_draft_reply(
                    mcp=mcp,
                    bid=bid,
                    chat_id=chat_id,
                    shop_ids=shop_ids,
                    terms=terms,
                )
            reply = "Custom terms bhejein, jaise `2% 5 din` ya `plain 7 din`."
            return _mark_fast(await _reply_owner(mcp, bid, chat_id, reply))
        if state.get("stage") == "choose_terms" and shop_ids:
            typed_terms = parse_custom_terms(text)
            if typed_terms is not None and not is_summary_query(text):
                return await _create_draft_reply(
                    mcp=mcp,
                    bid=bid,
                    chat_id=chat_id,
                    shop_ids=shop_ids,
                    terms=typed_terms,
                )

    if is_summary_query(text):
        return await _reply_summary(mcp=mcp, bid=bid, chat_id=chat_id)

    if is_full_list_query(text):
        return await _reply_full_list(mcp=mcp, bid=bid, chat_id=chat_id)

    overdue_query = parse_overdue_query(text)
    if overdue_query is not None:
        return await _reply_overdue_shops(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            limit=overdue_query["limit"],
            mode=overdue_query["mode"],
        )

    draft_query = parse_draft_overdue_query(text)
    if draft_query is not None:
        summary_res, summary_call = await _summary_tool_call(mcp)
        if not summary_res.get("ok"):
            reply = "Abhi data load nahi ho paya. Kripya thodi der baad dobara try karein."
            return await _reply_owner(
                mcp, bid, chat_id, reply, tool_calls=[summary_call]
            )
        shops = _ordered_overdue_shops(summary_res, draft_query["mode"])
        shops = shops[: int(draft_query["limit"])]
        shop_ids = [str(s["shop_id"]) for s in shops if s.get("shop_id")]
        if not shop_ids:
            reply = "Koi overdue shop nahi hai."
            return _mark_fast(
                await _reply_owner(mcp, bid, chat_id, reply, tool_calls=[summary_call])
            )
        terms = draft_query.get("terms") or dict(PLAIN_TERMS)
        return await _create_draft_reply(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            shop_ids=shop_ids,
            terms=terms,
        )

    if is_campaign_selection_request(text):
        state = await _load_owner_state(bid, chat_id)
        pending_ids = (
            [str(x) for x in (state.get("shop_ids") or [])]
            if state is not None
            and state.get("stage") in ("pending_selection", "choose_terms")
            else []
        )
        if pending_ids:
            await _save_owner_state(
                bid,
                chat_id,
                {
                    "kind": "campaign_draft",
                    "stage": "choose_terms",
                    "shop_ids": pending_ids,
                    "terms": None,
                    "source": "selection",
                },
            )
            reply, actions = format_terms_prompt()
            return await _reply_owner(
                mcp, bid, chat_id, reply, actions=actions
            )
        summary_res, summary_call = await _summary_tool_call(mcp)
        if not summary_res.get("ok"):
            reply = "Abhi data load nahi ho paya. Kripya thodi der baad dobara try karein."
            return await _reply_owner(
                mcp, bid, chat_id, reply, tool_calls=[summary_call]
            )
        shops = list(summary_res.get("overdue_shops") or [])
        total_shops = len(shops)
        overdue_shops = len([s for s in shops if int(s.get("days_overdue") or 0) > 0])
        await _save_owner_state(
            bid,
            chat_id,
            {
                "kind": "campaign_select",
                "stage": "select_shops",
                "total_shops": total_shops,
                "overdue_shops": overdue_shops,
            },
        )
        reply, actions = format_selection_prompt(total_shops, overdue_shops)
        return await _reply_owner(
            mcp,
            bid,
            chat_id,
            reply,
            actions=actions,
            tool_calls=[summary_call],
        )

    if is_greeting(text):
        return await _reply_owner(mcp, bid, chat_id, GREETING_REPLY)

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

    draft_result = None
    for tool_call in reversed(result.tool_calls):
        if not str(tool_call.get("tool", "")).endswith("draft_campaign"):
            continue
        tool_result = tool_call.get("result")
        if isinstance(tool_result, dict) and tool_result.get("drafts"):
            draft_result = tool_result
            draft_args = tool_call.get("args") or {}
            draft_result.setdefault("terms", draft_args.get("terms") or {})
            break

    actions: list[dict] = []
    if draft_result is not None:
        card_text, actions = format_draft_card(draft_result)
        reply = ("\n".join(warnings) + "\n\n" + card_text) if warnings else card_text
        cid = str(draft_result.get("campaign_id") or "")
        shop_ids: list[str] = []
        for tool_call in result.tool_calls:
            if not str(tool_call.get("tool", "")).endswith("draft_campaign"):
                continue
            raw_ids = (tool_call.get("args") or {}).get("shop_ids")
            if isinstance(raw_ids, list):
                shop_ids = [str(x) for x in raw_ids]
        await _save_owner_state(
            bid,
            chat_id,
            {
                "kind": "campaign_draft",
                "stage": "draft_ready",
                "campaign_id": cid,
                "shop_ids": shop_ids,
                "terms": draft_result.get("terms") or {},
            },
        )

    async with session_scope() as s:
        pending = await pending_campaigns(s, bid)
        pending_ids = [c.id for c in pending]
        created_draft = draft_result is not None or any(
            str(tc.get("tool", "")).endswith("draft_campaign") for tc in result.tool_calls
        )
        if draft_result is None and len(pending_ids) == 1 and (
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
        "used_fast_path": False,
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
        reply = format_send_result(send_res)
        await _save_owner_state(bid, chat_id, None)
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
    return {
        "ok": bool(send_res.get("ok")),
        "reply": reply,
        "send_result": send_res,
        "used_fast_path": True,
    }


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
    if action == "top_overdue":
        return await _reply_overdue_shops(
            mcp=mcp, bid=bid, chat_id=chat_id, limit=5, mode="overdue"
        )
    if action == "all_overdue":
        return await _reply_overdue_shops(
            mcp=mcp, bid=bid, chat_id=chat_id, limit=None, mode="overdue"
        )
    if action == "full_list":
        return await _reply_full_list(mcp=mcp, bid=bid, chat_id=chat_id)
    if action == "campaign_select":
        summary_res, summary_call = await _summary_tool_call(mcp)
        if entity_id == "top5":
            chosen = _ordered_overdue_shops(summary_res, "overdue")[:5]
        elif entity_id == "overdue":
            chosen = _ordered_overdue_shops(summary_res, "overdue")
        else:
            chosen = _ordered_overdue_shops(summary_res, "overdue", only_overdue=False)
        shop_ids = [str(s["shop_id"]) for s in chosen if s.get("shop_id")]
        if not shop_ids:
            reply = "Koi shop outstanding nahi hai."
            await _save_owner_state(bid, chat_id, None)
            return await _reply_owner(
                mcp, bid, chat_id, reply, tool_calls=[summary_call]
            )
        await _save_owner_state(
            bid,
            chat_id,
            {
                "kind": "campaign_draft",
                "stage": "choose_terms",
                "shop_ids": shop_ids,
                "terms": None,
                "source": "selection",
            },
        )
        reply, actions = format_terms_prompt()
        return await _reply_owner(
            mcp,
            bid,
            chat_id,
            reply,
            actions=actions,
            tool_calls=[summary_call],
        )
    if action == "campaign_terms":
        state = await _load_owner_state(bid, chat_id)
        shop_ids = [str(x) for x in ((state or {}).get("shop_ids") or [])]
        if entity_id == "custom":
            await _save_owner_state(
                bid,
                chat_id,
                {
                    "kind": "campaign_draft",
                    "stage": "awaiting_custom_terms",
                    "shop_ids": shop_ids,
                    "terms": None,
                },
            )
            reply = "Custom terms bhejein, jaise `2% 5 din` ya `plain 7 din`."
            return await _reply_owner(mcp, bid, chat_id, reply)
        terms = TERM_CHOICES.get(entity_id)
        if terms is None:
            reply = "Terms choice samajh nahi aaya."
            return await _reply_owner(mcp, bid, chat_id, reply)
        if not shop_ids:
            reply = "Pehle shops select karein: 'Bhejo message inhe' bhejein."
            return await _reply_owner(mcp, bid, chat_id, reply)
        return await _create_draft_reply(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            shop_ids=shop_ids,
            terms=dict(terms),
        )
    if action == "campaign_cancel":
        await _save_owner_state(bid, chat_id, None)
        reply = "Campaign cancel kar diya."
        return await _reply_owner(mcp, bid, chat_id, reply)
    if action == "edit_terms":
        shop_ids = await _campaign_shop_ids(bid, entity_id)
        if not shop_ids:
            reply = "Campaign nahi mila."
            return await _reply_owner(mcp, bid, chat_id, reply)
        await _save_owner_state(
            bid,
            chat_id,
            {
                "kind": "campaign_draft",
                "stage": "choose_terms",
                "campaign_id": entity_id,
                "shop_ids": shop_ids,
                "terms": None,
            },
        )
        reply, actions = format_terms_prompt()
        return await _reply_owner(mcp, bid, chat_id, reply, actions=actions)
    if action == "show_links":
        _, _, unlinked, _ = await _campaign_link_status(bid, entity_id)
        reply = format_link_commands(unlinked)
        return await _reply_owner(mcp, bid, chat_id, reply)
    if action == "approve":
        return await _approve_or_warn(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            sender_id=sender_id,
            campaign_id=entity_id,
            via="button",
        )
    if action == "approve_anyway":
        return await _approve_or_warn(
            mcp=mcp,
            bid=bid,
            chat_id=chat_id,
            sender_id=sender_id,
            campaign_id=entity_id,
            via="button",
            force=True,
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
        await _save_owner_state(bid, chat_id, None)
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
    return await _approve_or_warn(
        mcp=mcp,
        bid=bid,
        chat_id=chat_id,
        sender_id=sender_id,
        campaign_id=campaign_id,
        via="text",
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
    await _save_owner_state(bid, chat_id, None)
    return {"ok": True, "reply": reply}

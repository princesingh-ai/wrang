import asyncio
import re
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.api import webhooks_telegram
from app.channels.base import InboundMessage
from app.config import Settings
from app.core.approval_gate import record_approval
from app.core.owner_cards import (
    format_draft_card,
    format_overdue_invoice_list,
    format_preapproval_warning,
    format_selection_prompt,
    format_send_result,
    format_summary_card,
    format_terms_prompt,
)
from app.core.owner_orchestrator import handle_owner_message
from app.core.telegram_queue import (
    enqueue_inbound,
    reset_telegram_queue,
    wait_telegram_idle,
)
from app.mcp_client import MCPClient
from app.models import Campaign, CampaignTarget, Shop
from app.models.base import utcnow
from app.models.db import session_scope
from app.obs.timing import (
    add_llm_ms,
    add_mcp_ms,
    recent_latency_summary,
    record_owner_turn,
    reset_turn_timings,
    turn_timing,
)
from app.services.shop_links import is_linked_telegram_chat_id
from mcp_servers.common.money import format_inr, format_inr_compact
from mcp_servers.common.ordering import amount_key, overdueness_key
from scripts.seed import seed_business


class NoLLM:
    async def complete(self, *args, **kwargs):
        raise AssertionError("LLM must not be called on deterministic owner fast path")


class RecordingMCP:
    def __init__(self, handler=None):
        self.calls: list[tuple[str, str, dict]] = []
        self.handler = handler

    async def call(self, server, tool, args):
        args = args or {}
        self.calls.append((server, tool, args))
        if self.handler is not None:
            return await self.handler(server, tool, args)
        return {"ok": True}


def _owner(text: str, *, action: str | None = None) -> InboundMessage:
    return InboundMessage(
        channel="telegram_owner",
        business_id="biz_demo",
        chat_id="12345",
        sender_id="12345",
        role="owner",
        text=text,
        action=action,
    )


def test_owner_card_formatting_and_buttons():
    assert format_inr(267840) == "₹2,67,840"
    assert format_inr_compact(38000) == "₹38k"

    text, actions = format_summary_card(
        {
            "total_outstanding": 267840,
            "count": 18,
            "shop_count": 15,
            "buckets": {"0-15": 10000, "16-30": 20000, "31-60": 30000, "60+": 40000},
            "top_overdue_shops": [{"name": "Gupta", "outstanding": 38000, "days_overdue": 28}],
            "recovered_this_week": 64160,
        }
    )
    lines = text.splitlines()
    assert lines[0] == "📋 Pending: ₹2,67,840 (18 invoices, 15 shops)"
    assert "0–15d: ₹10,000" in lines[1] and "60+d: ₹40,000" in lines[1]
    assert "Top overdue: Gupta ₹38k (28d)" in text
    assert "Recovered this week: ₹64,160" in text
    assert [a["label"] for a in actions] == ["Top 5 overdue", "All overdue", "Full list"]

    drafts = [
        {
            "name": f"Shop {idx}",
            "label": "Risky",
            "days_overdue": 70,
            "linked": False,
            "math": {"original": 20000, "discount": 0, "payable": 20000},
        }
        for idx in range(1, 4)
    ]
    drafts += [
        {
            "name": f"Shop {idx}",
            "label": "Okay",
            "days_overdue": 22,
            "linked": False,
            "math": {"original": 5000, "discount": 0, "payable": 5000},
        }
        for idx in range(4, 6)
    ]
    draft_text, draft_actions = format_draft_card(
        {
            "campaign_id": "cmp_1",
            "terms": {"type": "plain", "discount_pct": 0, "deadline_days": 7},
            "drafts": drafts,
        }
    )
    assert "5 shops — ₹70,000 — deadline 7 din — 0 linked" in draft_text
    assert "₹20,000" in draft_text and "- 0%" not in draft_text and "= 0" not in draft_text
    assert "Risky" in draft_text and "70d overdue" in draft_text and "not linked" in draft_text
    assert [a["label"] for a in draft_actions] == ["Approve", "Edit terms", "Cancel"]

    selection_text, selection_actions = format_selection_prompt(18, 13)
    assert "Kis shops" in selection_text
    assert [a["label"] for a in selection_actions] == [
        "Top 5 overdue",
        "All 18",
        "Overdue 13",
        "Cancel",
    ]
    _, terms_actions = format_terms_prompt()
    assert [a["label"] for a in terms_actions] == [
        "Plain request",
        "2% / 3 din",
        "2% / 7 din",
        "Custom",
    ]
    warning_text, warning_actions = format_preapproval_warning(5, 5, "cmp_1")
    assert warning_text == (
        "⚠️ 5/5 shops not linked to Telegram. Approve anyway to save draft?"
    )
    assert [a["label"] for a in warning_actions] == [
        "Approve",
        "Cancel",
        "Show /link commands",
    ]

    unlinked = ["Sood Enterprises", "Mehra Store", "Verma Traders", "Arora Traders", "Khanna"]
    result = format_send_result(
        {
            "sent_count": 0,
            "failed_shops": [
                {"name": name, "reason": "telegram_not_linked"} for name in unlinked
            ],
        }
    )
    assert result == (
        "❌ 0 sent, 5 not linked to Telegram.\n"
        f"Unlinked: {', '.join(unlinked)}\n"
        "Link karne ke liye bhejein: /link Sood Enterprises (ya har shop ka /link)."
    )


async def test_placeholder_ids_and_seed_defaults_are_unlinked(db_env):
    assert not is_linked_telegram_chat_id(None)
    assert not is_linked_telegram_chat_id(900000001)
    assert not is_linked_telegram_chat_id(12345)
    assert not is_linked_telegram_chat_id(999999999)
    assert is_linked_telegram_chat_id(7000000001)

    async with session_scope() as s:
        await seed_business(s, "biz_null", "Null Co", [12345])
        await seed_business(
            s,
            "biz_dev_shop",
            "Dev Shop Co",
            [12345],
            dev_shop_chat_id=7000000009,
            dev_shop_name="Gupta Electricals",
        )
        default_shops = (
            await s.execute(select(Shop).where(Shop.business_id == "biz_null"))
        ).scalars().all()
        dev_shops = (
            await s.execute(select(Shop).where(Shop.business_id == "biz_dev_shop"))
        ).scalars().all()
    assert len(default_shops) == 15
    assert all(shop.telegram_chat_id is None for shop in default_shops)
    linked = [shop for shop in dev_shops if shop.telegram_chat_id is not None]
    assert [(shop.name, shop.telegram_chat_id) for shop in linked] == [
        ("Gupta Electricals", 7000000009)
    ]


async def test_summary_fast_path_skips_llm_and_records_timing(db_env):
    summary_payload = {
        "ok": True,
        "total_outstanding": 267840,
        "count": 18,
        "shop_count": 15,
        "buckets": {"0-15": 10000, "16-30": 20000, "31-60": 30000, "60+": 40000},
        "top_overdue_shops": [{"name": "Gupta", "outstanding": 38000, "days_overdue": 28}],
        "overdue_shops": [{"name": "Gupta", "outstanding": 38000, "days_overdue": 28}],
        "recovered_this_week": 64160,
    }

    async def handler(server, tool, args):
        if server == "ledger" and tool == "get_business_summary":
            return summary_payload
        return {"ok": True}

    mcp = RecordingMCP(handler)
    res = await handle_owner_message(
        mcp=mcp, llm=NoLLM(), inbound=_owner("Kitne payments baki hai")
    )
    assert res["ok"] and res["used_fast_path"] is True
    assert res["reply"].startswith("📋 Pending: ₹2,67,840 (18 invoices, 15 shops)")
    assert [a["label"] for a in res["actions"]] == [
        "Top 5 overdue",
        "All overdue",
        "Full list",
    ]
    assert mcp.calls[0][:2] == ("ledger", "get_business_summary")

    reset_turn_timings()
    with turn_timing() as timing:
        add_mcp_ms(12.0)
        add_llm_ms(34.0)
    row = record_owner_turn(
        update_id=1,
        chat_id="12345",
        tool_calls=1,
        used_fast_path=True,
        mcp_ms=timing.mcp_ms,
        llm_ms=timing.llm_ms,
        db_ms=5.0,
        turn_ms=50.0,
    )
    assert row["update_id"] == 1 and row["chat_id"] == "12345"
    assert row["mcp_ms"] == 12.0 and row["llm_ms"] == 34.0
    text = recent_latency_summary()
    assert "fast-path 1/1" in text and "mcp p95=12ms" in text
    reset_turn_timings()

    debug = await handle_owner_message(mcp=mcp, llm=NoLLM(), inbound=_owner("/debug_latency"))
    assert debug["ok"] and debug["used_fast_path"] is True
    assert mcp.calls[-1][1] == "send_outbound"


async def test_punctuation_race_yields_one_summary_and_no_data_load_error(db_env):
    summary_payload = {
        "ok": True,
        "total_outstanding": 267840,
        "count": 18,
        "shop_count": 15,
        "buckets": {"0-15": 10000, "16-30": 20000, "31-60": 30000, "60+": 40000},
        "top_overdue_shops": [{"name": "Gupta", "outstanding": 38000, "days_overdue": 28}],
        "overdue_shops": [{"name": "Gupta", "outstanding": 38000, "days_overdue": 28}],
        "recovered_this_week": 64160,
    }
    sends: list[dict] = []

    async def handler(server, tool, args):
        if server == "ledger" and tool == "get_business_summary":
            return summary_payload
        if server == "messaging" and tool == "send_outbound":
            sends.append(args)
            return {"ok": True}
        return {"ok": True}

    mcp = RecordingMCP(handler)
    responses: list[dict] = []

    async def processor(role, inbound, callback_ids):
        responses.append(
            await handle_owner_message(mcp=mcp, llm=NoLLM(), inbound=inbound)
        )

    reset_telegram_queue()
    try:
        enqueue_inbound(
            role="owner",
            inbound=_owner("Kitne payments baki hai"),
            processor=processor,
        )
        enqueue_inbound(role="owner", inbound=_owner("?"), processor=processor)
        assert await wait_telegram_idle(timeout=3)
    finally:
        reset_telegram_queue()
    assert len(responses) == 1
    assert len(sends) == 1
    assert sends[0]["text"].startswith("📋 Pending: ₹2,67,840")
    assert "data load nahi ho paya" not in sends[0]["text"].lower()

    noise_mcp = RecordingMCP()
    ignored = await handle_owner_message(
        mcp=noise_mcp, llm=NoLLM(), inbound=_owner("?")
    )
    assert ignored["ok"] and ignored["ignored"] is True
    assert noise_mcp.calls == []


async def test_selection_consistency_between_summary_and_draft(db_env, mcp_client):
    async with mcp_client() as mcp:
        summary = await mcp.call("ledger", "get_business_summary", {})
        assert summary["ok"]
        expected_top = [
            s["name"]
            for s in sorted(summary["overdue_shops"], key=overdueness_key)[:5]
        ]
        assert expected_top == [
            s["name"] for s in summary["top_overdue_shops"]
        ]
        expected_amount = [
            s["name"]
            for s in sorted(summary["overdue_shops"], key=amount_key)
            if int(s.get("days_overdue") or 0) > 0
        ][:5]
        assert expected_amount != expected_top

        overview = await handle_owner_message(
            mcp=mcp, llm=NoLLM(), inbound=_owner("overview")
        )
        assert overview["reply"].startswith("📋 Pending: ₹2,74,000")
        assert expected_top[0] in overview["reply"].splitlines()[2]

        draft = await handle_owner_message(
            mcp=mcp, llm=NoLLM(), inbound=_owner("draft 5 overdue")
        )
        assert draft["used_fast_path"] is True and draft["campaign_id"]
        assert "5 shops —" in draft["reply"]
        names = [
            match.group(1)
            for line in draft["reply"].splitlines()
            if (match := re.match(r"\d+\. (.+?) \(", line))
        ]
        assert names == expected_top

        by_amount = await handle_owner_message(
            mcp=mcp, llm=NoLLM(), inbound=_owner("top 5 by amount")
        )
        assert "order: amount desc, days overdue desc, shop name" in by_amount["reply"]
        amount_names = [
            match.group(1)
            for line in by_amount["reply"].splitlines()
            if (match := re.match(r"\d+\. (.+?) —", line))
        ]
        assert amount_names == expected_amount


async def test_combined_overdue_count_and_terms_draft_in_one_fast_turn(db_env):
    shops = [
        {
            "shop_id": "sh_sood",
            "name": "Sood Enterprises",
            "outstanding": 20000,
            "days_overdue": 70,
            "invoice_count": 1,
        },
        {
            "shop_id": "sh_mehra",
            "name": "Mehra Store",
            "outstanding": 12000,
            "days_overdue": 62,
            "invoice_count": 1,
        },
    ]

    async def handler(server, tool, args):
        if server == "ledger" and tool == "get_business_summary":
            return {
                "ok": True,
                "total_outstanding": 32000,
                "count": 2,
                "shop_count": 2,
                "buckets": {"0-15": 0, "16-30": 0, "31-60": 0, "60+": 32000},
                "top_overdue_shops": shops,
                "overdue_shops": shops,
                "recovered_this_week": 0,
            }
        if server == "campaigns" and tool == "draft_campaign":
            return {
                "ok": True,
                "campaign_id": "cmp_combined",
                "terms": args["terms"],
                "drafts": [
                    {
                        "name": "Sood Enterprises",
                        "label": "Risky",
                        "days_overdue": 70,
                        "linked": False,
                        "math": {"original": 20000, "discount": 400, "payable": 19600},
                    }
                ],
            }
        return {"ok": True}

    mcp = RecordingMCP(handler)
    res = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=_owner("2 overdue\n2% / 3 din"),
    )
    assert res["ok"] and res["used_fast_path"] is True
    draft_calls = [args for _, tool, args in mcp.calls if tool == "draft_campaign"]
    assert draft_calls == [
        {
            "shop_ids": ["sh_sood", "sh_mehra"],
            "terms": {"type": "discount", "discount_pct": 2, "deadline_days": 3},
        }
    ]
    assert "Campaign draft" in res["reply"]


async def test_llm_custom_draft_uses_deterministic_card(db_env):
    class QueueLLM:
        def __init__(self):
            self.outputs = [
                '{"type":"tool_call","tool":"draft_campaign",'
                '"args":{"shop_ids":["sh_1"],"terms":{"type":"plain"}}}',
                '{"type":"final","message":"Draft ready prose."}',
            ]

        async def complete(self, messages, **kwargs):
            return self.outputs.pop(0)

    async def handler(server, tool, args):
        if server == "campaigns" and tool == "draft_campaign":
            return {
                "ok": True,
                "campaign_id": "cmp_llm",
                "terms": {"type": "plain", "discount_pct": 0, "deadline_days": 7},
                "drafts": [
                    {
                        "name": "Gupta Electricals",
                        "label": "Reliable",
                        "days_overdue": 22,
                        "linked": False,
                        "math": {"original": 38000, "discount": 0, "payable": 38000},
                    }
                ],
            }
        return {"ok": True}

    mcp = RecordingMCP(handler)
    res = await handle_owner_message(
        mcp=mcp,
        llm=QueueLLM(),
        inbound=_owner("Gupta ke liye ek custom reminder bana do"),
    )
    assert res["used_fast_path"] is False
    assert res["reply"].startswith("📋 Campaign draft — 1 shops — ₹38,000")
    assert "- 0%" not in res["reply"]
    assert [a["label"] for a in res["actions"]] == ["Approve", "Edit terms", "Cancel"]


async def test_send_campaign_treats_placeholder_chat_id_as_not_linked(db_env, mcp_client):
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Gupta Electricals"))
        ).scalar_one()
        shop.telegram_chat_id = 900000123
        await s.flush()
        shop_id = shop.id
    async with mcp_client() as mcp:
        draft = await mcp.call(
            "campaigns",
            "draft_campaign",
            {"shop_ids": [shop_id], "terms": {"type": "plain"}},
        )
        assert draft["ok"] and draft["drafts"][0]["linked"] is False
        async with session_scope() as s:
            approval = await record_approval(
                s, "biz_demo", draft["campaign_id"], approved_by="12345"
            )
        assert approval["ok"]
        sent = await mcp.call(
            "campaigns", "send_campaign", {"campaign_id": draft["campaign_id"]}
        )
    assert sent["ok"], sent
    assert sent["sent_count"] == 0 and sent["failed"] == 1
    assert sent["failed_shops"] == [
        {"shop_id": shop_id, "name": "Gupta Electricals", "reason": "telegram_not_linked"}
    ]


async def test_pending_campaign_state_continues_across_turns(db_env):
    shops = [
        {
            "shop_id": "sh_sood",
            "name": "Sood Enterprises",
            "outstanding": 20000,
            "days_overdue": 70,
            "invoice_count": 1,
        },
        {
            "shop_id": "sh_mehra",
            "name": "Mehra Store",
            "outstanding": 12000,
            "days_overdue": 62,
            "invoice_count": 1,
        },
    ]
    summary_payload = {
        "ok": True,
        "total_outstanding": 32000,
        "count": 2,
        "shop_count": 2,
        "buckets": {"0-15": 0, "16-30": 0, "31-60": 0, "60+": 32000},
        "top_overdue_shops": shops,
        "overdue_shops": shops,
        "recovered_this_week": 0,
    }

    async def handler(server, tool, args):
        if server == "ledger" and tool == "get_business_summary":
            return summary_payload
        if server == "campaigns" and tool == "draft_campaign":
            return {
                "ok": True,
                "campaign_id": "cmp_state",
                "terms": args["terms"],
                "drafts": [
                    {
                        "name": "Sood Enterprises",
                        "label": "Risky",
                        "days_overdue": 70,
                        "linked": False,
                        "math": {"original": 20000, "discount": 0, "payable": 20000},
                    }
                ],
            }
        return {"ok": True}

    mcp = RecordingMCP(handler)
    first = await handle_owner_message(
        mcp=mcp, llm=NoLLM(), inbound=_owner("Bhejo message inhe")
    )
    assert [a["label"] for a in first["actions"]] == [
        "Top 5 overdue",
        "All 2",
        "Overdue 2",
        "Cancel",
    ]

    selected = await handle_owner_message(
        mcp=mcp, llm=NoLLM(), inbound=_owner("", action="action:campaign_select:top5")
    )
    assert [a["label"] for a in selected["actions"]] == [
        "Plain request",
        "2% / 3 din",
        "2% / 7 din",
        "Custom",
    ]

    drafted = await handle_owner_message(
        mcp=mcp, llm=NoLLM(), inbound=_owner("plain 7 din")
    )
    assert drafted["used_fast_path"] is True
    assert "Campaign draft" in drafted["reply"]
    assert [a["label"] for a in drafted["actions"]] == ["Approve", "Edit terms", "Cancel"]
    draft_calls = [args for srv, tool, args in mcp.calls if tool == "draft_campaign"]
    assert draft_calls
    assert draft_calls[-1]["shop_ids"] == ["sh_sood", "sh_mehra"]
    assert draft_calls[-1]["terms"] == {
        "type": "plain",
        "discount_pct": 0,
        "deadline_days": 7,
    }


async def test_preapproval_warning_and_unlinked_approval_reply(db_env):
    async with session_scope() as s:
        rows = (
            await s.execute(
                select(Shop)
                .where(Shop.business_id == "biz_demo", Shop.telegram_chat_id.is_(None))
                .limit(5)
            )
        ).scalars().all()
        campaign = Campaign(
            business_id="biz_demo",
            agent="collections",
            status="pending_approval",
            target_amount_paise=70000,
            expires_at=utcnow() + timedelta(minutes=60),
        )
        s.add(campaign)
        await s.flush()
        unlinked_names = [shop.name for shop in rows]
        for shop in rows:
            s.add(
                CampaignTarget(
                    campaign_id=campaign.id,
                    shop_id=shop.id,
                    message="Pay now",
                    math_json={},
                )
            )
        cid = campaign.id
    assert len(unlinked_names) == 5

    async def handler(server, tool, args):
        if server == "campaigns" and tool == "send_campaign":
            return {
                "ok": True,
                "sent_count": 0,
                "failed": 5,
                "sent_shops": [],
                "failed_shops": [
                    {"shop_id": f"sh_{idx}", "name": name, "reason": "telegram_not_linked"}
                    for idx, name in enumerate(unlinked_names)
                ],
            }
        return {"ok": True}

    mcp = RecordingMCP(handler)
    warned = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=_owner("", action=f"action:approve:{cid}"),
    )
    assert warned["reply"] == (
        "⚠️ 5/5 shops not linked to Telegram. Approve anyway to save draft?"
    )
    assert [a["label"] for a in warned["actions"]] == [
        "Approve",
        "Cancel",
        "Show /link commands",
    ]
    assert not any(tool == "send_campaign" for _, tool, _ in mcp.calls)
    async with session_scope() as s:
        camp = (await s.execute(select(Campaign).where(Campaign.id == cid))).scalar_one()
        assert camp.status == "pending_approval"

    approved = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=_owner("", action=f"action:approve_anyway:{cid}"),
    )
    assert approved["reply"].startswith("❌ 0 sent, 5 not linked to Telegram.\n")
    assert f"Unlinked: {', '.join(unlinked_names)}" in approved["reply"]
    assert (
        f"Link karne ke liye bhejein: /link {unlinked_names[0]} "
        "(ya har shop ka /link)."
    ) in approved["reply"]

    links = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=_owner("", action=f"action:show_links:{cid}"),
    )
    assert f"/link {unlinked_names[0]}" in links["reply"]


async def test_immediate_ack_is_edited_in_place_for_slow_owner_turn(monkeypatch):
    assert Settings.model_fields["telegram_debounce_seconds"].default == 0.4

    class AckAdapter:
        supports_edit = True

        def __init__(self):
            self.sent = []
            self.closed = False

        async def send(self, message):
            self.sent.append(message)
            return "ack-42"

        async def close(self):
            self.closed = True

        async def answer_callback(self, callback_id):
            return None

    adapter = AckAdapter()
    monkeypatch.setattr(
        webhooks_telegram,
        "build_telegram_adapters",
        lambda: {"telegram_owner": adapter},
    )

    class FakeMCP:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def call(self, server, tool, args):
            self.calls.append((server, tool, args or {}))
            return {"ok": True}

    fake_mcp = FakeMCP()
    fake_mcp.calls = []
    monkeypatch.setattr(
        webhooks_telegram, "MCPClient", lambda business_id: fake_mcp
    )

    async def slow_owner(*, mcp, llm, inbound):
        await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": inbound.chat_id,
                "channel": "telegram_owner",
                "kind": "text",
                "text": "Final answer",
            },
        )
        return {"ok": True, "used_fast_path": False}

    monkeypatch.setattr(webhooks_telegram, "handle_owner_message", slow_owner)
    await webhooks_telegram._process_batch(
        "owner", _owner("explain something open ended"), []
    )
    assert len(adapter.sent) == 1
    assert adapter.sent[0].text == "⏳ Checking..."
    outbound = fake_mcp.calls[-1][2]
    assert outbound["edit_message_id"] == "ack-42"
    assert outbound["text"] == "Final answer"
    assert adapter.closed is True


async def test_owner_start_and_unknown_command_skip_data_tools(db_env):
    mcp = RecordingMCP()
    res = await handle_owner_message(mcp=mcp, llm=NoLLM(), inbound=_owner("/start"))
    assert res["ok"] is True and res["used_fast_path"] is True
    assert "Namaste" in res["reply"]
    assert "data load" not in res["reply"].lower()
    assert [tool for _, tool, _ in mcp.calls] == ["send_outbound"]

    mcp.calls.clear()
    unknown = await handle_owner_message(
        mcp=mcp, llm=NoLLM(), inbound=_owner("/not_a_command")
    )
    assert unknown["ok"] is True and unknown["used_fast_path"] is True
    assert "/link" in unknown["reply"]
    assert "data load" not in unknown["reply"].lower()
    assert [tool for _, tool, _ in mcp.calls] == ["send_outbound"]


def test_full_list_labels_zero_day_items_as_upcoming():
    text = format_overdue_invoice_list(
        {
            "items": [
                {
                    "invoice_no": "INV-2026-001",
                    "shop_name": "Sood Enterprises",
                    "amount": 20000,
                    "days_overdue": 73,
                },
                {
                    "invoice_no": "SMP-001",
                    "shop_name": "Sharma Traders",
                    "amount": 15000,
                    "days_overdue": 0,
                },
            ]
        }
    )
    lines = text.splitlines()
    assert lines[0].startswith("All pending invoices")
    overdue_idx = lines.index("Overdue (1)")
    upcoming_idx = lines.index("Due today / upcoming (1)")
    assert overdue_idx < upcoming_idx
    assert any(
        "SMP-001" in line and "due today" in line for line in lines[upcoming_idx:]
    )
    assert not any("SMP-001" in line and "overdue" in line for line in lines)


async def test_kis_kis_ke_baki_hai_returns_only_full_list(db_env):
    sends: list[dict] = []

    async def handler(server, tool, args):
        if server == "ledger" and tool == "get_outstanding":
            return {
                "ok": True,
                "items": [
                    {
                        "invoice_no": "INV-2026-001",
                        "shop_name": "Sood Enterprises",
                        "amount": 20000,
                        "days_overdue": 73,
                    },
                    {
                        "invoice_no": "SMP-001",
                        "shop_name": "Sharma Traders",
                        "amount": 15000,
                        "days_overdue": 0,
                    },
                ],
            }
        if server == "messaging" and tool == "send_outbound":
            sends.append(args)
            return {"ok": True}
        return {"ok": True}

    res = await handle_owner_message(
        mcp=RecordingMCP(handler),
        llm=NoLLM(),
        inbound=_owner("Kis kis ke baki hai?"),
    )
    assert res["ok"] is True and res["used_fast_path"] is True
    assert len(sends) == 1
    reply = sends[0]["text"]
    assert "data load nahi" not in reply.lower()
    assert reply.startswith("All pending invoices")
    assert "Overdue (1)" in reply and "Due today / upcoming (1)" in reply


async def test_overdue_selection_continues_to_terms_and_draft(db_env):
    shops = [
        {
            "shop_id": "sh_sood",
            "name": "Sood Enterprises",
            "outstanding": 20000,
            "days_overdue": 73,
            "invoice_count": 1,
        },
        {
            "shop_id": "sh_mehra",
            "name": "Mehra Store",
            "outstanding": 12000,
            "days_overdue": 65,
            "invoice_count": 1,
        },
    ]

    async def handler(server, tool, args):
        if server == "ledger" and tool == "get_business_summary":
            return {
                "ok": True,
                "total_outstanding": 32000,
                "count": 2,
                "shop_count": 2,
                "buckets": {"0-15": 0, "16-30": 0, "31-60": 0, "60+": 32000},
                "top_overdue_shops": shops,
                "overdue_shops": shops,
                "recovered_this_week": 0,
            }
        if server == "campaigns" and tool == "draft_campaign":
            return {
                "ok": True,
                "campaign_id": "cmp_terms",
                "terms": args["terms"],
                "drafts": [
                    {
                        "name": "Sood Enterprises",
                        "label": "Risky",
                        "days_overdue": 73,
                        "linked": False,
                        "math": {"original": 20000, "discount": 0, "payable": 20000},
                    }
                ],
            }
        return {"ok": True}

    mcp = RecordingMCP(handler)
    listed = await handle_owner_message(
        mcp=mcp, llm=NoLLM(), inbound=_owner("Overdue")
    )
    assert listed["reply"].startswith("Top 5 overdue")
    assert listed["used_fast_path"] is True

    terms = await handle_owner_message(
        mcp=mcp, llm=NoLLM(), inbound=_owner("Send them payment request")
    )
    assert terms["used_fast_path"] is True
    assert "data load" not in terms["reply"].lower()
    assert [a["label"] for a in terms["actions"]] == [
        "Plain request",
        "2% / 3 din",
        "2% / 7 din",
        "Custom",
    ]
    assert not any(tool == "draft_campaign" for _, tool, _ in mcp.calls)

    drafted = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=_owner("", action="action:campaign_terms:plain"),
    )
    assert drafted["used_fast_path"] is True
    assert "Campaign draft" in drafted["reply"]
    assert [a["label"] for a in drafted["actions"]] == [
        "Approve",
        "Edit terms",
        "Cancel",
    ]
    draft_calls = [args for _, tool, args in mcp.calls if tool == "draft_campaign"]
    assert draft_calls[-1]["shop_ids"] == ["sh_sood", "sh_mehra"]
    assert draft_calls[-1]["terms"] == {
        "type": "plain",
        "discount_pct": 0,
        "deadline_days": 7,
    }


async def test_mcp_client_serializes_concurrent_calls_on_one_session(db_env):
    client = MCPClient("biz_demo")
    active = 0
    max_active = 0
    calls: list[tuple[str, dict]] = []

    class FakeSession:
        async def call_tool(self, tool, args):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            calls.append((tool, args))
            return SimpleNamespace(structured_content={"ok": True, "tool": tool})

    client._sessions["ledger"] = FakeSession()
    results = await asyncio.gather(
        client.call("ledger", "get_business_summary", {}),
        client.call("ledger", "get_outstanding", {"limit": 5}),
        client.call("ledger", "get_outstanding", {"limit": 1}),
    )
    assert all(r["ok"] for r in results)
    assert max_active == 1
    assert [tool for tool, _ in calls] == [
        "get_business_summary",
        "get_outstanding",
        "get_outstanding",
    ]


async def test_mcp_client_logs_failure_details_and_tracks_last_error(
    db_env, caplog, monkeypatch
):
    from app import mcp_client as mcp_module

    monkeypatch.setattr(mcp_module, "_last_mcp_error", None)
    client = MCPClient("biz_demo")

    class FailingSession:
        async def call_tool(self, tool, args):
            raise RuntimeError("stdio pipe closed")

    client._sessions["ledger"] = FailingSession()
    with caplog.at_level("WARNING", logger="wrang.events"):
        res = await client.call("ledger", "get_outstanding", {"limit": 5})
    assert res["ok"] is False
    assert "stdio pipe closed" in res["error"]
    assert "ledger" not in client._sessions
    events = [
        record.event_data
        for record in caplog.records
        if getattr(record, "event_data", None)
        and record.event_data.get("event") == "mcp_tool_call"
    ]
    assert events
    fields = events[-1]["fields"]
    assert fields["server"] == "ledger"
    assert fields["tool"] == "get_outstanding"
    assert fields["error_class"] == "RuntimeError"
    assert "stdio pipe closed" in fields["error_message"]
    assert '"limit": 5' in fields["args_summary"]
    assert "RuntimeError" in fields["traceback"]
    last = mcp_module.last_mcp_error()
    assert last is not None
    assert last["tool"] == "get_outstanding"
    assert last["error_class"] == "RuntimeError"
    assert "stdio pipe closed" in last["error_message"]

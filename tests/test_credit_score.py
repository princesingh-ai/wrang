import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from app.channels.base import InboundMessage
from app.core.owner_orchestrator import handle_owner_message
from app.models import AuditLog, Business, Invoice, Shop, Transaction
from app.models.db import session_scope
from app.services.credit_score import (
    compute_on_time_stats,
    recompute_shop_score,
)

TODAY = date.today()


def _owner(text: str) -> InboundMessage:
    return InboundMessage(
        channel="telegram_owner",
        business_id="biz_demo",
        chat_id="12345",
        sender_id="12345",
        role="owner",
        text=text,
    )


class _NoLLM:
    async def complete(self, *args, **kwargs):
        raise AssertionError("LLM must not be called")


async def _make_scored_shop(
    name: str,
    *,
    count: int = 5,
    amount: float = 20000.0,
    late_days: int = 0,
    lates: list[int] | None = None,
    disputed: int = 0,
) -> str:
    async with session_scope() as s:
        shop = Shop(
            business_id="biz_demo",
            name=name,
            language_pref="hinglish",
            responsiveness=0.5,
        )
        s.add(shop)
        await s.flush()
        schedule = lates if lates is not None else [late_days] * count
        for idx, days_late in enumerate(schedule):
            tx_date = TODAY - timedelta(days=idx * 2)
            due = tx_date - timedelta(days=days_late)
            inv = Invoice(
                business_id="biz_demo",
                shop_id=shop.id,
                invoice_no=f"{name}-INV-{idx}",
                amount_paise=int(amount * 100),
                due_date=due,
                status="paid",
                created_at=datetime.combine(tx_date - timedelta(days=10), time.min),
            )
            s.add(inv)
            s.add(
                Transaction(
                    business_id="biz_demo",
                    shop_id=shop.id,
                    transaction_date=tx_date,
                    amount=Decimal(str(amount)),
                    mode="upi",
                    method="upi",
                    raw_method="UPI",
                    direction="credit",
                    source="import",
                    invoice_no=inv.invoice_no,
                )
            )
        for j in range(disputed):
            s.add(
                Invoice(
                    business_id="biz_demo",
                    shop_id=shop.id,
                    invoice_no=f"{name}-DISP-{j}",
                    amount_paise=100000,
                    due_date=TODAY,
                    status="disputed",
                    created_at=datetime.combine(TODAY, time.min),
                )
            )
        await s.flush()
        shop_id = shop.id
    async with session_scope() as s:
        await recompute_shop_score(s, shop_id)
    return shop_id


async def test_score_archetypes_new_reliable_okay_risky(db_env):
    new_id = await _make_scored_shop("New Shop", count=2)
    reliable_id = await _make_scored_shop("Reliable Shop", count=5, late_days=0)
    okay_id = await _make_scored_shop("Okay Shop", count=5, late_days=10)
    risky_id = await _make_scored_shop("Risky Shop", count=5, amount=5000, late_days=45)

    async with session_scope() as s:
        new_score = await recompute_shop_score(s, new_id)
        assert new_score["score"] is None and new_score["label"] == "New"
        assert new_score["transaction_count"] == 2

        reliable = await recompute_shop_score(s, reliable_id)
        assert reliable["score"] == 100 and reliable["label"] == "Reliable"
        assert reliable["on_time_pct"] == 1.0 and reliable["avg_days_late"] == 0.0
        assert reliable["payment_consistency"] == 1.0
        assert reliable["volume"] == 1.0 and reliable["recency"] == 1.0

        okay = await recompute_shop_score(s, okay_id)
        assert 50 <= okay["score"] < 80 and okay["label"] == "Okay"
        assert okay["on_time_pct"] == 0.0 and okay["avg_days_late"] == 10.0

        risky = await recompute_shop_score(s, risky_id)
        assert risky["score"] < 50 and risky["label"] == "Risky"


async def test_score_mixed_deterministic_and_formula(db_env):
    shop_id = await _make_scored_shop(
        "Mixed Shop",
        lates=[0, 0, 4, 8, 12, 30],
        amount=20000,
        disputed=2,
    )
    async with session_scope() as s:
        first = await recompute_shop_score(s, shop_id)
        second = await recompute_shop_score(s, shop_id)
    assert first["score"] == second["score"]
    assert first["components"] == second["components"]
    weighted = first["components"]["weighted"]
    assert weighted["on_time"] == round(35 * first["on_time_pct"], 2)
    assert weighted["avg_days_late"] == round(
        20 * (1 - min(first["avg_days_late"] / 30, 1)), 2
    )
    assert weighted["dispute"] == round(20 * (1 - first["dispute_rate"]), 2)
    assert weighted["payment_consistency"] == round(
        15 * first["payment_consistency"], 2
    )
    assert weighted["recency_volume"] == round(
        10 * (first["recency"] * 0.5 + first["volume"] * 0.5), 2
    )
    assert first["score"] == int(round(sum(weighted.values())))
    assert first["on_time_pct"] == round(2 / 6, 4)
    assert first["dispute_rate"] == round(2 / 8, 4)
    assert first["label"] in ("Reliable", "Okay", "Risky")


async def test_on_time_with_and_without_due_date(db_env):
    shop_id = await _make_scored_shop(
        "Due Date Shop", count=5, amount=20000, late_days=5
    )
    async with session_scope() as s:
        scored = await recompute_shop_score(s, shop_id)
    assert scored["on_time_pct"] == 0.0
    assert scored["avg_days_late"] == 5.0

    created = datetime.combine(TODAY - timedelta(days=20), time.min)
    inv = SimpleNamespace(
        invoice_no="NO-DUE-1", due_date=None, created_at=created
    )
    on_time = compute_on_time_stats(
        [inv], {"no-due-1": TODAY - timedelta(days=17)}, TODAY
    )
    assert on_time["on_time_pct"] == 1.0
    assert on_time["avg_days_late"] == 0.0 and on_time["payment_consistency"] == 1.0

    late = compute_on_time_stats(
        [inv], {"no-due-1": TODAY - timedelta(days=11)}, TODAY
    )
    assert late["on_time_pct"] == 0.0
    assert late["avg_days_late"] == 2.0


async def test_score_override_set_read_reset_via_mcp(db_env, mcp_client):
    shop_id = await _make_scored_shop("Override Shop", count=5, late_days=0)
    async with session_scope() as s:
        shop = await s.get(Shop, shop_id)
        computed_at_before = shop.score_computed_at
        score_before = shop.credit_score
        assert shop.credibility_label == "Reliable"
    async with mcp_client() as mcp:
        over = await mcp.call(
            "ledger",
            "score_override",
            {
                "shop_id": shop_id,
                "label": "Risky",
                "reason": "owner knows better",
                "overridden_by": "12345",
            },
        )
        assert over["ok"] and over["overridden"] is True
        assert over["label"] == "Risky"
        async with session_scope() as s:
            shop = await s.get(Shop, shop_id)
            assert shop.credibility_label == "Risky"
            assert shop.score_override_reason == "owner knows better"
            assert shop.overridden_at is not None
            assert shop.overridden_by == "12345"
            assert shop.credit_score == score_before
            assert shop.score_computed_at == computed_at_before
        read = await mcp.call("ledger", "get_shop_score", {"shop_id": shop_id})
        assert read["ok"] and read["overridden"] is True
        assert read["label"] == "Risky"
        assert read["score"] == score_before
        assert read["last_transactions"]
        reset = await mcp.call("ledger", "score_reset", {"shop_id": shop_id})
        assert reset["ok"] and reset["overridden"] is False
        assert reset["label"] == "Reliable"
        async with session_scope() as s:
            shop = await s.get(Shop, shop_id)
            assert shop.score_override_label is None
            assert shop.score_override_reason is None
            assert shop.overridden_at is None
            assert shop.overridden_by is None
            assert shop.credibility_label == "Reliable"
            assert shop.score_computed_at == computed_at_before


async def test_campaign_uses_stored_score_flags_over_limit_and_new_last(
    db_env, mcp_client
):
    late_id = await _make_scored_shop(
        "Campaign Late Shop", lates=[0, 0, 4, 8, 12, 30], amount=20000, disputed=2
    )
    new_id = await _make_scored_shop("Campaign New Shop", count=1, late_days=0)
    async with session_scope() as s:
        for sid, inv_no in ((late_id, "CMP-LATE"), (new_id, "CMP-NEW")):
            s.add(
                Invoice(
                    business_id="biz_demo",
                    shop_id=sid,
                    invoice_no=inv_no,
                    amount_paise=500000,
                    due_date=TODAY - timedelta(days=5),
                    status="open",
                )
            )
        sharma = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        sharma.credit_limit = Decimal("1000.00")
        await s.flush()
        late_shop = await s.get(Shop, late_id)
        late_label, late_score = late_shop.credibility_label, late_shop.credit_score
    async with mcp_client() as mcp:
        plan = await mcp.call(
            "campaigns",
            "plan_collection_campaign",
            {"target_amount": 10000000},
        )
    assert plan["ok"], plan
    by_id = {row["shop_id"]: row for row in plan["candidates"]}
    assert by_id[late_id]["score"] == late_score
    assert by_id[late_id]["label"] == late_label
    assert by_id[new_id]["label"] == "New"
    assert by_id[sharma.id]["risk_flag"] == "over_limit"
    assert any(
        "Sharma Traders: outstanding" in warning and "over credit limit" in warning
        for warning in plan["warnings"]
    )
    assert by_id[new_id]["risk_flag"] is None
    ranks = {"Reliable": 0, "Okay": 1, "Risky": 2, "New": 3, "new": 3}
    positions = [ranks.get(row["label"], 9) for row in plan["candidates"]]
    assert positions == sorted(positions)
    new_pos = next(
        i for i, row in enumerate(plan["candidates"]) if row["shop_id"] == new_id
    )
    assert all(
        row["label"] in ("New", "new") for row in plan["candidates"][new_pos:]
    )


async def test_owner_score_override_and_reset_commands(db_env, mcp_client):
    shop_id = await _make_scored_shop("Owner Score Shop", count=5, late_days=0)
    async with mcp_client() as mcp:
        card = await handle_owner_message(
            mcp=mcp, llm=_NoLLM(), inbound=_owner("/score Owner Score Shop")
        )
        assert card["ok"] and "Reliable" in card["reply"]
        assert "Score: 100/100" in card["reply"]
        assert "Last transactions:" in card["reply"]

        over = await handle_owner_message(
            mcp=mcp,
            llm=_NoLLM(),
            inbound=_owner("/score_override Owner Score Shop Risky owner call"),
        )
        assert over["ok"] and over["overridden"] is True
        async with session_scope() as s:
            shop = await s.get(Shop, shop_id)
            assert shop.credibility_label == "Risky"
            assert shop.score_override_reason == "owner call"
            assert shop.overridden_at is not None
            assert shop.overridden_by == "12345"
            over_audit = (
                await s.execute(
                    select(AuditLog).where(AuditLog.action == "score_override")
                )
            ).scalars().first()
            assert over_audit is not None
            assert over_audit.details_json == {
                "shop_id": shop_id,
                "old_label": "Reliable",
                "new_label": "Risky",
                "reason": "owner call",
                "owner_telegram_id": "12345",
            }

        reset = await handle_owner_message(
            mcp=mcp, llm=_NoLLM(), inbound=_owner("/score_reset Owner Score Shop")
        )
        assert reset["ok"] and reset["overridden"] is False
        async with session_scope() as s:
            shop = await s.get(Shop, shop_id)
            assert shop.credibility_label == "Reliable"
            assert shop.score_override_label is None
            assert shop.score_override_reason is None
            assert shop.overridden_at is None
            assert shop.overridden_by is None
            reset_audit = (
                await s.execute(
                    select(AuditLog).where(AuditLog.action == "score_reset")
                )
            ).scalars().first()
            assert reset_audit is not None
            assert reset_audit.details_json == {
                "shop_id": shop_id,
                "old_label": "Risky",
                "new_label": "Reliable",
                "reason": None,
                "owner_telegram_id": "12345",
            }


async def test_owner_score_override_rejects_invalid_label_and_foreign_shop(
    db_env, mcp_client
):
    shop_id = await _make_scored_shop("Tenant Safe Shop", count=5, late_days=0)
    async with session_scope() as s:
        s.add(Business(id="biz_other", name="Other Business"))
        await s.flush()
        foreign = Shop(
            business_id="biz_other",
            name="Foreign Shop",
            language_pref="hinglish",
            responsiveness=0.5,
        )
        s.add(foreign)
        await s.flush()
        foreign_id = foreign.id
    async with mcp_client() as mcp:
        bad = await handle_owner_message(
            mcp=mcp,
            llm=_NoLLM(),
            inbound=_owner("/score_override Tenant Safe Shop Super owner call"),
        )
        assert bad["ok"] is False
        assert "Label valid nahi" in bad["reply"]
        assert "reliable" in bad["reply"]
        async with session_scope() as s:
            shop = await s.get(Shop, shop_id)
            assert shop.credibility_label == "Reliable"
            assert shop.score_override_label is None

        foreign_res = await handle_owner_message(
            mcp=mcp,
            llm=_NoLLM(),
            inbound=_owner("/score_override Foreign Shop Risky owner call"),
        )
        assert foreign_res["ok"] is False
        assert "nahi" in foreign_res["reply"]
        async with session_scope() as s:
            foreign_row = await s.get(Shop, foreign_id)
            assert foreign_row.credibility_label is None
            assert foreign_row.score_override_label is None
        foreign_mcp = await mcp.call(
            "ledger",
            "score_override",
            {"shop_id": foreign_id, "label": "Risky", "reason": "cross tenant"},
        )
        assert foreign_mcp["ok"] is False and foreign_mcp["error"] == "shop not found"


async def test_on_time_pct_only_counts_matched_paid_invoices(db_env):
    shop_id = await _make_scored_shop(
        "Matched Paid Shop", lates=[0, 0, 0, 0, 2]
    )
    async with session_scope() as s:
        for idx in range(5):
            s.add(
                Invoice(
                    business_id="biz_demo",
                    shop_id=shop_id,
                    invoice_no=f"OPEN-{idx}",
                    amount_paise=100000,
                    due_date=TODAY - timedelta(days=3),
                    status="open",
                )
            )
        for idx in range(2):
            s.add(
                Invoice(
                    business_id="biz_demo",
                    shop_id=shop_id,
                    invoice_no=f"PAID-NO-TX-{idx}",
                    amount_paise=100000,
                    due_date=TODAY - timedelta(days=30),
                    status="paid",
                )
            )
        await s.flush()
    async with session_scope() as s:
        scored = await recompute_shop_score(s, shop_id)
    assert scored["on_time_pct"] == 0.8


def test_payment_consistency_bounded_stddev():
    def consistency(lates):
        invoices = [
            SimpleNamespace(
                invoice_no=f"INV-{idx}",
                due_date=TODAY,
                created_at=datetime.combine(TODAY, time.min),
            )
            for idx in range(len(lates))
        ]
        paid = {
            f"inv-{idx}": TODAY + timedelta(days=late)
            for idx, late in enumerate(lates)
        }
        return compute_on_time_stats(invoices, paid, TODAY)["payment_consistency"]

    assert consistency([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]) == 1.0
    assert consistency([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2]) >= 0.85
    assert consistency([0, 20]) <= 0.30


async def test_dispute_rate_uses_last_12_and_handles_small_shops(db_env):
    shop_id = await _make_scored_shop(
        "Dispute Window Shop", lates=[0, 0, 0, 0, 0], disputed=3
    )
    async with session_scope() as s:
        for idx in range(4):
            s.add(
                Invoice(
                    business_id="biz_demo",
                    shop_id=shop_id,
                    invoice_no=f"WINDOW-OPEN-{idx}",
                    amount_paise=100000,
                    due_date=TODAY - timedelta(days=2),
                    status="open",
                )
            )
        await s.flush()
    async with session_scope() as s:
        scored = await recompute_shop_score(s, shop_id)
    assert scored["dispute_rate"] == 0.25

    async with session_scope() as s:
        small = Shop(
            business_id="biz_demo",
            name="Small Dispute Shop",
            language_pref="hinglish",
            responsiveness=0.5,
        )
        s.add(small)
        await s.flush()
        for idx in range(3):
            inv_no = f"SMALL-{idx}"
            s.add(
                Invoice(
                    business_id="biz_demo",
                    shop_id=small.id,
                    invoice_no=inv_no,
                    amount_paise=100000,
                    due_date=TODAY + timedelta(days=5),
                    status="paid",
                )
            )
            s.add(
                Transaction(
                    business_id="biz_demo",
                    shop_id=small.id,
                    transaction_date=TODAY,
                    amount=Decimal("1000"),
                    method="upi",
                    direction="credit",
                    source="import",
                    invoice_no=inv_no,
                )
            )
        for _ in range(2):
            s.add(
                Transaction(
                    business_id="biz_demo",
                    shop_id=small.id,
                    transaction_date=TODAY,
                    amount=Decimal("500"),
                    method="upi",
                    direction="credit",
                    source="import",
                )
            )
        await s.flush()
        small_id = small.id
    async with session_scope() as s:
        small_score = await recompute_shop_score(s, small_id)
    assert small_score["dispute_rate"] == 0.0
    assert small_score["score"] is not None


async def test_owner_orchestrator_surfaces_tool_warnings_outside_llm(db_env):
    warning = "⚠️ Sharma Traders: outstanding ₹62,000 over credit limit ₹10,000"

    class WarningMCP:
        async def call(self, server, tool, args):
            if tool == "plan_collection_campaign":
                return {
                    "ok": True,
                    "target": 100000,
                    "candidates": [],
                    "shortfall": 0,
                    "warnings": [warning],
                }
            return {"ok": True}

    class QueueLLM:
        def __init__(self):
            self.outputs = [
                json.dumps(
                    {
                        "type": "tool_call",
                        "tool": "plan_collection_campaign",
                        "args": {"target_amount": 100000},
                    }
                ),
                json.dumps({"type": "final", "message": "Shortlist: Sharma Traders."}),
            ]

        async def complete(self, messages, temperature=0.2, **kwargs):
            return self.outputs.pop(0)

    res = await handle_owner_message(
        mcp=WarningMCP(), llm=QueueLLM(), inbound=_owner("2 lakh collect karo")
    )
    assert res["ok"]
    assert res["reply"].startswith(warning)
    assert "Shortlist: Sharma Traders." in res["reply"]


async def test_campaign_all_new_warns_and_is_not_empty(db_env, mcp_client):
    await _make_scored_shop("New Shop A", count=1, late_days=0)
    await _make_scored_shop("New Shop B", count=1, late_days=0)
    async with session_scope() as s:
        for name, amount in (("New Shop A", 500000), ("New Shop B", 250000)):
            shop = (
                await s.execute(select(Shop).where(Shop.name == name))
            ).scalar_one()
            s.add(
                Invoice(
                    business_id="biz_demo",
                    shop_id=shop.id,
                    invoice_no=f"{name}-OPEN",
                    amount_paise=amount,
                    due_date=TODAY - timedelta(days=5),
                    status="open",
                )
            )
    async with mcp_client() as mcp:
        plan = await mcp.call(
            "campaigns",
            "plan_collection_campaign",
            {"target_amount": 100000, "segment": "new"},
        )
    assert plan["ok"] and plan["candidates"]
    assert all(
        str(row["label"]).lower() == "new" for row in plan["candidates"]
    )
    outstanding = [float(row["outstanding"]) for row in plan["candidates"]]
    assert outstanding == sorted(outstanding, reverse=True)
    expected = (
        f"⚠️ {len(plan['candidates'])} shops ka track record nahi hai (New) "
        "— ranking sirf outstanding ke hisaab se"
    )
    assert expected in plan["warnings"]


async def test_campaign_sort_keeps_reliable_above_high_outstanding_new(
    db_env, mcp_client
):
    reliable_ids = [
        await _make_scored_shop(f"Sort Reliable {idx}", count=5, late_days=0)
        for idx in range(2)
    ]
    new_ids = [
        await _make_scored_shop(f"Sort New {idx}", count=1, late_days=0)
        for idx in range(3)
    ]
    # Reliable shops have low outstanding; New shops have high outstanding.
    amounts = {
        reliable_ids[0]: 100000,
        reliable_ids[1]: 50000,
        new_ids[0]: 300000,
        new_ids[1]: 900000,
        new_ids[2]: 500000,
    }
    async with session_scope() as s:
        for sid, amount in amounts.items():
            s.add(
                Invoice(
                    business_id="biz_demo",
                    shop_id=sid,
                    invoice_no=f"SORT-OPEN-{sid}",
                    amount_paise=amount,
                    due_date=TODAY - timedelta(days=4),
                    status="open",
                )
            )
        await s.flush()
    async with mcp_client() as mcp:
        plan = await mcp.call(
            "campaigns",
            "plan_collection_campaign",
            {"target_amount": 1000000},
        )
    assert plan["ok"]
    by_id = {row["shop_id"]: row for row in plan["candidates"]}
    positions = {row["shop_id"]: idx for idx, row in enumerate(plan["candidates"])}
    assert positions[reliable_ids[0]] < positions[reliable_ids[1]]
    assert positions[reliable_ids[1]] < positions[new_ids[1]]
    assert positions[new_ids[1]] < positions[new_ids[2]] < positions[new_ids[0]]
    assert by_id[reliable_ids[1]]["label"] == "Reliable"
    assert by_id[new_ids[1]]["label"] == "New"
    assert by_id[new_ids[1]]["outstanding"] > by_id[reliable_ids[0]]["outstanding"]

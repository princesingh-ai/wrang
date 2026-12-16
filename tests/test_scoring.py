from sqlalchemy import func, select

from app.models import Invoice, Shop
from app.models.db import session_scope
from mcp_servers.common.ledger_calc import compute_shop_score, shop_outstanding_map


async def test_seed_counts_and_profile_labels(db_env):
    async with session_scope() as s:
        shops = (await s.execute(select(func.count()).select_from(Shop))).scalar_one()
        invoices = (await s.execute(select(func.count()).select_from(Invoice))).scalar_one()
        assert shops == 15
        assert invoices == 50
        labels: dict[str, int] = {}
        for shop in (await s.execute(select(Shop))).scalars().all():
            score = await compute_shop_score(s, shop)
            labels[score["label"]] = labels.get(score["label"], 0) + 1
        assert labels == {"Reliable": 5, "Okay": 5, "Risky": 3, "new": 2}


async def test_outstanding_totals_by_profile(db_env):
    async with session_scope() as s:
        outs = await shop_outstanding_map(s, "biz_demo")
        total = sum(outs.values())
        assert total == 274000_00  # 151000 reliable + 70000 okay + 45000 risky + 8000 new
        shops = {sh.name: sh for sh in (await s.execute(select(Shop))).scalars().all()}
        reliable = [
            "Sharma Traders",
            "Gupta Electricals",
            "Balaji Hardware",
            "Ramesh Pharma",
            "Verma Traders",
        ]
        assert sum(outs[shops[n].id] for n in reliable) == 151000_00
        okay = [
            "Singla Traders",
            "Kohli Distributors",
            "Bansal Brothers",
            "Mehra Store",
            "Arora Traders",
        ]
        assert sum(outs[shops[n].id] for n in okay) == 70000_00
        risky = ["Sood Enterprises", "Malhotra Traders", "Khanna Hardware"]
        assert sum(outs[shops[n].id] for n in risky) == 45000_00
        new = ["Yadav General Store", "Chauhan Traders"]
        assert sum(outs[shops[n].id] for n in new) == 8000_00
        hinglish = sum(1 for sh in shops.values() if sh.language_pref == "hinglish")
        assert hinglish == 12


async def test_seeded_new_shop_returns_score_label_new(mcp_client):
    async with mcp_client() as mcp:
        found = await mcp.call("ledger", "find_shop", {"query": "Yadav General Store"})
        assert found["ok"] is True, found
        yadav = found["matches"][0]
        assert yadav["name"] == "Yadav General Store"
        assert yadav["score_label"] == "new"

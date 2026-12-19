import io
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
from openpyxl import load_workbook
from sqlalchemy import func, select

from app.channels.base import InboundMessage
from app.core import owner_tools
from app.core.owner_import import render_preview_card
from app.core.owner_orchestrator import handle_owner_message
from app.main import app
from app.models import Import, Shop, Transaction
from app.models.db import session_scope

FIX = Path(__file__).parent / "fixtures"


class RecordingMCP:
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, server, tool, args):
        self.calls.append((server, tool, args or {}))
        return {"ok": True}


class NoLLM:
    async def complete(self, *args, **kwargs):
        raise AssertionError("LLM must not be called for deterministic owner commands")


def test_preview_card_format():
    card = render_preview_card(
        "file.xlsx",
        {
            "valid_count": 47,
            "error_count": 3,
            "errors": [
                {"row_index": 12, "message": "amount not a number"},
                {"row_index": 18, "message": "phone invalid"},
                {"row_index": 24, "message": "dup invoice"},
            ],
            "duplicates": {"shops_existing": 5, "invoices_existing": 0},
            "totals": {"outstanding": 460000, "new_shops": 3, "shops": 15},
        },
    )
    lines = card.splitlines()
    assert len(lines) <= 8
    assert "Import preview — file.xlsx" in card
    assert "✅ 47 valid rows" in card
    assert (
        "⚠️ 3 issues (Row 12: amount not a number; Row 18: phone invalid; "
        "Row 24: dup invoice)" in card
    )
    assert "🔁 5 shops exist → will update contacts" in card
    assert "💰 Total outstanding ₹4.6L across 15 shops" in card
    assert "📋 New shops: 3" in card


def test_preview_card_renders_transaction_id_warning():
    warning = (
        "⚠️ 3 transactions have no transaction ID — re-import dedupe will use "
        "date+amount+invoice. Duplicate-looking rows will be skipped on re-import."
    )
    card = render_preview_card(
        "tx.csv",
        {
            "valid_count": 3,
            "error_count": 0,
            "warnings": [warning],
            "transactions": {"total": 3, "new": 3, "existing": 0, "shops_affected": 1},
            "duplicates": {"shops_existing": 0},
            "totals": {"outstanding": 0, "new_shops": 0, "shops": 1},
        },
    )
    assert warning in card


async def test_addshop_recompute_hook_only_with_transactions(db_env, monkeypatch):
    calls: list[str] = []

    async def fake_recompute(db, shop_id, **kwargs):
        calls.append(shop_id)
        return {}

    monkeypatch.setattr(owner_tools, "recompute_shop_score", fake_recompute)
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        s.add(
            Transaction(
                business_id="biz_demo",
                shop_id=shop.id,
                transaction_date=date.today(),
                amount=Decimal("1000"),
                method="upi",
                direction="credit",
                source="import",
                invoice_no="ADDSHOP-HOOK-1",
            )
        )
        await s.flush()
        shop_id = shop.id
    with_tx = await handle_owner_message(
        mcp=RecordingMCP(),
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="/addshop Naya shop: Sharma Traders, 9876543210",
        ),
    )
    assert with_tx["ok"] and with_tx["created"] is False
    assert calls == [shop_id]

    calls.clear()
    without_tx = await handle_owner_message(
        mcp=RecordingMCP(),
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="/addshop Naya shop: Fresh Hook Shop",
        ),
    )
    assert without_tx["ok"] and without_tx["created"] is True
    assert calls == []


async def test_owner_upload_preview_list_repreview_and_confirm(db_env, mcp_client):
    async with session_scope() as s:
        before = (await s.execute(select(func.count()).select_from(Shop))).scalar_one()
    data = (FIX / "master_tally.xlsx").read_bytes()
    async with mcp_client() as mcp:
        res = await handle_owner_message(
            mcp=mcp,
            llm=NoLLM(),
            inbound=InboundMessage(
                channel="telegram_owner",
                business_id="biz_demo",
                chat_id="12345",
                sender_id="12345",
                role="owner",
                text="",
                attachments=[
                    {"file_id": "f1", "file_name": "master_tally.xlsx", "_data": data}
                ],
            ),
        )
        assert res["ok"] and res["valid_count"] == 3
        import_id = res["import_id"]
        async with session_scope() as s:
            imp = await s.get(Import, import_id)
            assert imp.status == "previewed"
            assert imp.file_path and Path(imp.file_path).exists()
            assert Path(imp.file_path).name == f"{import_id}_master_tally.xlsx"

        history = await handle_owner_message(
            mcp=mcp,
            llm=NoLLM(),
            inbound=InboundMessage(
                channel="telegram_owner",
                business_id="biz_demo",
                chat_id="12345",
                sender_id="12345",
                role="owner",
                text="/import",
            ),
        )
        assert history["ok"] and history["imports"][0]["import_id"] == import_id

        repreview = await handle_owner_message(
            mcp=mcp,
            llm=NoLLM(),
            inbound=InboundMessage(
                channel="telegram_owner",
                business_id="biz_demo",
                chat_id="12345",
                sender_id="12345",
                role="owner",
                action=f"action:import_preview:{import_id}",
            ),
        )
        assert repreview["ok"] and repreview["import_id"] == import_id
        assert repreview["valid_count"] == 3

        confirmed = await handle_owner_message(
            mcp=mcp,
            llm=NoLLM(),
            inbound=InboundMessage(
                channel="telegram_owner",
                business_id="biz_demo",
                chat_id="12345",
                sender_id="12345",
                role="owner",
                action=f"action:import_confirm:{import_id}",
            ),
        )
        assert confirmed["ok"] and confirmed["imported_shops"] == 3
        assert "/link" in confirmed["reply"]
    async with session_scope() as s:
        after = (await s.execute(select(func.count()).select_from(Shop))).scalar_one()
        assert after == before + 3
        assert (await s.get(Import, import_id)).status == "committed"


async def test_owner_upload_ambiguous_type_asks_then_previews(db_env, mcp_client):
    csv_data = b"Name,Notes\nKiran Traders,hello\n"
    async with mcp_client() as mcp:
        res = await handle_owner_message(
            mcp=mcp,
            llm=NoLLM(),
            inbound=InboundMessage(
                channel="telegram_owner",
                business_id="biz_demo",
                chat_id="12345",
                sender_id="12345",
                role="owner",
                text="",
                attachments=[{"file_id": "f2", "file_name": "plain.csv", "_data": csv_data}],
            ),
        )
        assert res["ok"] and res["awaiting_type"] is True
        chosen = await handle_owner_message(
            mcp=mcp,
            llm=NoLLM(),
            inbound=InboundMessage(
                channel="telegram_owner",
                business_id="biz_demo",
                chat_id="12345",
                sender_id="12345",
                role="owner",
                text="1",
            ),
        )
        assert chosen["ok"] and chosen["valid_count"] == 1
        assert chosen["import_id"]


async def test_owner_upload_rejections_and_allowlist(db_env):
    async with session_scope() as s:
        before = (await s.execute(select(func.count()).select_from(Import))).scalar_one()
    mcp = RecordingMCP()
    unauthorized = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="99999",
            sender_id="99999",
            role="owner",
            text="",
            attachments=[
                {"file_id": "f1", "file_name": "master_tally.xlsx", "_data": b"abc"}
            ],
        ),
    )
    assert unauthorized["ok"] is False and unauthorized["error"] == "unauthorized"

    too_large = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="",
            attachments=[{"file_id": "f1", "file_name": "big.xlsx", "_too_large": True}],
        ),
    )
    assert too_large["ok"] is False and "MB" in too_large["error"]
    async with session_scope() as s:
        failed = (
            await s.execute(
                select(Import)
                .where(Import.status == "failed")
                .order_by(Import.created_at.desc())
            )
        ).scalars().first()
        assert failed is not None and "MB" in failed.error_message
        total = (await s.execute(select(func.count()).select_from(Import))).scalar_one()
        assert total == before + 1


async def test_owner_addshop_and_template_commands(db_env):
    mcp = RecordingMCP()
    added = await handle_owner_message(
        mcp=mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="Naya shop: Kiran Traders, 9876543210, kiran@x.com",
        ),
    )
    assert added["ok"] and added["created"] is True
    async with session_scope() as s:
        shop = (
            await s.execute(select(Shop).where(Shop.name == "Kiran Traders"))
        ).scalar_one()
        assert shop.phone == "+919876543210"
        assert shop.email == "kiran@x.com"

    bad = await handle_owner_message(
        mcp=RecordingMCP(),
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="/addshop Bad Phone Shop, 123",
        ),
    )
    assert bad["ok"] is False and "Phone invalid" in bad["reply"]

    template_mcp = RecordingMCP()
    tmpl = await handle_owner_message(
        mcp=template_mcp,
        llm=NoLLM(),
        inbound=InboundMessage(
            channel="telegram_owner",
            business_id="biz_demo",
            chat_id="12345",
            sender_id="12345",
            role="owner",
            text="/template",
        ),
    )
    assert tmpl["ok"] and len(tmpl["urls"]) == 2
    docs = [
        args["document_url"]
        for _, tool, args in template_mcp.calls
        if tool == "send_outbound" and args.get("kind") == "document"
    ]
    assert any(u.endswith("/dev/sample_ledger.xlsx") for u in docs)
    assert any(u.endswith("/dev/sample_ledger.csv") for u in docs)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        xlsx = await client.get("/dev/sample_ledger.xlsx")
        csv_res = await client.get("/dev/sample_ledger.csv")
    assert xlsx.status_code == 200 and csv_res.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx.content))
    assert wb.sheetnames == ["Master", "Invoices"]
    assert "Shop Name" in csv_res.text

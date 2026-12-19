from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.models import Import, ImportRow, Invoice, Shop
from app.models.db import session_scope
from app.services import import_storage
from app.services.ledger_import import (
    ImportFileError,
    commit_import,
    preview_import,
)

FIX = Path(__file__).parent / "fixtures"


def _data(name: str) -> bytes:
    return (FIX / name).read_bytes()


async def test_parser_accepts_five_fixture_formats(db_env):
    async with session_scope() as s:
        p1 = await preview_import(
            s, "biz_demo", filename="master_tally.xlsx",
            data=_data("master_tally.xlsx"), import_type="master",
        )
        assert p1["valid_count"] == 3 and p1["error_count"] == 0
        assert p1["totals"]["new_shops"] == 3
        assert p1["sample_rows"][0]["phone"] == "+919811100001"
        assert p1["sample_rows"][1]["phone"] == "+919811100002"
        assert p1["sample_rows"][0]["credit_limit"] == 50000.0

        p2 = await preview_import(
            s, "biz_demo", filename="master_busy.csv",
            data=_data("master_busy.csv"), import_type="master",
        )
        assert p2["valid_count"] == 3 and p2["error_count"] == 0
        assert p2["totals"]["outstanding"] == 6800.5

        p3 = await preview_import(
            s, "biz_demo", filename="invoices_vyapar.xlsx",
            data=_data("invoices_vyapar.xlsx"), import_type="invoices",
        )
        assert p3["valid_count"] == 4 and p3["error_count"] == 0
        amounts = [row["amount_paise"] for row in p3["sample_rows"]]
        assert amounts[0] == 125050 and amounts[2] == 340000

        p4 = await preview_import(
            s, "biz_demo", filename="invoices_udhaar.csv",
            data=_data("invoices_udhaar.csv"), import_type="invoices",
        )
        assert p4["valid_count"] == 3 and p4["error_count"] == 0
        assert p4["sample_rows"][0]["amount_paise"] == 210000

        p5 = await preview_import(
            s, "biz_demo", filename="full_export.xlsx",
            data=_data("full_export.xlsx"), import_type="full",
        )
        assert p5["valid_count"] == 4 and p5["error_count"] == 0
        assert p5["totals"]["new_shops"] == 2
        assert p5["totals"]["outstanding"] == 7250
    async with session_scope() as s:
        rows = (
            await s.execute(
                select(ImportRow).where(ImportRow.import_id == p3["import_id"])
            )
        ).scalars().all()
        dates = sorted(row.parsed_json["due_date"] for row in rows)
        assert dates == ["2027-01-12", "2027-01-13", "2027-01-15", "2027-01-20"]

        rows5 = (
            await s.execute(
                select(ImportRow).where(ImportRow.import_id == p5["import_id"])
            )
        ).scalars().all()
        entity_types = sorted(row.parsed_json["_entity_type"] for row in rows5)
        assert entity_types == ["invoices", "invoices", "master", "master"]


async def test_detect_import_type_from_fixture_files(db_env):
    from app.services.ledger_import import detect_import_type

    assert detect_import_type("master_tally.xlsx", _data("master_tally.xlsx"))[0] == "master"
    assert detect_import_type("master_busy.csv", _data("master_busy.csv"))[0] == "master"
    assert detect_import_type("invoices_vyapar.xlsx", _data("invoices_vyapar.xlsx"))[0] == (
        "invoices"
    )
    assert detect_import_type("invoices_udhaar.csv", _data("invoices_udhaar.csv"))[0] == (
        "invoices"
    )
    assert detect_import_type("full_export.xlsx", _data("full_export.xlsx"))[0] == "full"
    tx = b"Party,Payment Date,Amount,Mode,UTR\nAarav,12-01-2027,500,UPI,U1\n"
    assert detect_import_type("tx.csv", tx)[0] == "transactions"


async def test_bad_rows_rejected_and_only_valid_rows_commit(db_env):
    csv_data = (
        "Shop Name,Phone,Email,Invoice No,Amount,Due Date\n"
        'Good Traders,9811100001,good@traders.in,G-1,"₹1,200.50",12-01-2027\n'
        "Bad Amount,9811100002,bad@traders.in,B-1,abc,12-01-2027\n"
        "Bad Phone,12345,badphone@traders.in,B-2,500,12-01-2027\n"
        "Bad Email,9811100003,not-an-email,B-3,500,12-01-2027\n"
        "Bad Date,9811100004,baddate@traders.in,B-4,500,32-13-2027\n"
        ",9811100005,noname@traders.in,B-5,500,12-01-2027\n"
        "Zero Amount,9811100006,zero@traders.in,B-6,0,12-01-2027\n"
    ).encode()
    async with session_scope() as s:
        res = await preview_import(
            s, "biz_demo", filename="bad.csv", data=csv_data, import_type="invoices"
        )
        assert res["valid_count"] == 1 and res["error_count"] == 6
        messages = [e["message"] for e in res["errors"]]
        assert any("amount not a number" in m for m in messages)
        assert any("phone invalid" in m for m in messages)
        assert any("email invalid" in m for m in messages)
        assert any("invalid due date" in m for m in messages)
        assert any("shop name missing" in m for m in messages)
        assert any("amount must be greater than 0" in m for m in messages)
    async with session_scope() as s:
        out = await commit_import(s, "biz_demo", res["import_id"])
        assert out["imported_shops"] == 1 and out["imported_invoices"] == 1
        assert len(out["errors"]) == 6
    async with session_scope() as s:
        shop = (await s.execute(select(Shop).where(Shop.name == "Good Traders"))).scalar_one()
        assert shop.phone == "+919811100001"
        inv = (await s.execute(select(Invoice).where(Invoice.invoice_no == "G-1"))).scalar_one()
        assert inv.amount_paise == 120050
        assert inv.due_date == date(2027, 1, 12)
        names = set((await s.execute(select(Shop.name))).scalars().all())
        assert "Bad Phone" not in names and "Bad Amount" not in names


async def test_dedupe_shops_by_external_id_and_name_within_file(db_env):
    async with session_scope() as s:
        s.add(Shop(business_id="biz_demo", name="Old Aarav Name", external_id="T-001"))
    async with session_scope() as s:
        res = await preview_import(
            s, "biz_demo", filename="master_tally.xlsx",
            data=_data("master_tally.xlsx"), import_type="master",
        )
        assert res["duplicates"]["shops_existing"] == 1
        assert res["totals"]["new_shops"] == 2
    async with session_scope() as s:
        out = await commit_import(s, "biz_demo", res["import_id"])
        assert out["updated_shops"] == 1 and out["imported_shops"] == 2
        updated = (
            await s.execute(select(Shop).where(Shop.external_id == "T-001"))
        ).scalar_one()
        assert updated.name == "Old Aarav Name"
        assert updated.phone == "+919811100001"
        assert updated.email == "aarav@traders.in"

    dup_csv = (
        b"Shop Name,Phone,External ID\n"
        b"Dup Shop,9811100010,D-1\n"
        b"dup shop,9811100011,\n"
    )
    async with session_scope() as s:
        res2 = await preview_import(
            s, "biz_demo", filename="dup.csv", data=dup_csv, import_type="master"
        )
        assert res2["valid_count"] == 2
        assert res2["totals"]["new_shops"] == 1


async def test_dedupe_invoices_existing_and_within_file(db_env):
    async with session_scope() as s:
        inv = (
            await s.execute(
                select(Invoice).where(Invoice.business_id == "biz_demo").limit(1)
            )
        ).scalar_one()
        shop = (await s.execute(select(Shop).where(Shop.id == inv.shop_id))).scalar_one()
        shop_name, existing_no = shop.name, inv.invoice_no
    csv_data = (
        "Shop Name,Invoice No,Amount,Due Date\n"
        f"{shop_name},{existing_no.lower()},500,12-01-2027\n"
        f"{shop_name},new-dup,600,12-01-2027\n"
        f"{shop_name},NEW-DUP,700,12-01-2027\n"
    ).encode()
    async with session_scope() as s:
        res = await preview_import(
            s, "biz_demo", filename="inv.csv", data=csv_data, import_type="invoices"
        )
        assert res["valid_count"] == 2 and res["error_count"] == 1
        assert res["duplicates"]["invoices_existing"] == 1
        assert "dup invoice" in res["errors"][0]["message"]
        assert res["totals"]["outstanding"] == 600
    async with session_scope() as s:
        out = await commit_import(s, "biz_demo", res["import_id"])
        assert out["imported_invoices"] == 1 and out["skipped_rows"] == 1
        count_new = (
            await s.execute(select(func.count()).select_from(Invoice).where(
                func.lower(Invoice.invoice_no) == "new-dup"
            ))
        ).scalar_one()
        assert count_new == 1


@pytest.mark.parametrize(
    "filename,data,fragment",
    [
        ("empty.csv", b"", "khali"),
        ("old.xls", b"not an xlsx", ".xls"),
        ("wrong.xlsx", b"not a zip", "padhi nahi"),
    ],
)
async def test_empty_wrong_sheet_and_xls_clear_errors(db_env, filename, data, fragment):
    async with session_scope() as s:
        with pytest.raises(ImportFileError) as exc:
            await preview_import(
                s, "biz_demo", filename=filename, data=data, import_type="invoices"
            )
    assert fragment.lower() in str(exc.value).lower()


async def test_wrong_sheet_for_invoices_is_clear(db_env):
    async with session_scope() as s:
        with pytest.raises(ImportFileError) as exc:
            await preview_import(
                s, "biz_demo", filename="master_tally.xlsx",
                data=_data("master_tally.xlsx"), import_type="invoices",
            )
    assert "Expected columns" in str(exc.value)


async def test_imports_mcp_tools_preview_commit_list_cancel_and_failure(db_env, mcp_client):
    settings = get_settings()
    before = 0
    async with session_scope() as s:
        before = (await s.execute(select(func.count()).select_from(Shop))).scalar_one()

    async with mcp_client() as mcp:
        det = await mcp.call(
            "imports", "detect_import_type",
            {"file_preview": "Shop Name, Invoice No, Amount, Due Date"},
        )
        assert det["ok"] and det["type"] == "invoices" and det["confidence"] > 0.8

        staged = import_storage.stage_upload(
            settings, "biz_demo", "master_tally.xlsx", _data("master_tally.xlsx")
        )
        prev = await mcp.call(
            "imports", "preview_import",
            {"file_id": staged["file_id"], "type": "master", "uploaded_by": 12345},
        )
        assert prev["ok"] and prev["valid_count"] == 3
        import_id = prev["import_id"]
        async with session_scope() as s:
            imp = await s.get(Import, import_id)
            assert imp.status == "previewed" and imp.uploaded_by_telegram_id == 12345
            assert Path(imp.file_path).exists()
            assert Path(imp.file_path).name == f"{import_id}_master_tally.xlsx"

        listed = await mcp.call("imports", "list_imports", {"limit": 5})
        assert listed["ok"] and listed["imports"][0]["import_id"] == import_id

        committed = await mcp.call("imports", "commit_import", {"import_id": import_id})
        assert committed["ok"] and committed["imported_shops"] == 3
        again = await mcp.call("imports", "commit_import", {"import_id": import_id})
        assert again["ok"] is False and "status" in again["error"]
        async with session_scope() as s:
            after = (await s.execute(select(func.count()).select_from(Shop))).scalar_one()
            assert after == before + 3
            assert (await s.get(Import, import_id)).status == "committed"

        staged2 = import_storage.stage_upload(
            settings, "biz_demo", "invoices_vyapar.xlsx", _data("invoices_vyapar.xlsx")
        )
        prev2 = await mcp.call(
            "imports", "preview_import",
            {"file_id": staged2["file_id"], "type": "invoices"},
        )
        cancelled = await mcp.call(
            "imports", "cancel_import", {"import_id": prev2["import_id"]}
        )
        assert cancelled["ok"]
        refused = await mcp.call(
            "imports", "commit_import", {"import_id": prev2["import_id"]}
        )
        assert refused["ok"] is False

        bad_staged = import_storage.stage_upload(
            settings, "biz_demo", "bad.csv", b"foo,bar\n1,2\n"
        )
        bad = await mcp.call(
            "imports", "preview_import",
            {"file_id": bad_staged["file_id"], "type": "invoices"},
        )
        assert bad["ok"] is False
        async with session_scope() as s:
            failed = (
                await s.execute(
                    select(Import).where(Import.status == "failed").order_by(
                        Import.created_at.desc()
                    )
                )
            ).scalars().first()
            assert failed is not None and failed.error_message
            assert failed.file_path and Path(failed.file_path).exists()

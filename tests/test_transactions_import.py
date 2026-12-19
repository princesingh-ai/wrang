from datetime import date
from pathlib import Path

from sqlalchemy import func, select

from app.models import Shop, Transaction
from app.models.db import session_scope
from app.services.ledger_import import (
    commit_import,
    detect_import_type,
    preview_import,
)

FIX = Path(__file__).parent / "fixtures"


async def test_transactions_preview_commit_stats_and_bad_rows(db_env):
    csv_data = (
        b"Shop Name,Receipt Date,Amount,Mode,Reference,Invoice No,External ID\n"
        b"Sharma Traders,12-01-2027,1500,UPI,UTR1,INV-A,TX-1\n"
        b"Sharma Traders,13-01-2027,2500,Cash,,,TX-2\n"
        b"Gupta Electricals,14-01-2027,1000,NEFT,UTR3,INV-B,TX-3\n"
        b"Sharma Traders,15-01-2027,0,UPI,,,TX-4\n"
        b"Sharma Traders,bad-date,500,UPI,,,TX-5\n"
        b"Unknown Shop,16-01-2027,500,UPI,,,TX-6\n"
    )
    async with session_scope() as s:
        res = await preview_import(
            s, "biz_demo", filename="tx.csv", data=csv_data, import_type="transactions"
        )
        assert res["valid_count"] == 3 and res["error_count"] == 3
        assert res["transactions"]["total"] == 3
        assert res["transactions"]["new"] == 3
        assert res["transactions"]["shops_affected"] == 2
        messages = [e["message"] for e in res["errors"]]
        assert any("greater than 0" in m for m in messages)
        assert any("invalid transaction date" in m for m in messages)
        assert any("shop not found" in m for m in messages)
        out = await commit_import(s, "biz_demo", res["import_id"])
        assert out["imported_transactions"] == 3
        assert len(out["errors"]) == 3
    async with session_scope() as s:
        sharma = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        assert sharma.total_transactions == 2
        assert float(sharma.total_paid_amount) == 4000.0
        assert sharma.last_transaction_date == date(2027, 1, 13)
        assert sharma.last_transaction_mode == "cash"
        tx = (
            await s.execute(
                select(Transaction).where(Transaction.external_id == "TX-1")
            )
        ).scalar_one()
        assert tx.shop_id == sharma.id
        assert float(tx.amount) == 1500.0
        assert tx.method == "upi" and tx.raw_method == "UPI"
        assert tx.direction == "credit" and tx.source == "import"
        assert tx.invoice_no == "INV-A"


async def test_transactions_dedupe_external_id_and_tuple_reimport(db_env):
    first = (
        b"Shop Name,Payment Date,Paid,Mode,Reference,Invoice No,External ID\n"
        b"Sharma Traders,20-01-2027,700,UPI,UTR10,INV-X,E-1\n"
        b"Sharma Traders,21-01-2027,800,Cash,,INV-Y,\n"
        b"Gupta Electricals,22-01-2027,900,Cheque,CHQ9,,\n"
    )
    async with session_scope() as s:
        res = await preview_import(
            s, "biz_demo", filename="tx.csv", data=first, import_type="transactions"
        )
        out = await commit_import(s, "biz_demo", res["import_id"])
        assert out["imported_transactions"] == 3

    # Same external_id + same tuple rows skip; one new row appends.
    second = (
        b"Shop Name,Payment Date,Paid,Mode,Reference,Invoice No,External ID\n"
        b"Sharma Traders,20-01-2027,700,UPI,UTR10,INV-X,E-1\n"
        b"Sharma Traders,21-01-2027,800,Cash,,INV-Y,\n"
        b"Sharma Traders,23-01-2027,1200,UPI,UTR11,INV-Z,E-2\n"
    )
    async with session_scope() as s:
        res2 = await preview_import(
            s, "biz_demo", filename="tx2.csv", data=second, import_type="transactions"
        )
        assert res2["transactions"]["total"] == 3
        assert res2["transactions"]["new"] == 1
        assert res2["transactions"]["existing"] == 2
        out2 = await commit_import(s, "biz_demo", res2["import_id"])
        assert out2["imported_transactions"] == 1
        assert out2["skipped_rows"] == 2
    async with session_scope() as s:
        count = (
            await s.execute(select(func.count()).select_from(Transaction))
        ).scalar_one()
        assert count == 4
        sharma = (
            await s.execute(select(Shop).where(Shop.name == "Sharma Traders"))
        ).scalar_one()
        assert sharma.total_transactions == 3
        assert float(sharma.total_paid_amount) == 2700.0


async def test_transactions_fixture_detect_preview_commit(db_env):
    data = (FIX / "sample_transactions.xlsx").read_bytes()
    assert detect_import_type("sample_transactions.xlsx", data)[0] == "transactions"
    async with session_scope() as s:
        res = await preview_import(
            s,
            "biz_demo",
            filename="sample_transactions.xlsx",
            data=data,
            import_type="transactions",
        )
        assert res["valid_count"] == 10
        assert res["error_count"] == 0
        assert res["transactions"]["shops_affected"] == 2
        out = await commit_import(s, "biz_demo", res["import_id"])
        assert out["imported_transactions"] == 10


async def test_transactions_missing_id_warns_and_duplicate_rows_skip(db_env):
    csv_data = (
        b"Shop Name,Payment Date,Amount,Invoice No\n"
        b"Sharma Traders,20-01-2027,700,INV-DUP\n"
        b"Sharma Traders,20-01-2027,700,INV-DUP\n"
    )
    warning = (
        "⚠️ 2 transactions have no transaction ID — re-import dedupe will use "
        "date+amount+invoice. Duplicate-looking rows will be skipped on re-import."
    )
    async with session_scope() as s:
        preview = await preview_import(
            s, "biz_demo", filename="tx_no_id.csv", data=csv_data, import_type="transactions"
        )
        assert preview["warnings"] == [warning]
        assert preview["transactions"]["total"] == 2
        assert preview["transactions"]["new"] == 1
        assert preview["transactions"]["existing"] == 1
        assert any(
            row.get("_existing_transaction") for row in preview["sample_rows"]
        )
        committed = await commit_import(s, "biz_demo", preview["import_id"])
        assert committed["imported_transactions"] == 1
        assert committed["skipped_rows"] == 1


async def test_split_invoice_and_payment_columns(db_env):
    csv_data = (
        b"Shop Name,Invoice No,Invoice Date,Amount,Payment Date,Mode,Reference\n"
        b"Sharma Traders,SPLIT-1,01-01-2027,2000,10-01-2027,UPI,UTR77\n"
    )
    async with session_scope() as s:
        res = await preview_import(
            s, "biz_demo", filename="split.csv", data=csv_data, import_type="transactions"
        )
        assert res["valid_count"] == 2
        assert any(
            row.get("_entity_type") == "invoices" for row in res["sample_rows"]
        )
        assert any(
            row.get("_entity_type") == "transactions" for row in res["sample_rows"]
        )
        out = await commit_import(s, "biz_demo", res["import_id"])
        assert out["imported_invoices"] == 1
        assert out["imported_transactions"] == 1
    async with session_scope() as s:
        tx = (
            await s.execute(
                select(Transaction).where(Transaction.invoice_no == "SPLIT-1")
            )
        ).scalar_one()
        assert tx.transaction_date == date(2027, 1, 10)

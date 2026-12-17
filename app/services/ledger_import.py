"""Import shops and opening invoices from CSV/XLSX."""

import csv
import io
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Invoice, Shop
from mcp_servers.common.money import to_paise

REQUIRED = ("shop_name", "invoice_no", "amount", "due_date")


def _norm_headers(headers: list[str]) -> list[str]:
    return [str(h or "").strip().lower().replace(" ", "_") for h in headers]


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:10] if fmt == "%Y-%m-%d" else text, fmt).date()
        except ValueError:
            continue
    return None


def rows_from_bytes(filename: str, data: bytes) -> list[dict[str, Any]]:
    lower = filename.lower()
    if lower.endswith(".csv"):
        text = data.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        rows = []
        for raw in reader:
            rows.append({str(k or "").strip().lower().replace(" ", "_"): v for k, v in raw.items()})
        return rows
    if lower.endswith(".xlsx"):
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        try:
            header = next(it)
        except StopIteration:
            return []
        headers = _norm_headers(list(header))
        rows = []
        for values in it:
            if values is None or all(v is None for v in values):
                continue
            rows.append({headers[i]: values[i] for i in range(min(len(headers), len(values)))})
        return rows
    raise ValueError("unsupported file type; use .csv or .xlsx")


async def import_rows(session: AsyncSession, business_id: str, rows: list[dict[str, Any]]) -> dict:
    shops = {
        sh.name.strip().lower(): sh
        for sh in (await session.execute(select(Shop).where(Shop.business_id == business_id)))
        .scalars()
        .all()
    }
    existing_invoices = set(
        (
            await session.execute(
                select(Invoice.invoice_no).where(Invoice.business_id == business_id)
            )
        )
        .scalars()
        .all()
    )
    summary = {"shops_created": 0, "invoices_created": 0, "skipped": 0, "errors": []}
    for idx, row in enumerate(rows, start=2):
        shop_name = str(row.get("shop_name") or "").strip()
        invoice_no = str(row.get("invoice_no") or "").strip()
        amount = row.get("amount")
        due_date = _parse_date(row.get("due_date"))
        if not shop_name or not invoice_no or amount in (None, "") or due_date is None:
            summary["skipped"] += 1
            summary["errors"].append(f"row {idx}: missing required field")
            continue
        try:
            amount_paise = to_paise(amount)
        except (TypeError, ValueError):
            summary["skipped"] += 1
            summary["errors"].append(f"row {idx}: invalid amount")
            continue
        if amount_paise <= 0:
            summary["skipped"] += 1
            summary["errors"].append(f"row {idx}: non-positive amount")
            continue
        key = shop_name.lower()
        shop = shops.get(key)
        if shop is None:
            shop = Shop(
                business_id=business_id,
                name=shop_name,
                phone=str(row.get("phone") or "") or None,
                language_pref=str(row.get("language_pref") or "hinglish"),
            )
            session.add(shop)
            await session.flush()
            shops[key] = shop
            summary["shops_created"] += 1
        if invoice_no in existing_invoices:
            summary["skipped"] += 1
            continue
        session.add(
            Invoice(
                business_id=business_id,
                shop_id=shop.id,
                invoice_no=invoice_no,
                amount_paise=amount_paise,
                due_date=due_date,
                status="open",
            )
        )
        existing_invoices.add(invoice_no)
        summary["invoices_created"] += 1
    await session.flush()
    return summary


async def import_bytes(session: AsyncSession, business_id: str, filename: str, data: bytes) -> dict:
    rows = rows_from_bytes(filename, data)
    return await import_rows(session, business_id, rows)


async def import_path(session: AsyncSession, business_id: str, path: str | Path) -> dict:
    p = Path(path)
    return await import_bytes(session, business_id, p.name, p.read_bytes())


if __name__ == "__main__":  # pragma: no cover - CLI convenience
    import asyncio
    import sys

    from app.config import get_settings
    from app.models.db import init_models, session_scope

    async def _main() -> None:
        settings = get_settings()
        await init_models()
        async with session_scope() as s:
            res = await import_path(s, settings.business_id, sys.argv[1])
        from app.obs.logging import log_event

        log_event("ledger_import", **res)

    asyncio.run(_main())

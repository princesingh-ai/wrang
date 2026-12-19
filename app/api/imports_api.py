"""Dev-only import helpers: errors CSV (and sample templates added with owner tools)."""

import csv
import io
import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from sqlalchemy import select

from app.config import get_settings
from app.models import Import, ImportRow
from app.models.db import session_scope

router = APIRouter()


@router.get("/dev/imports/{import_id}/errors.csv")
async def import_errors_csv(import_id: str) -> Response:
    settings = get_settings()
    if settings.env != "dev":
        raise HTTPException(status_code=404)
    async with session_scope() as s:
        imp = (
            await s.execute(
                select(Import).where(
                    Import.id == import_id,
                    Import.business_id == settings.business_id,
                )
            )
        ).scalar_one_or_none()
        if imp is None:
            raise HTTPException(status_code=404)
        rows = list(
            (
                await s.execute(
                    select(ImportRow)
                    .where(ImportRow.import_id == import_id, ImportRow.status == "invalid")
                    .order_by(ImportRow.row_index)
                )
            )
            .scalars()
            .all()
        )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["row_index", "error_message", "row_data"])
    for row in rows:
        writer.writerow(
            [
                row.row_index,
                row.error_message or "",
                json.dumps(row.raw_json or {}, ensure_ascii=False, default=str),
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="errors_{import_id}.csv"'},
    )


SAMPLE_MASTER_HEADERS = [
    "Shop Name", "Phone", "WhatsApp Number", "Email", "Credit Limit", "External ID",
    "Outstanding",
]
SAMPLE_MASTER_ROWS = [
    ["Sharma Traders", "9876500001", "9876500001", "sharma@sample.in", 50000, "S-001", 15000],
    ["Sample Electricals", "9876500002", "9876500002", "sample@elec.in", 40000, "S-002", 12000],
    ["Demo Hardware", "9876500003", "9876500003", "demo@hardware.in", 30000, "S-003", 8000],
    ["Test Pharma", "9876500004", "9876500004", "test@pharma.in", 25000, "S-004", 5000],
    ["Sample General Store", "9876500005", "9876500005", "sample@store.in", 15000, "S-005", 3000],
]
SAMPLE_INVOICE_HEADERS = ["Shop Name", "Invoice No", "Bill Amount", "Due Date"]
SAMPLE_INVOICE_ROWS = [
    ["Sharma Traders", "SMP-001", "₹15,000", "15-01-2027"],
    ["Sample Electricals", "SMP-002", "12000", "2027-01-20"],
    ["Demo Hardware", "SMP-003", "8000", "20/01/2027"],
]


@router.get("/dev/sample_ledger.xlsx")
async def sample_ledger_xlsx() -> Response:
    if get_settings().env != "dev":
        raise HTTPException(status_code=404)
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Master"
    ws.append(SAMPLE_MASTER_HEADERS)
    for row in SAMPLE_MASTER_ROWS:
        ws.append(row)
    inv = wb.create_sheet("Invoices")
    inv.append(SAMPLE_INVOICE_HEADERS)
    for row in SAMPLE_INVOICE_ROWS:
        inv.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="sample_ledger.xlsx"'},
    )


@router.get("/dev/sample_ledger.csv")
async def sample_ledger_csv() -> Response:
    if get_settings().env != "dev":
        raise HTTPException(status_code=404)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(SAMPLE_MASTER_HEADERS)
    for row in SAMPLE_MASTER_ROWS:
        writer.writerow(row)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="sample_ledger.csv"'},
    )

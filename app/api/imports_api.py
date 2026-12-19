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

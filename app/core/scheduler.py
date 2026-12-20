"""Daily owner summary scheduler (APScheduler, IST)."""

from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from app.config import Settings, get_settings
from app.core.audit import log_audit
from app.models import OwnerUser
from app.models.db import session_scope

IST = timezone(timedelta(hours=5, minutes=30))


async def run_daily_summary(
    mcp, business_id: str | None = None, settings: Settings | None = None
) -> dict:
    settings = settings or get_settings()
    bid = business_id or settings.business_id
    summary = await mcp.call("ledger", "get_business_summary", {})
    overdue = await mcp.call("ledger", "get_outstanding", {"limit": 5})
    if not summary.get("ok"):
        return {"ok": False, "error": summary.get("error", "summary failed")}
    today = datetime.now(IST).date().isoformat()
    lines = [
        f"Daily summary ({today})",
        f"Total outstanding: Rs.{summary['total_outstanding']} across {summary['count']} invoices.",
        f"Recovered this month: Rs.{summary['recovered_this_month']}.",
    ]
    top = summary.get("top_overdue_shops") or []
    if top:
        lines.append("Top overdue: " + ", ".join(f"{s['name']} Rs.{s['outstanding']}" for s in top))
    if overdue.get("ok"):
        buckets = overdue.get("buckets") or {}
        lines.append("Aging: " + ", ".join(f"{k}: Rs.{v}" for k, v in buckets.items() if v))
    text = "\n".join(lines)
    async with session_scope() as s:
        owners = (
            (
                await s.execute(
                    select(OwnerUser.telegram_id).where(
                        OwnerUser.business_id == bid, OwnerUser.role == "owner"
                    )
                )
            )
            .scalars()
            .all()
        )
    recipients = [str(t) for t in owners] or [str(t) for t in settings.owner_telegram_ids]
    sent = 0
    for chat_id in recipients:
        res = await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": chat_id,
                "channel": "telegram_owner",
                "kind": "text",
                "text": text,
            },
        )
        if res.get("ok"):
            sent += 1
    async with session_scope() as s:
        await log_audit(
            s,
            bid,
            "daily_summary.sent",
            details={"recipients": len(recipients), "sent": sent},
        )
    return {"ok": True, "text": text, "recipients": len(recipients), "sent": sent}


def create_scheduler(mcp, settings: Settings | None = None) -> AsyncIOScheduler:
    settings = settings or get_settings()
    scheduler = AsyncIOScheduler(timezone="Asia/Kolkata")
    scheduler.add_job(
        run_daily_summary,
        CronTrigger(
            hour=settings.daily_summary_hour_ist,
            minute=0,
            timezone="Asia/Kolkata",
        ),
        kwargs={"mcp": mcp, "business_id": settings.business_id, "settings": settings},
        id="daily_summary",
        replace_existing=True,
    )
    return scheduler

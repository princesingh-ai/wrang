"""Campaign approval gate: draft -> pending_approval -> approved -> send, 60-min TTL."""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, Campaign
from app.models.base import utcnow

APPROVAL_TTL_MINUTES = 60


def expires_at_for(created_at: datetime) -> datetime:
    return created_at + timedelta(minutes=APPROVAL_TTL_MINUTES)


async def record_approval(
    session: AsyncSession,
    business_id: str,
    campaign_id: str,
    approved_by: str,
    now: datetime | None = None,
) -> dict:
    now = now or utcnow()
    campaign = (
        await session.execute(
            select(Campaign).where(Campaign.id == campaign_id, Campaign.business_id == business_id)
        )
    ).scalar_one_or_none()
    if campaign is None:
        return {"ok": False, "error": "campaign not found"}

    if campaign.status in ("approved", "sent"):
        if campaign.status == "approved" and campaign.expires_at and now > campaign.expires_at:
            return {"ok": False, "error": "approval expired — re-draft required"}
        return {
            "ok": True,
            "campaign_id": campaign.id,
            "status": campaign.status,
            "idempotent": True,
        }

    if campaign.status != "pending_approval":
        return {"ok": False, "error": f"campaign is {campaign.status}, cannot approve"}

    if campaign.expires_at and now > campaign.expires_at:
        campaign.status = "expired"
        session.add(
            AuditLog(
                business_id=business_id,
                actor_type="system",
                actor_id=approved_by,
                action="campaign.expired",
                entity_type="campaign",
                entity_id=campaign.id,
                details_json={"reason": "approval window expired"},
            )
        )
        return {"ok": False, "error": "approval expired — re-draft required"}

    campaign.status = "approved"
    campaign.approved_at = now
    campaign.approved_by = approved_by
    session.add(
        AuditLog(
            business_id=business_id,
            actor_type="owner",
            actor_id=approved_by,
            action="campaign.approved",
            entity_type="campaign",
            entity_id=campaign.id,
            details_json={"approved_at": now.isoformat()},
        )
    )
    return {"ok": True, "campaign_id": campaign.id, "status": "approved", "idempotent": False}


async def pending_campaigns(
    session: AsyncSession, business_id: str, now: datetime | None = None
) -> list[Campaign]:
    now = now or utcnow()
    rows = (
        (
            await session.execute(
                select(Campaign).where(
                    Campaign.business_id == business_id, Campaign.status == "pending_approval"
                )
            )
        )
        .scalars()
        .all()
    )
    live = []
    for c in rows:
        if c.expires_at and now > c.expires_at:
            c.status = "expired"
            continue
        live.append(c)
    return live


async def check_sendable(
    session: AsyncSession, campaign: Campaign, now: datetime | None = None
) -> str | None:
    """Return None if sendable, else an error string."""
    now = now or utcnow()
    if campaign.status == "expired" or (campaign.expires_at and now > campaign.expires_at):
        if campaign.status != "expired":
            campaign.status = "expired"
        return "approval expired — re-draft required"
    if campaign.status != "approved":
        return "campaign is not approved"
    if campaign.approved_at is None or campaign.approved_at < campaign.created_at:
        return "approval recorded before draft"
    return None

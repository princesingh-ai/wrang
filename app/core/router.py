"""Server-side role resolution by channel chat/sender id. Never trusts prompt text."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import OwnerUser, Shop


async def owner_for_telegram(
    session: AsyncSession, business_id: str, telegram_id: int
) -> OwnerUser | None:
    return (
        await session.execute(
            select(OwnerUser).where(
                OwnerUser.business_id == business_id,
                OwnerUser.telegram_id == telegram_id,
            )
        )
    ).scalar_one_or_none()


async def shop_for_chat(session: AsyncSession, business_id: str, chat_id: int) -> Shop | None:
    return (
        await session.execute(
            select(Shop).where(Shop.business_id == business_id, Shop.telegram_chat_id == chat_id)
        )
    ).scalar_one_or_none()


async def resolve_role(
    session: AsyncSession, business_id: str, channel: str, sender_id: str
) -> str | None:
    try:
        numeric = int(sender_id)
    except (TypeError, ValueError):
        return None
    if "owner" in channel:
        owner = await owner_for_telegram(session, business_id, numeric)
        return owner.role if owner else None
    if "customer" in channel:
        shop = await shop_for_chat(session, business_id, numeric)
        return "shop" if shop else None
    return None

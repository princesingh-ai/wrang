"""Server-side role resolution by channel chat/sender id. Never trusts prompt text."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import OwnerUser, Shop
from app.obs.logging import log_warning


def warn_owner_shop_overlap(*, business_id: str, telegram_id: int, shop: Shop) -> None:
    """Warn when an owner's Telegram id is also mapped as a shop chat id."""
    if get_settings().is_owner(telegram_id):
        log_warning(
            "owner_shop_id_overlap",
            business_id=business_id,
            telegram_id=telegram_id,
            shop_id=shop.id,
            shop_name=shop.name,
            hint=(
                "Do not map the owner Telegram id as shops.telegram_chat_id; "
                "use a second account."
            ),
        )


async def log_owner_shop_overlaps(session: AsyncSession, business_id: str) -> None:
    ids = set(get_settings().owner_telegram_ids)
    owner_rows = (
        (
            await session.execute(
                select(OwnerUser.telegram_id).where(OwnerUser.business_id == business_id)
            )
        )
        .scalars()
        .all()
    )
    ids.update(int(x) for x in owner_rows)
    if not ids:
        return
    shops = (
        (
            await session.execute(
                select(Shop).where(
                    Shop.business_id == business_id,
                    Shop.telegram_chat_id.in_(list(ids)),
                )
            )
        )
        .scalars()
        .all()
    )
    for shop in shops:
        if shop.telegram_chat_id is not None:
            warn_owner_shop_overlap(
                business_id=business_id, telegram_id=int(shop.telegram_chat_id), shop=shop
            )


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

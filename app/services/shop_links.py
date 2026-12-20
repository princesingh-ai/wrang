"""Per-shop Telegram deep-link tokens and resolution helpers."""

from __future__ import annotations

import difflib
import re
import secrets
import string
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Shop, ShopLinkToken
from app.models.base import utcnow

TOKEN_ALPHABET = string.ascii_letters + string.digits
TOKEN_LEN = 16


def is_placeholder_telegram_chat_id(value: object) -> bool:
    if value is None:
        return False
    try:
        numeric = int(str(value))
    except (TypeError, ValueError):
        return True
    return str(numeric).startswith("900000") or numeric < 1_000_000_000 or numeric <= 0


def is_linked_telegram_chat_id(value: object) -> bool:
    return value is not None and not is_placeholder_telegram_chat_id(value)


def new_token() -> str:
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(TOKEN_LEN))


def build_link_url(token: str) -> str:
    username = (get_settings().customer_bot_username or "").strip().lstrip("@")
    if not username:
        raise ValueError("CUSTOMER_BOT_USERNAME configure nahi hai")
    return f"https://t.me/{username}?start=link_{token}"


async def create_link_token(
    session: AsyncSession, shop: Shop, *, ttl_days: int | None = None
) -> ShopLinkToken:
    days = (
        int(ttl_days)
        if ttl_days is not None
        else int(get_settings().import_token_ttl_days)
    )
    token = new_token()
    while (
        await session.execute(select(ShopLinkToken.id).where(ShopLinkToken.token == token))
    ).first() is not None:
        token = new_token()
    row = ShopLinkToken(
        shop_id=shop.id,
        token=token,
        expires_at=utcnow() + timedelta(days=days),
    )
    session.add(row)
    await session.flush()
    return row


async def redeem_link_token(
    session: AsyncSession, business_id: str, token: str, telegram_chat_id: int
) -> tuple[Shop | None, str | None]:
    row = (
        await session.execute(
            select(ShopLinkToken, Shop)
            .join(Shop, Shop.id == ShopLinkToken.shop_id)
            .where(ShopLinkToken.token == token, Shop.business_id == business_id)
        )
    ).first()
    if row is None:
        return None, "invalid"
    link_token, shop = row
    if link_token.used_at is not None:
        return None, "used"
    if link_token.expires_at <= utcnow():
        return None, "expired"
    shop.telegram_chat_id = int(telegram_chat_id)
    link_token.used_at = utcnow()
    await session.flush()
    return shop, None


async def resolve_shop(session: AsyncSession, business_id: str, query: str) -> Shop | None:
    q = (query or "").strip()
    if not q:
        return None
    shops = list(
        (await session.execute(select(Shop).where(Shop.business_id == business_id)))
        .scalars()
        .all()
    )
    for shop in shops:
        if shop.id == q:
            return shop
    ql = q.lower()
    for shop in shops:
        if shop.name.strip().lower() == ql:
            return shop
    for shop in shops:
        if ql in shop.name.strip().lower():
            return shop
    names = {shop.name: shop for shop in shops}
    matches = difflib.get_close_matches(q, list(names.keys()), n=1, cutoff=0.55)
    return names[matches[0]] if matches else None


def normalize_command(text: str) -> tuple[str, str]:
    """Return (command, rest) for '/cmd@bot arg' style Telegram commands."""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return "", stripped
    parts = stripped.split(maxsplit=1)
    command = re.sub(r"@.*$", "", parts[0]).lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    return command, rest

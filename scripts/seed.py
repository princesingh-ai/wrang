"""Seed dev data: 15 shops, 50 invoices, deterministic trust-score history."""

import argparse
import asyncio
import os
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import (
    Base,
    Business,
    Consent,
    Invoice,
    OwnerUser,
    Payment,
    PaymentAllocation,
    Shop,
)
from app.models.base import utcnow
from app.models.db import get_engine, session_scope

# name, language_pref, open invoices (rupees, days_overdue), paid history (count, late_days),
# disputed invoices (rupees), responsiveness
SHOPS: list[dict] = [
    # 5 Reliable — open outstanding totals 151000
    dict(
        name="Sharma Traders",
        lang="hinglish",
        open=[(27000, 12), (15000, 45)],
        paid=[(28000, 0), (22000, 0)],
        disputed=[],
        resp=0.95,
    ),
    dict(
        name="Gupta Electricals",
        lang="hinglish",
        open=[(38000, 22)],
        paid=[(41000, 0), (33000, 0), (25000, 0)],
        disputed=[],
        resp=0.92,
    ),
    dict(
        name="Balaji Hardware",
        lang="hinglish",
        open=[(28000, 35)],
        paid=[(36000, 0), (29000, 0), (18000, 0)],
        disputed=[],
        resp=0.90,
    ),
    dict(
        name="Ramesh Pharma",
        lang="en",
        open=[(25000, 8)],
        paid=[(31000, 0), (27000, 0), (19000, 0)],
        disputed=[],
        resp=0.88,
    ),
    dict(
        name="Verma Traders",
        lang="hinglish",
        open=[(18000, 55)],
        paid=[(24000, 0), (21000, 0), (17000, 0)],
        disputed=[],
        resp=0.90,
    ),
    # 5 Okay — open outstanding totals 70000
    dict(
        name="Singla Traders",
        lang="hinglish",
        open=[(18000, 28)],
        paid=[(15000, 4), (12000, 6), (11000, 3), (9000, 7)],
        disputed=[],
        resp=0.65,
    ),
    dict(
        name="Kohli Distributors",
        lang="hinglish",
        open=[(16000, 40)],
        paid=[(13000, 5), (10000, 8), (8000, 3)],
        disputed=[],
        resp=0.60,
    ),
    dict(
        name="Bansal Brothers",
        lang="hinglish",
        open=[(14000, 18)],
        paid=[(11000, 6), (9000, 4), (7000, 8)],
        disputed=[],
        resp=0.62,
    ),
    dict(
        name="Mehra Store",
        lang="hinglish",
        open=[(12000, 62)],
        paid=[(8000, 5), (6000, 7)],
        disputed=[],
        resp=0.55,
    ),
    dict(
        name="Arora Traders",
        lang="en",
        open=[(10000, 50)],
        paid=[(7000, 4), (5000, 8)],
        disputed=[],
        resp=0.58,
    ),
    # 3 Risky — disputes, late history
    dict(
        name="Sood Enterprises",
        lang="hinglish",
        open=[(20000, 70)],
        paid=[(9000, 25)],
        disputed=[8000],
        resp=0.20,
    ),
    dict(
        name="Malhotra Traders",
        lang="hinglish",
        open=[(15000, 33)],
        paid=[(8000, 30)],
        disputed=[6000],
        resp=0.25,
    ),
    dict(
        name="Khanna Hardware",
        lang="hinglish",
        open=[(10000, 46)],
        paid=[(6000, 35)],
        disputed=[5000],
        resp=0.15,
    ),
    # 2 New — no history
    dict(
        name="Yadav General Store",
        lang="hinglish",
        open=[(5000, 5)],
        paid=[],
        disputed=[],
        resp=0.50,
    ),
    dict(name="Chauhan Traders", lang="en", open=[(3000, 15)], paid=[], disputed=[], resp=0.50),
]


async def seed_business(
    session: AsyncSession,
    business_id: str,
    business_name: str,
    owner_ids: list[int],
    today: date | None = None,
    empty: bool = False,
    dev_shop_chat_id: int | None = None,
    dev_shop_name: str = "Sharma Traders",
) -> None:
    today = today or date.today()
    now = utcnow()
    session.add(Business(id=business_id, name=business_name))
    await session.flush()
    for tg in owner_ids:
        session.add(OwnerUser(business_id=business_id, telegram_id=tg, role="owner"))

    inv_seq = 0
    pay_seq = 0
    for idx, spec in enumerate([] if empty else SHOPS, start=1):
        chat_id = None
        if dev_shop_chat_id is not None and spec["name"].lower() == dev_shop_name.lower():
            chat_id = int(dev_shop_chat_id)
        shop = Shop(
            business_id=business_id,
            name=spec["name"],
            language_pref=spec["lang"],
            responsiveness=spec["resp"],
            telegram_chat_id=chat_id,
        )
        session.add(shop)
        await session.flush()
        session.add(Consent(business_id=business_id, shop_id=shop.id, channel="telegram"))

        # Paid history invoices
        for i, (rupees, late) in enumerate(spec["paid"]):
            inv_seq += 1
            due = today - timedelta(days=30 + i * 25 + idx)
            inv = Invoice(
                business_id=business_id,
                shop_id=shop.id,
                invoice_no=f"INV-{today.year}-{inv_seq:03d}",
                amount_paise=rupees * 100,
                due_date=due,
                status="paid",
            )
            session.add(inv)
            await session.flush()
            paid_at = datetime.combine(due + timedelta(days=late), datetime.min.time()) + timedelta(
                hours=12
            )
            pay_seq += 1
            payment = Payment(
                business_id=business_id,
                shop_id=shop.id,
                amount_paise=rupees * 100,
                source="razorpay_webhook",
                status="captured",
                signature_verified=True,
                razorpay_payment_id=f"pay_seed_{pay_seq}",
                event_id=f"evt_seed_{pay_seq}",
                created_at=paid_at,
            )
            session.add(payment)
            await session.flush()
            session.add(
                PaymentAllocation(
                    payment_id=payment.id,
                    invoice_id=inv.id,
                    amount_paise=rupees * 100,
                    created_at=paid_at,
                )
            )

        # Disputed invoices
        for rupees in spec["disputed"]:
            inv_seq += 1
            session.add(
                Invoice(
                    business_id=business_id,
                    shop_id=shop.id,
                    invoice_no=f"INV-{today.year}-{inv_seq:03d}",
                    amount_paise=rupees * 100,
                    due_date=today - timedelta(days=40 + idx),
                    status="disputed",
                )
            )

        # Open outstanding invoices
        for rupees, days_overdue in spec["open"]:
            inv_seq += 1
            session.add(
                Invoice(
                    business_id=business_id,
                    shop_id=shop.id,
                    invoice_no=f"INV-{today.year}-{inv_seq:03d}",
                    amount_paise=rupees * 100,
                    due_date=today - timedelta(days=days_overdue),
                    status="open",
                    created_at=now,
                )
            )
    await session.flush()


async def main() -> None:
    parser = argparse.ArgumentParser(description="Seed dev data")
    parser.add_argument(
        "--empty", action="store_true", help="create business/owner only, zero shops"
    )
    parser.add_argument(
        "--dev-shop-chat-id",
        type=int,
        default=int(os.getenv("SEED_DEV_SHOP_CHAT_ID") or 0) or None,
        help="explicitly link one dev shop chat id; all other seeded shops stay unlinked",
    )
    parser.add_argument(
        "--dev-shop-name",
        default=os.getenv("SEED_DEV_SHOP_NAME") or "Sharma Traders",
    )
    args = parser.parse_args()
    settings = get_settings()
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with session_scope() as session:
        await seed_business(
            session,
            settings.business_id,
            settings.business_name,
            settings.owner_telegram_ids,
            empty=args.empty,
            dev_shop_chat_id=args.dev_shop_chat_id,
            dev_shop_name=args.dev_shop_name,
        )
    label = "empty business" if args.empty else "business"
    print(f"Seeded {label} {settings.business_id} ({settings.business_name})")


if __name__ == "__main__":
    asyncio.run(main())

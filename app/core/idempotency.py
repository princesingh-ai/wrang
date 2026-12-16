from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ProcessedWebhookEvent


async def claim_webhook_event(
    session: AsyncSession,
    event_id: str,
    payment_id: str,
    provider: str = "razorpay",
) -> bool:
    """Return True the first time (event_id, payment_id) is seen, False on replay."""
    existing = await session.get(ProcessedWebhookEvent, (event_id, payment_id))
    if existing is not None:
        return False
    try:
        async with session.begin_nested():
            session.add(
                ProcessedWebhookEvent(event_id=event_id, payment_id=payment_id, provider=provider)
            )
            await session.flush()
    except IntegrityError:
        return False
    return True

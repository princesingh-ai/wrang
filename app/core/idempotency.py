from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ProcessedWebhookEvent


async def claim_webhook_event(
    session: AsyncSession,
    event_id: str,
    payment_id: str,
    provider: str = "razorpay",
    header_event_id: str | None = None,
) -> bool:
    """Return True the first time this event is seen, False on replay.

    Dedupe key is the x-razorpay-event-id header when present (falling back to
    body event.id); (event_id, payment_id) is the secondary composite guard.
    """
    header_key = header_event_id or event_id
    existing = (
        await session.execute(
            select(ProcessedWebhookEvent.event_id).where(
                or_(
                    ProcessedWebhookEvent.header_event_id == header_key,
                    (ProcessedWebhookEvent.event_id == event_id)
                    & (ProcessedWebhookEvent.payment_id == payment_id),
                )
            )
        )
    ).first()
    if existing is not None:
        return False
    try:
        async with session.begin_nested():
            session.add(
                ProcessedWebhookEvent(
                    header_event_id=header_key,
                    event_id=event_id,
                    payment_id=payment_id,
                    provider=provider,
                )
            )
            await session.flush()
    except IntegrityError:
        return False
    return True

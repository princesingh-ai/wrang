from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow
from app.models.business import new_id


class Interaction(Base):
    __tablename__ = "interactions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), index=True)
    shop_id: Mapped[str | None] = mapped_column(ForeignKey("shops.id"), nullable=True)
    channel: Mapped[str] = mapped_column(String(32), default="telegram")
    direction: Mapped[str] = mapped_column(String(16), default="inbound")
    role: Mapped[str] = mapped_column(String(16), default="owner")
    text: Mapped[str] = mapped_column(Text, default="")
    meta_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[DateTime] = mapped_column(DateTime, default=utcnow, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    business_id: Mapped[str | None] = mapped_column(ForeignKey("businesses.id"), nullable=True)
    actor_type: Mapped[str] = mapped_column(String(32), default="system")
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[DateTime] = mapped_column(DateTime, default=utcnow, nullable=False)


class TelegramUpdate(Base):
    __tablename__ = "telegram_updates"
    __table_args__ = (
        UniqueConstraint("role", "update_id", name="uq_telegram_updates_role_update_id"),
        UniqueConstraint("role", "callback_id", name="uq_telegram_updates_role_callback_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    update_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    callback_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    received_at: Mapped[DateTime] = mapped_column(DateTime, default=utcnow, nullable=False)


class ProcessedWebhookEvent(Base):
    __tablename__ = "processed_webhook_events"

    # Primary dedupe key is the x-razorpay-event-id request header (UNIQUE).
    # (event_id, payment_id) remains the secondary composite key.
    header_event_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, unique=True
    )
    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    payment_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    provider: Mapped[str] = mapped_column(String(24), default="razorpay")
    processed_at: Mapped[DateTime] = mapped_column(DateTime, default=utcnow, nullable=False)

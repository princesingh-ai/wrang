from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow
from app.models.business import new_id


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id"), index=True)
    agent: Mapped[str] = mapped_column(String(32), default="collections")
    status: Mapped[str] = mapped_column(String(24), default="pending_approval")
    target_amount_paise: Mapped[int] = mapped_column(Integer, default=0)
    terms_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[DateTime] = mapped_column(DateTime, default=utcnow, nullable=False)
    approved_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    sent_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)


class CampaignTarget(Base):
    __tablename__ = "campaign_targets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id"), index=True)
    shop_id: Mapped[str] = mapped_column(ForeignKey("shops.id"), index=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    math_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    promised_amount_paise: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[DateTime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

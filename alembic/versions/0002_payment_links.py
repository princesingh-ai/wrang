"""payment links table

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "payment_links",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("business_id", sa.String(32), sa.ForeignKey("businesses.id"), nullable=False),
        sa.Column("shop_id", sa.String(32), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column("invoice_ids_json", sa.JSON(), nullable=False),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("razorpay_link_id", sa.String(128), nullable=False),
        sa.Column("url", sa.String(512), nullable=False),
        sa.Column("campaign_id", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_payment_links_business_id", "payment_links", ["business_id"])
    op.create_index("ix_payment_links_shop_id", "payment_links", ["shop_id"])
    op.create_index("ix_payment_links_razorpay_link_id", "payment_links", ["razorpay_link_id"])


def downgrade() -> None:
    op.drop_table("payment_links")

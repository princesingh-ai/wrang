"""telegram_updates dedupe table

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "telegram_updates",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("business_id", sa.String(length=32), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("update_id", sa.BigInteger(), nullable=True),
        sa.Column("callback_id", sa.String(length=128), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["business_id"], ["businesses.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("role", "update_id", name="uq_telegram_updates_role_update_id"),
        sa.UniqueConstraint(
            "role", "callback_id", name="uq_telegram_updates_role_callback_id"
        ),
    )
    op.create_index(
        "ix_telegram_updates_business_id", "telegram_updates", ["business_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_telegram_updates_business_id", table_name="telegram_updates")
    op.drop_table("telegram_updates")

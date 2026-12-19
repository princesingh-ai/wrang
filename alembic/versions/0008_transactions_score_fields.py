"""transactions import fields, shop credit score columns and override fields

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column("direction", sa.String(length=16), nullable=False, server_default="credit"),
    )
    op.add_column("transactions", sa.Column("external_id", sa.String(length=128), nullable=True))
    op.execute("UPDATE transactions SET source = 'import' WHERE source IS NULL")
    op.alter_column(
        "transactions",
        "source",
        existing_type=sa.String(length=32),
        nullable=False,
        server_default="import",
    )
    op.add_column("transactions", sa.Column("method", sa.String(length=32), nullable=True))
    op.add_column("transactions", sa.Column("raw_method", sa.String(length=128), nullable=True))
    op.create_index(
        "ix_transactions_business_shop_date",
        "transactions",
        ["business_id", "shop_id", "transaction_date"],
    )
    op.create_index(
        "ix_transactions_business_external_id",
        "transactions",
        ["business_id", "external_id"],
        unique=True,
        postgresql_where=sa.text("external_id IS NOT NULL"),
        sqlite_where=sa.text("external_id IS NOT NULL"),
    )

    op.add_column(
        "shops",
        sa.Column("total_transactions", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "shops",
        sa.Column("total_paid_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
    )
    op.add_column("shops", sa.Column("avg_days_late", sa.Numeric(10, 2), nullable=True))
    op.add_column("shops", sa.Column("on_time_pct", sa.Numeric(10, 4), nullable=True))
    op.add_column("shops", sa.Column("last_transaction_date", sa.Date(), nullable=True))
    op.add_column(
        "shops", sa.Column("last_transaction_mode", sa.String(length=32), nullable=True)
    )
    op.add_column("shops", sa.Column("credit_score", sa.Integer(), nullable=True))
    op.add_column("shops", sa.Column("credibility_label", sa.String(length=16), nullable=True))
    op.add_column(
        "shops",
        sa.Column("score_computed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("shops", sa.Column("shop_score_components_json", sa.JSON(), nullable=True))
    op.add_column(
        "shops", sa.Column("score_override_label", sa.String(length=16), nullable=True)
    )
    op.add_column("shops", sa.Column("score_override_reason", sa.Text(), nullable=True))
    op.add_column(
        "shops", sa.Column("overridden_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("shops", sa.Column("overridden_by", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("shops", "overridden_by")
    op.drop_column("shops", "overridden_at")
    op.drop_column("shops", "score_override_reason")
    op.drop_column("shops", "score_override_label")
    op.drop_column("shops", "shop_score_components_json")
    op.drop_column("shops", "score_computed_at")
    op.drop_column("shops", "credibility_label")
    op.drop_column("shops", "credit_score")
    op.drop_column("shops", "last_transaction_mode")
    op.drop_column("shops", "last_transaction_date")
    op.drop_column("shops", "on_time_pct")
    op.drop_column("shops", "avg_days_late")
    op.drop_column("shops", "total_paid_amount")
    op.drop_column("shops", "total_transactions")

    op.drop_index(
        "ix_transactions_business_external_id",
        table_name="transactions",
    )
    op.drop_index("ix_transactions_business_shop_date", table_name="transactions")
    op.drop_column("transactions", "raw_method")
    op.drop_column("transactions", "method")
    op.alter_column(
        "transactions",
        "source",
        existing_type=sa.String(length=32),
        nullable=True,
        server_default=None,
    )
    op.drop_column("transactions", "external_id")
    op.drop_column("transactions", "direction")

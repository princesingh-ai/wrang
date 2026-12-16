"""processed_webhook_events header event id unique

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in inspect(bind).get_columns("processed_webhook_events")}
    if "header_event_id" not in cols:
        op.add_column(
            "processed_webhook_events",
            sa.Column("header_event_id", sa.String(length=128), nullable=True),
        )
        op.create_index(
            "uq_processed_webhook_events_header_event_id",
            "processed_webhook_events",
            ["header_event_id"],
            unique=True,
        )


def downgrade() -> None:
    op.drop_index(
        "uq_processed_webhook_events_header_event_id",
        table_name="processed_webhook_events",
    )
    op.drop_column("processed_webhook_events", "header_event_id")

"""payment links simulator fields

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in inspect(bind).get_columns("payment_links")}
    if "status" not in cols:
        op.add_column(
            "payment_links",
            sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        )
    if "expires_at" not in cols:
        op.add_column("payment_links", sa.Column("expires_at", sa.DateTime(), nullable=True))
    if "notes_json" not in cols:
        op.add_column(
            "payment_links",
            sa.Column("notes_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        )


def downgrade() -> None:
    op.drop_column("payment_links", "notes_json")
    op.drop_column("payment_links", "expires_at")
    op.drop_column("payment_links", "status")

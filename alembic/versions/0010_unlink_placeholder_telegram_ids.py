"""clear placeholder Telegram chat ids

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Placeholder ids from earlier seeds are not real Telegram chats; unlink them so
    # campaigns report telegram_not_linked instead of pretending delivery is possible.
    op.execute(
        sa.text(
            "UPDATE shops SET telegram_chat_id = NULL "
            "WHERE CAST(telegram_chat_id AS TEXT) LIKE '900000%' "
            "OR telegram_chat_id < 1000000000"
        )
    )


def downgrade() -> None:
    # Data cleanup is intentionally irreversible.
    pass

"""shops contact fields, transactions/orders/imports/import_rows/shop_link_tokens

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("shops", sa.Column("email", sa.String(length=320), nullable=True))
    op.add_column("shops", sa.Column("whatsapp_number", sa.String(length=32), nullable=True))
    op.add_column("shops", sa.Column("credit_limit", sa.Numeric(12, 2), nullable=True))
    op.add_column("shops", sa.Column("external_id", sa.String(length=128), nullable=True))
    op.create_index(
        "ix_shops_business_external_id",
        "shops",
        ["business_id", "external_id"],
        unique=True,
    )
    op.create_index(
        "ix_shops_business_lower_name",
        "shops",
        ["business_id", sa.text("lower(name)")],
        unique=False,
    )

    op.create_table(
        "transactions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("business_id", sa.String(length=32), nullable=False),
        sa.Column("shop_id", sa.String(length=32), nullable=True),
        sa.Column("transaction_date", sa.Date(), nullable=True),
        sa.Column("amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("mode", sa.String(length=32), nullable=True),
        sa.Column("reference", sa.String(length=128), nullable=True),
        sa.Column("invoice_no", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["business_id"], ["businesses.id"]),
        sa.ForeignKeyConstraint(["shop_id"], ["shops.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_transactions_business_id", "transactions", ["business_id"])
    op.create_index("ix_transactions_shop_id", "transactions", ["shop_id"])

    op.create_table(
        "orders",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("business_id", sa.String(length=32), nullable=False),
        sa.Column("shop_id", sa.String(length=32), nullable=True),
        sa.Column("order_date", sa.Date(), nullable=True),
        sa.Column("order_no", sa.String(length=64), nullable=True),
        sa.Column("amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=True),
        sa.Column("items_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["business_id"], ["businesses.id"]),
        sa.ForeignKeyConstraint(["shop_id"], ["shops.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_orders_business_id", "orders", ["business_id"])
    op.create_index("ix_orders_shop_id", "orders", ["shop_id"])

    op.create_table(
        "imports",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("business_id", sa.String(length=32), nullable=False),
        sa.Column("type", sa.String(length=24), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("file_path", sa.String(length=512), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("valid_count", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        sa.Column("summary_json", sa.JSON(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("committed_at", sa.DateTime(), nullable=True),
        sa.Column("uploaded_by_telegram_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["business_id"], ["businesses.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_imports_business_id", "imports", ["business_id"])

    op.create_table(
        "import_rows",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("import_id", sa.String(length=32), nullable=False),
        sa.Column("row_index", sa.Integer(), nullable=False),
        sa.Column("raw_json", sa.JSON(), nullable=False),
        sa.Column("parsed_json", sa.JSON(), nullable=True),
        sa.Column("entity_type", sa.String(length=24), nullable=True),
        sa.Column("entity_id", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["import_id"], ["imports.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_import_rows_import_id", "import_rows", ["import_id"])

    op.create_table(
        "shop_link_tokens",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("shop_id", sa.String(length=32), nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["shop_id"], ["shops.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_shop_link_tokens_shop_id", "shop_link_tokens", ["shop_id"])
    op.create_index(
        "ix_shop_link_tokens_token", "shop_link_tokens", ["token"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_shop_link_tokens_token", table_name="shop_link_tokens")
    op.drop_index("ix_shop_link_tokens_shop_id", table_name="shop_link_tokens")
    op.drop_table("shop_link_tokens")
    op.drop_index("ix_import_rows_import_id", table_name="import_rows")
    op.drop_table("import_rows")
    op.drop_index("ix_imports_business_id", table_name="imports")
    op.drop_table("imports")
    op.drop_index("ix_orders_shop_id", table_name="orders")
    op.drop_index("ix_orders_business_id", table_name="orders")
    op.drop_table("orders")
    op.drop_index("ix_transactions_shop_id", table_name="transactions")
    op.drop_index("ix_transactions_business_id", table_name="transactions")
    op.drop_table("transactions")
    op.drop_index("ix_shops_business_lower_name", table_name="shops")
    op.drop_index("ix_shops_business_external_id", table_name="shops")
    op.drop_column("shops", "external_id")
    op.drop_column("shops", "credit_limit")
    op.drop_column("shops", "whatsapp_number")
    op.drop_column("shops", "email")

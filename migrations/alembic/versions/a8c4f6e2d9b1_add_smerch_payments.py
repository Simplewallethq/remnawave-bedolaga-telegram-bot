"""add smerch_payments (счета Smerch)

Revision ID: a8c4f6e2d9b1
Revises: a6c2e8f4b1d7
Create Date: 2026-11-13

Приложение также создаёт отсутствующую таблицу через Base.metadata.create_all.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a8c4f6e2d9b1"
down_revision: Union[str, None] = "a6c2e8f4b1d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "smerch_payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("order_id", sa.String(length=255), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), nullable=True),
        sa.Column("amount_kopeks", sa.Integer(), nullable=False),
        sa.Column(
            "currency", sa.String(length=10), nullable=False, server_default="RUB"
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status", sa.String(length=20), nullable=False, server_default="PENDING"
        ),
        sa.Column("is_paid", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("paid_at", sa.DateTime(), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("callback_payload", sa.JSON(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column(
            "transaction_id",
            sa.Integer(),
            sa.ForeignKey("transactions.id"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index(
        "ix_smerch_payments_order_id", "smerch_payments", ["order_id"], unique=True
    )
    op.create_index(
        "ix_smerch_payments_invoice_id", "smerch_payments", ["invoice_id"], unique=True
    )
    op.create_index(
        "ix_smerch_payments_unpaid_created",
        "smerch_payments",
        ["is_paid", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_smerch_payments_unpaid_created", table_name="smerch_payments")
    op.drop_index("ix_smerch_payments_invoice_id", table_name="smerch_payments")
    op.drop_index("ix_smerch_payments_order_id", table_name="smerch_payments")
    op.drop_table("smerch_payments")

"""add trial_usage_hashes (хеши устройств и Telegram id стёртых аккаунтов)

Revision ID: f3b9d6a2c8e1
Revises: a8c4f6e2d9b1
Create Date: 2026-12-14

Таблицу на старте создаёт и Base.metadata.create_all; этот файл — для истории alembic.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f3b9d6a2c8e1"
down_revision: Union[str, None] = "a8c4f6e2d9b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "trial_usage_hashes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("kind", "hash", name="uq_trial_usage_hashes_kind_hash"),
    )


def downgrade() -> None:
    op.drop_table("trial_usage_hashes")

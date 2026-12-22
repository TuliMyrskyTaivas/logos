"""Add coin weight to positions

COIN positions need the weight of one coin in grams because precious metal
coin quotes differ by weight. The value is optional at the database level so
existing rows can be filled in through the UI; the API requires it for new and
updated COIN positions.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-22 23:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0012"
down_revision: Union[str, None] = "0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"


def upgrade() -> None:
    op.add_column(
        "assets",
        sa.Column("coin_weight", sa.Numeric(precision=20, scale=8), nullable=True),
        schema=SCHEMA,
    )
    op.create_check_constraint(
        "ck_assets_coin_weight",
        "assets",
        "coin_weight IS NULL OR coin_weight > 0",
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint("ck_assets_coin_weight", "assets", type_="check", schema=SCHEMA)
    op.drop_column("assets", "coin_weight", schema=SCHEMA)

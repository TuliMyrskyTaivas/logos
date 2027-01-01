"""Persist whether income automatically credits a CASH row

Imported income rows are created with `credit_cash = false` because their
cash movements come from the broker report as separate INCOME_SETTLEMENT
trades. Editing such an income row must not create a duplicate cash credit.

Revision ID: 0017
Revises: 0016
Create Date: 2027-01-01 02:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0017"
down_revision: Union[str, None] = "0016"
branch_labels: Union[Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"


def upgrade() -> None:
    op.add_column(
        "income_plan_fact",
        sa.Column(
            "credit_cash",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("income_plan_fact", "credit_cash", schema=SCHEMA)

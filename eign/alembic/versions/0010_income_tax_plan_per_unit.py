"""Add income tax rate and plan per-unit amounts

Users get an income tax rate (default 13 %). Income plans store the planned
income per one unit and the tax rate used for that plan.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-20 14:25:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010"
down_revision: Union[str, None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "income_tax_rate",
            sa.Numeric(precision=6, scale=4),
            nullable=False,
            server_default=sa.text("0.13"),
        ),
        schema=SCHEMA,
    )
    op.create_check_constraint(
        "ck_users_income_tax_rate",
        "users",
        "income_tax_rate >= 0 AND income_tax_rate <= 1",
        schema=SCHEMA,
    )

    op.alter_column(
        "income_plan",
        "amount",
        new_column_name="amount_per_unit",
        schema=SCHEMA,
    )
    op.add_column(
        "income_plan",
        sa.Column(
            "tax_rate",
            sa.Numeric(precision=6, scale=4),
            nullable=False,
            server_default=sa.text("0.13"),
        ),
        schema=SCHEMA,
    )
    op.create_check_constraint(
        "ck_income_plan_tax_rate",
        "income_plan",
        "tax_rate >= 0 AND tax_rate <= 1",
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint("ck_income_plan_tax_rate", "income_plan", schema=SCHEMA)
    op.drop_column("income_plan", "tax_rate", schema=SCHEMA)
    op.alter_column(
        "income_plan",
        "amount_per_unit",
        new_column_name="amount",
        schema=SCHEMA,
    )

    op.drop_constraint("ck_users_income_tax_rate", "users", schema=SCHEMA)
    op.drop_column("users", "income_tax_rate", schema=SCHEMA)

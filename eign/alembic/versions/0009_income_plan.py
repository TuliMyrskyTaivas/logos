"""Add income plan table

Stores planned income payments per position and month. Actual income stays in
`income_plan_fact`; the plan progress is derived from actual rows with the same
position, month, income type and currency.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-20 14:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009"
down_revision: Union[str, None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"
FRONTEND_ROLE = "eign_frontend"
BACKEND_ROLE = "eign_backend"


def upgrade() -> None:
    op.create_table(
        "income_plan",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("income_type", sa.String(length=16), nullable=False),
        sa.Column(
            "currency",
            sa.CHAR(length=3),
            nullable=False,
            server_default=sa.text("'RUB'"),
        ),
        sa.Column("amount", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'planned'"),
        ),
        sa.Column("note", sa.String(length=512), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "income_type IN ('dividend', 'coupon', 'interest', 'other')",
            name="ck_income_plan_type",
        ),
        sa.CheckConstraint(
            "status IN ('planned', 'cancelled')", name="ck_income_plan_status"
        ),
        sa.CheckConstraint("amount > 0", name="ck_income_plan_amount_positive"),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            [f"{SCHEMA}.assets.id"],
            name="fk_income_plan_asset",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            [f"{SCHEMA}.users.id"],
            name="fk_income_plan_owner",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_income_plan"),
        sa.UniqueConstraint(
            "owner_id",
            "asset_id",
            "month",
            "income_type",
            name="uq_income_plan_owner_asset_month_type",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_income_plan_owner_month",
        "income_plan",
        ["owner_id", "month"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_income_plan_asset_month",
        "income_plan",
        ["asset_id", "month"],
        schema=SCHEMA,
    )

    op.execute(
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {SCHEMA} "
        f"TO {FRONTEND_ROLE}, {BACKEND_ROLE}"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {SCHEMA}.income_plan "
        f"TO {FRONTEND_ROLE}"
    )
    op.execute(
        f"GRANT SELECT ON TABLE {SCHEMA}.income_plan TO {BACKEND_ROLE}"
    )


def downgrade() -> None:
    op.drop_index("ix_income_plan_asset_month", table_name="income_plan", schema=SCHEMA)
    op.drop_index("ix_income_plan_owner_month", table_name="income_plan", schema=SCHEMA)
    op.drop_table("income_plan", schema=SCHEMA)

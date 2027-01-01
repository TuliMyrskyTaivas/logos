"""Full-account cash movement roles and trade links

Introduces technical cash-movement roles in `trades` and links technical cash
rows to the security trade or income fact they settle. The service always
uses full-account accounting: cash balances are represented by CASH assets,
external flows are DEPOSIT/WITHDRAWAL trades, and all other cash movements are
internal.

Revision ID: 0015
Revises: 0014
Create Date: 2027-01-01 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0015"
down_revision: Union[str, None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"

OLD_TRADE_ROLES = (
    "trade_role IN ('TRADE', 'OPENING_BALANCE', 'REDEMPTION', "
    "'TRANSFER', 'CONVERSION', 'SPLIT_CREDIT', 'TAX_REBALANCE')"
)
NEW_TRADE_ROLES = (
    "trade_role IN ('TRADE', 'OPENING_BALANCE', 'REDEMPTION', "
    "'TRANSFER', 'CONVERSION', 'SPLIT_CREDIT', 'TAX_REBALANCE', "
    "'DEPOSIT', 'WITHDRAWAL', 'TRADE_SETTLEMENT', 'INCOME_SETTLEMENT', "
    "'CASH_FEE', 'CASH_TAX', 'CASH_CONVERSION', 'CASH_TRANSFER', "
    "'CASH_ADJUSTMENT')"
)


def upgrade() -> None:
    op.drop_constraint("ck_trades_trade_role", "trades", type_="check", schema=SCHEMA)
    op.create_check_constraint(
        "ck_trades_trade_role",
        "trades",
        NEW_TRADE_ROLES,
        schema=SCHEMA,
    )

    op.add_column(
        "trades",
        sa.Column("linked_trade_id", sa.Integer(), nullable=True),
        schema=SCHEMA,
    )
    op.create_foreign_key(
        "fk_trades_linked_trade",
        "trades",
        "trades",
        ["linked_trade_id"],
        ["id"],
        source_schema=SCHEMA,
        referent_schema=SCHEMA,
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_trades_linked_trade",
        "trades",
        ["linked_trade_id"],
        schema=SCHEMA,
    )

    op.add_column(
        "trades",
        sa.Column("linked_income_id", sa.Integer(), nullable=True),
        schema=SCHEMA,
    )
    op.create_foreign_key(
        "fk_trades_linked_income",
        "trades",
        "income_plan_fact",
        ["linked_income_id"],
        ["id"],
        source_schema=SCHEMA,
        referent_schema=SCHEMA,
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_trades_linked_income",
        "trades",
        ["linked_income_id"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_trades_linked_income", table_name="trades", schema=SCHEMA)
    op.drop_constraint(
        "fk_trades_linked_income", "trades", type_="foreignkey", schema=SCHEMA
    )
    op.drop_column("trades", "linked_income_id", schema=SCHEMA)

    op.drop_index("ix_trades_linked_trade", table_name="trades", schema=SCHEMA)
    op.drop_constraint(
        "fk_trades_linked_trade", "trades", type_="foreignkey", schema=SCHEMA
    )
    op.drop_column("trades", "linked_trade_id", schema=SCHEMA)

    op.drop_constraint("ck_trades_trade_role", "trades", type_="check", schema=SCHEMA)
    op.create_check_constraint(
        "ck_trades_trade_role",
        "trades",
        OLD_TRADE_ROLES,
        schema=SCHEMA,
    )

"""Default affects_cash_flow to false

In full-account accounting only external cash flows (DEPOSIT/WITHDRAWAL and
external in-kind transfers) participate in TWR/XIRR. All other trades are
internal by default.

Revision ID: 0016
Revises: 0015
Create Date: 2027-01-01 01:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0016"
down_revision: Union[str, None] = "0015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"


def upgrade() -> None:
    op.alter_column(
        "trades",
        "affects_cash_flow",
        server_default=sa.text("false"),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.alter_column(
        "trades",
        "affects_cash_flow",
        server_default=sa.text("true"),
        schema=SCHEMA,
    )

"""Allow the same position at different custodians

The unique key on `assets` now includes `custodian`, so a user can hold the
same asset at several brokers. `NULLS NOT DISTINCT` keeps positions without a
custodian unique per owner and name.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-19 10:10:00.000000
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"


def upgrade() -> None:
    op.drop_constraint("uq_assets_owner_name", "assets", type_="unique", schema=SCHEMA)
    op.create_unique_constraint(
        "uq_assets_owner_name_custodian",
        "assets",
        ["owner_id", "name", "custodian"],
        schema=SCHEMA,
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_assets_owner_name_custodian", "assets", type_="unique", schema=SCHEMA
    )
    op.create_unique_constraint(
        "uq_assets_owner_name", "assets", ["owner_id", "name"], schema=SCHEMA
    )

"""Allow the backend role to replace same-month valuation snapshots

Retrospective backfill and the monthly job now keep one snapshot per calendar
month on the last MOEX trading day. Replacing an older snapshot from the 1st of
the same month (or any other date) requires DELETE on `valuations` in addition
to the existing DELETE grant on `valuation_items`.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-27 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0013"
down_revision: Union[str, None] = "0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"


def upgrade() -> None:
    op.execute(f"GRANT DELETE ON TABLE {SCHEMA}.valuations TO eign_backend")


def downgrade() -> None:
    op.execute(f"REVOKE DELETE ON TABLE {SCHEMA}.valuations FROM eign_backend")

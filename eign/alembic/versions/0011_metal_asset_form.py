"""Add metal form to positions

METAL positions now record how the metal is held: `BULLION`, `COIN` or
`PAPER` (exchange-traded metal). Existing metal positions are treated as
bullion by default; the exchange-traded VTB gold position (GLDRUB) is
classified as paper metal and gets its MOEX ticker.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-22 22:30:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0011"
down_revision: Union[str, None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"


def upgrade() -> None:
    op.add_column(
        "assets",
        sa.Column("metal_form", sa.String(length=16), nullable=True),
        schema=SCHEMA,
    )
    op.create_check_constraint(
        "ck_assets_metal_form",
        "assets",
        "metal_form IS NULL OR metal_form IN ('BULLION', 'COIN', 'PAPER')",
        schema=SCHEMA,
    )
    op.create_check_constraint(
        "ck_assets_metal_form_code",
        "assets",
        "metal_form IS NULL OR metal_code IS NOT NULL",
        schema=SCHEMA,
    )

    # Existing metal positions become bullion unless they are known MOEX gold.
    op.execute(
        f"""
        UPDATE {SCHEMA}.assets
        SET metal_form = 'BULLION'
        WHERE metal_form IS NULL
          AND asset_class_id = (
              SELECT id FROM {SCHEMA}.asset_classes WHERE code = 'METAL'
          )
        """
    )
    op.execute(
        f"""
        UPDATE {SCHEMA}.assets
        SET metal_form = 'PAPER',
            ticker = COALESCE(NULLIF(BTRIM(ticker), ''), 'GLDRUB_TOM'),
            unit = 'g'
        WHERE metal_form = 'BULLION'
          AND asset_class_id = (
              SELECT id FROM {SCHEMA}.asset_classes WHERE code = 'METAL'
          )
          AND (
              UPPER(COALESCE(ticker, '')) LIKE 'GLDRUB%'
              OR (
                  UPPER(BTRIM(name)) = 'ЗОЛОТО'
                  AND BTRIM(COALESCE(custodian, '')) ILIKE '%ВТБ%'
              )
          )
        """
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_assets_metal_form_code", "assets", type_="check", schema=SCHEMA
    )
    op.drop_constraint("ck_assets_metal_form", "assets", type_="check", schema=SCHEMA)
    op.drop_column("assets", "metal_form", schema=SCHEMA)

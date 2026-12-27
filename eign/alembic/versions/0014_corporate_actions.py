"""Corporate actions and technical trades

Adds the `corporate_actions` table and lets `trades` distinguish ordinary
trades from technical records (opening balances, transfers, split credits).
The migration also corrects the Novabev (RU000A0HL5M1) 8:1 split that VTB
booked as a conversion/purchase on 2024-12-13.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-27 10:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0014"
down_revision: Union[str, None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "eign"
NOVABEV_ISIN = "RU000A0HL5M1"
NOVABEV_SPLIT_DATE = "2024-08-20"
NOVABEV_SPLIT_TRADE_DATE = "2024-12-13"


def upgrade() -> None:
    op.create_table(
        "corporate_actions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("action_type", sa.String(length=16), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("ratio_from", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("ratio_to", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("note", sa.String(length=512), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "action_type IN ('SPLIT', 'CONSOLIDATION', 'CONVERSION')",
            name="ck_corporate_actions_type",
        ),
        sa.CheckConstraint(
            "ratio_from > 0 AND ratio_to > 0",
            name="ck_corporate_actions_ratio",
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            [f"{SCHEMA}.assets.id"],
            name="fk_corporate_actions_asset",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_corporate_actions"),
        sa.UniqueConstraint(
            "asset_id",
            "effective_date",
            "action_type",
            name="uq_corporate_actions_asset_date_type",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_corporate_actions_asset_date",
        "corporate_actions",
        ["asset_id", "effective_date"],
        schema=SCHEMA,
    )

    op.add_column(
        "trades",
        sa.Column(
            "trade_role",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'TRADE'"),
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "trades",
        sa.Column(
            "affects_quantity",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "trades",
        sa.Column(
            "affects_cash_flow",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "trades",
        sa.Column("corporate_action_id", sa.Integer(), nullable=True),
        schema=SCHEMA,
    )
    op.create_foreign_key(
        "fk_trades_corporate_action",
        "trades",
        "corporate_actions",
        ["corporate_action_id"],
        ["id"],
        source_schema=SCHEMA,
        referent_schema=SCHEMA,
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        "ck_trades_trade_role",
        "trades",
        "trade_role IN ('TRADE', 'OPENING_BALANCE', 'REDEMPTION', "
        "'TRANSFER', 'CONVERSION', 'SPLIT_CREDIT', 'TAX_REBALANCE')",
        schema=SCHEMA,
    )

    op.execute(
        f"GRANT SELECT ON TABLE {SCHEMA}.corporate_actions TO eign_frontend, eign_backend"
    )
    op.execute(
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {SCHEMA} "
        "TO eign_frontend, eign_backend"
    )

    # Data correction for the Novabev 8:1 split that VTB booked as a
    # conversion of 1540 shares on 2024-12-13. The real effective date of the
    # price change in MOEX history is 2024-08-20.
    bind = op.get_bind()
    asset_ids = list(
        bind.execute(
            sa.text(
                f"SELECT id FROM {SCHEMA}.assets WHERE UPPER(isin) = :isin"
            ),
            {"isin": NOVABEV_ISIN},
        ).scalars()
    )
    for asset_id in asset_ids:
        action_id = bind.execute(
            sa.text(
                f"""
                INSERT INTO {SCHEMA}.corporate_actions
                    (asset_id, action_type, effective_date, ratio_from, ratio_to, note)
                VALUES
                    (:asset_id, 'SPLIT', :effective_date, 1, 8, :note)
                ON CONFLICT (asset_id, effective_date, action_type)
                DO UPDATE SET ratio_from = EXCLUDED.ratio_from,
                              ratio_to = EXCLUDED.ratio_to,
                              note = EXCLUDED.note
                RETURNING id
                """
            ),
            {
                "asset_id": asset_id,
                "effective_date": NOVABEV_SPLIT_DATE,
                "note": "Novabev 8:1 split booked by VTB as a conversion/purchase",
            },
        ).scalar_one()
        bind.execute(
            sa.text(
                f"""
                UPDATE {SCHEMA}.trades
                SET trade_role = 'SPLIT_CREDIT',
                    affects_quantity = false,
                    affects_cash_flow = false,
                    corporate_action_id = :action_id
                WHERE asset_id = :asset_id
                  AND trade_date = :trade_date
                  AND trade_type = 'BUY'
                  AND quantity = 1540
                  AND price = 512
                """
            ),
            {
                "action_id": action_id,
                "asset_id": asset_id,
                "trade_date": NOVABEV_SPLIT_TRADE_DATE,
            },
        )


def downgrade() -> None:
    op.drop_constraint("ck_trades_trade_role", "trades", type_="check", schema=SCHEMA)
    op.drop_constraint(
        "fk_trades_corporate_action", "trades", type_="foreignkey", schema=SCHEMA
    )
    op.drop_column("trades", "corporate_action_id", schema=SCHEMA)
    op.drop_column("trades", "affects_cash_flow", schema=SCHEMA)
    op.drop_column("trades", "affects_quantity", schema=SCHEMA)
    op.drop_column("trades", "trade_role", schema=SCHEMA)
    op.drop_index(
        "ix_corporate_actions_asset_date", table_name="corporate_actions", schema=SCHEMA
    )
    op.drop_table("corporate_actions", schema=SCHEMA)

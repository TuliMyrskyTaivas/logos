from __future__ import annotations

from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .holdings import load_corporate_actions
from .models import Asset as AssetModel
from .models import AssetClass as AssetClassModel
from .models import Trade as TradeModel

CASH_CLASS_CODE = "CASH"

CASH_TRADE_ROLES = frozenset(
    {
        "OPENING_BALANCE",
        "DEPOSIT",
        "WITHDRAWAL",
        "TRADE_SETTLEMENT",
        "INCOME_SETTLEMENT",
        "CASH_FEE",
        "CASH_TAX",
        "CASH_CONVERSION",
        "CASH_TRANSFER",
        "CASH_ADJUSTMENT",
    }
)
SECURITY_TRADE_ROLES = frozenset(
    {
        "TRADE",
        "OPENING_BALANCE",
        "REDEMPTION",
        "TRANSFER",
        "CONVERSION",
        "SPLIT_CREDIT",
        "TAX_REBALANCE",
    }
)
# Security trades that are settled with cash and therefore need a CASH account.
CASH_SETTLED_SECURITY_ROLES = frozenset({"TRADE", "REDEMPTION"})
# Only real money entering/leaving the portfolio and in-kind external
# transfers affect TWR/XIRR flows.
EXTERNAL_CASH_FLOW_ROLES = frozenset({"DEPOSIT", "WITHDRAWAL", "TRANSFER"})
# Roles shown in the regular trades journal; everything else is a technical row.
USER_TRADE_ROLES = frozenset({"TRADE", "DEPOSIT", "WITHDRAWAL"})


def is_cash_asset(asset: AssetModel) -> bool:
    """Whether the position is a cash balance (its trades move money)."""
    return asset.asset_class.code == CASH_CLASS_CODE


def affects_cash_flow_for_role(trade_role: str) -> bool:
    return trade_role in EXTERNAL_CASH_FLOW_ROLES


def affects_quantity_for_role(trade_role: str) -> bool:
    return trade_role != "SPLIT_CREDIT"


def validate_trade_role(asset: AssetModel, trade_role: str) -> None:
    """Reject roles that do not belong to the asset class."""
    allowed = CASH_TRADE_ROLES if is_cash_asset(asset) else SECURITY_TRADE_ROLES
    if trade_role not in allowed:
        kind = "CASH" if is_cash_asset(asset) else "non-CASH"
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Trade role {trade_role} is not allowed for {kind} positions",
        )


def resolve_cash_asset(
    session: Session,
    owner_id: int,
    *,
    currency: str,
    custodian: str | None,
    cash_asset_id: int | None = None,
) -> AssetModel:
    """Find the CASH account matching a currency and custodian."""
    if cash_asset_id is not None:
        asset = session.execute(
            select(AssetModel)
            .options(joinedload(AssetModel.asset_class))
            .where(AssetModel.id == cash_asset_id, AssetModel.owner_id == owner_id)
        ).scalar_one_or_none()
        if asset is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Cash asset not found"
            )
        if not is_cash_asset(asset):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="settlementAssetId must reference a CASH position",
            )
        if asset.currency != currency:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"Cash position currency {asset.currency} does not match "
                    f"trade currency {currency}"
                ),
            )
        if asset.custodian != custodian:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"Cash position custodian {asset.custodian!r} does not match "
                    f"position custodian {custodian!r}"
                ),
            )
        return asset

    stmt = (
        select(AssetModel)
        .options(joinedload(AssetModel.asset_class))
        .join(AssetModel.asset_class)
        .where(
            AssetModel.owner_id == owner_id,
            AssetClassModel.code == CASH_CLASS_CODE,
            AssetModel.currency == currency,
        )
    )
    if custodian is None:
        stmt = stmt.where(AssetModel.custodian.is_(None))
    else:
        stmt = stmt.where(AssetModel.custodian == custodian)
    rows = list(session.execute(stmt).scalars().all())
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"No CASH position found for currency {currency} and custodian "
                f"{custodian!r}; create a CASH position or pass settlementAssetId"
            ),
        )
    if len(rows) > 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Multiple CASH positions found for currency {currency} and "
                f"custodian {custodian!r}; pass settlementAssetId"
            ),
        )
    return rows[0]


def _format_quantity(value: Decimal) -> str:
    """Render a quantity without insignificant trailing zeros."""
    return format(value.normalize(), "f")


def recalculate_position(session: Session, asset: AssetModel) -> None:
    """Rebuild position quantity and average cost from the trade history.

    Trades are replayed in chronological order using weighted average cost:
    buys increase the cost basis (including commission), sells remove a
    proportional part of it, so the average price is unchanged by a sale.
    """
    trades = session.execute(
        select(TradeModel)
        .where(
            TradeModel.asset_id == asset.id,
            TradeModel.affects_quantity.is_(True),
        )
        .order_by(TradeModel.trade_date, TradeModel.id)
    ).scalars().all()
    actions = load_corporate_actions(session, {asset.id}).get(asset.id, [])

    quantity = Decimal("0")
    cost = Decimal("0")
    trade_index = 0
    action_index = 0
    while True:
        trade = trades[trade_index] if trade_index < len(trades) else None
        action = actions[action_index] if action_index < len(actions) else None
        if action is not None and (
            trade is None or action.effective_date <= trade.trade_date
        ):
            quantity *= action.factor
            action_index += 1
            continue
        if trade is None:
            break

        if trade.trade_type == "BUY":
            quantity += trade.quantity
            cost += trade.quantity * trade.price + trade.fee
            trade_index += 1
            continue

        if trade.quantity > quantity:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Trade {trade.id} sells {_format_quantity(trade.quantity)} units, "
                    f"but only {_format_quantity(quantity)} are held at that moment"
                ),
            )
        cost -= cost * trade.quantity / quantity if quantity else Decimal("0")
        quantity -= trade.quantity
        if quantity == 0:
            cost = Decimal("0")
        trade_index += 1

    asset.quantity = quantity
    asset.avg_purchase_price = cost / quantity if quantity > 0 else None

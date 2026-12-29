from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from ..auth import get_current_user
from ..database import get_frontend_db
from ..holdings import load_corporate_actions
from ..models import Asset as AssetModel
from ..models import Trade as TradeModel
from ..models import User as UserModel
from ..schemas import (
    SortDirection,
    Trade,
    TradeCreate,
    TradePage,
    TradeSortField,
    TradeType,
    TradeUpdate,
)

router = APIRouter(prefix="/trades", tags=["trades"])

CASH_CLASS_CODE = "CASH"


def _is_cash_asset(asset: AssetModel) -> bool:
    """Whether the position is a cash balance (its trades move money)."""
    return asset.asset_class.code == CASH_CLASS_CODE


def to_api_trade(trade: TradeModel) -> Trade:
    """Convert the ORM trade into the API representation."""
    return Trade(
        id=trade.id,
        assetId=trade.asset_id,
        tradeType=cast(TradeType, trade.trade_type),
        tradeDate=trade.trade_date,
        quantity=float(trade.quantity),
        price=float(trade.price),
        amount=float(trade.quantity * trade.price),
        fee=float(trade.fee),
        currency=trade.currency,
        note=trade.note,
        createdAt=trade.created_at,
    )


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
        trade = (
            trades[trade_index] if trade_index < len(trades) else None
        )
        action = (
            actions[action_index] if action_index < len(actions) else None
        )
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


def _get_owned_asset(session: Session, owner_id: int, asset_id: int) -> AssetModel:
    asset = session.execute(
        select(AssetModel)
        .options(joinedload(AssetModel.asset_class))
        .where(AssetModel.id == asset_id, AssetModel.owner_id == owner_id)
    ).scalar_one_or_none()
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found"
        )
    return asset


def _get_owned_trade(session: Session, owner_id: int, trade_id: int) -> TradeModel:
    trade = session.execute(
        select(TradeModel).where(
            TradeModel.id == trade_id, TradeModel.owner_id == owner_id
        )
    ).scalar_one_or_none()
    if trade is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Trade not found"
        )
    return trade


def _resolve_currency(asset: AssetModel, currency: str | None) -> str:
    """Trades are recorded in the position currency; mixed currencies are not supported yet."""
    if currency is None:
        return asset.currency
    if currency != asset.currency:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Trade currency {currency} does not match the position "
                f"currency {asset.currency}"
            ),
        )
    return currency


@router.get("", response_model=list[Trade] | TradePage, summary="List trades")
def list_trades(
    assetId: int | None = None,
    tradeType: TradeType | None = None,
    dateFrom: date | None = None,
    dateTo: date | None = None,
    sortBy: TradeSortField | None = None,
    sortDir: SortDirection = "asc",
    limit: int | None = Query(default=None, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> list[Trade] | TradePage:
    """Return the current user's trades with optional filtering, sorting and paging."""
    conditions = [TradeModel.owner_id == user.id]
    if assetId is not None:
        conditions.append(TradeModel.asset_id == assetId)
    if tradeType is not None:
        conditions.append(TradeModel.trade_type == tradeType)
    if dateFrom is not None:
        conditions.append(TradeModel.trade_date >= dateFrom)
    if dateTo is not None:
        conditions.append(TradeModel.trade_date <= dateTo)

    stmt = select(TradeModel).where(*conditions)
    if sortBy is None:
        stmt = stmt.order_by(TradeModel.trade_date.desc(), TradeModel.id.desc())
    else:
        if sortBy == "tradeDate":
            order_column = TradeModel.trade_date
        elif sortBy == "tradeType":
            order_column = TradeModel.trade_type
        elif sortBy == "quantity":
            order_column = TradeModel.quantity
        elif sortBy == "price":
            order_column = TradeModel.price
        else:
            order_column = TradeModel.fee
        if sortDir == "desc":
            stmt = stmt.order_by(order_column.desc(), TradeModel.id.desc())
        else:
            stmt = stmt.order_by(order_column.asc(), TradeModel.id.asc())

    if limit is not None:
        total = session.execute(
            select(func.count()).select_from(TradeModel).where(*conditions)
        ).scalar_one()
        trades = session.execute(stmt.limit(limit).offset(offset)).scalars().all()
        return TradePage(
            items=[to_api_trade(trade) for trade in trades],
            total=total,
            limit=limit,
            offset=offset,
        )

    if offset:
        stmt = stmt.offset(offset)
    trades = session.execute(stmt).scalars().all()
    return [to_api_trade(trade) for trade in trades]


@router.post(
    "", response_model=Trade, status_code=status.HTTP_201_CREATED, summary="Register a trade"
)
def create_trade(
    payload: TradeCreate,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> Trade:
    """Register a buy or sell and recalculate the position."""
    asset = _get_owned_asset(session, user.id, payload.assetId)
    currency = _resolve_currency(asset, payload.currency)

    if _is_cash_asset(asset):
        if payload.amount is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="amount is required for CASH trades",
            )
        if payload.quantity is not None or payload.price is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="quantity and price are not allowed for CASH trades",
            )
        quantity = Decimal(str(payload.amount))
        price = Decimal("1")
        fee = Decimal("0")
    else:
        if payload.amount is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="amount is only allowed for CASH trades",
            )
        if payload.quantity is None or payload.price is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="quantity and price are required for non-CASH trades",
            )
        quantity = Decimal(str(payload.quantity))
        price = Decimal(str(payload.price))
        fee = Decimal(str(payload.fee))

    trade = TradeModel(
        owner_id=user.id,
        asset=asset,
        trade_type=payload.tradeType,
        trade_date=payload.tradeDate,
        quantity=quantity,
        price=price,
        fee=fee,
        currency=currency,
        note=payload.note,
    )
    session.add(trade)
    session.flush()

    recalculate_position(session, asset)
    asset.current_price = trade.price

    session.commit()
    session.refresh(trade)
    return to_api_trade(trade)


@router.patch("/{tradeId}", response_model=Trade, summary="Correct a trade")
def update_trade(
    tradeId: int,
    payload: TradeUpdate,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> Trade:
    """Correct a trade; the whole position is recalculated afterwards."""
    trade = _get_owned_trade(session, user.id, tradeId)
    asset = _get_owned_asset(session, user.id, trade.asset_id)
    data = payload.model_dump(exclude_unset=True)
    is_cash = _is_cash_asset(asset)

    if is_cash:
        if data.get("quantity") is not None or data.get("price") is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="quantity and price are not allowed for CASH trades",
            )
    elif data.get("amount") is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="amount is only allowed for CASH trades",
        )

    if "currency" in data and data["currency"] is not None:
        trade.currency = _resolve_currency(asset, data["currency"])
    if "tradeType" in data and data["tradeType"] is not None:
        trade.trade_type = data["tradeType"]
    if "tradeDate" in data and data["tradeDate"] is not None:
        trade.trade_date = data["tradeDate"]
    if is_cash:
        if data.get("amount") is not None:
            trade.quantity = Decimal(str(data["amount"]))
            trade.price = Decimal("1")
        trade.fee = Decimal("0")
    else:
        if "quantity" in data and data["quantity"] is not None:
            trade.quantity = Decimal(str(data["quantity"]))
        if "price" in data and data["price"] is not None:
            trade.price = Decimal(str(data["price"]))
        if "fee" in data and data["fee"] is not None:
            trade.fee = Decimal(str(data["fee"]))
    if "note" in data:
        trade.note = data["note"]

    session.flush()
    recalculate_position(session, asset)

    session.commit()
    session.refresh(trade)
    return to_api_trade(trade)


@router.delete("/{tradeId}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a trade")
def delete_trade(
    tradeId: int,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> None:
    """Delete a trade and recalculate the position from the remaining ones."""
    trade = _get_owned_trade(session, user.id, tradeId)
    asset = _get_owned_asset(session, user.id, trade.asset_id)

    session.delete(trade)
    session.flush()
    recalculate_position(session, asset)
    session.commit()

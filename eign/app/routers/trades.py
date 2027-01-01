from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from ..auth import get_current_user
from ..database import get_frontend_db
from ..models import Asset as AssetModel
from ..models import IncomePlanFact as IncomeModel
from ..models import Trade as TradeModel
from ..models import User as UserModel
from ..schemas import (
    SortDirection,
    Trade,
    TradeCreate,
    TradePage,
    TradeRole,
    TradeSortField,
    TradeType,
    TradeUpdate,
)
from ..trading import (
    CASH_SETTLED_SECURITY_ROLES,
    USER_TRADE_ROLES,
    affects_cash_flow_for_role,
    affects_quantity_for_role,
    is_cash_asset,
    recalculate_position,
    resolve_cash_asset,
    validate_trade_role,
)

router = APIRouter(prefix="/trades", tags=["trades"])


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
        tradeRole=cast(TradeRole, trade.trade_role),
        affectsCashFlow=trade.affects_cash_flow,
        linkedTradeId=trade.linked_trade_id,
        linkedIncomeId=trade.linked_income_id,
        note=trade.note,
        createdAt=trade.created_at,
    )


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


def _validate_links(
    session: Session,
    owner_id: int,
    *,
    linked_trade_id: int | None,
    linked_income_id: int | None,
) -> None:
    if linked_trade_id is not None:
        _get_owned_trade(session, owner_id, linked_trade_id)
    if linked_income_id is not None:
        row = session.execute(
            select(IncomeModel.id).where(
                IncomeModel.id == linked_income_id,
                IncomeModel.owner_id == owner_id,
            )
        ).first()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Income entry not found"
            )


def _find_linked_trades(session: Session, trade_id: int) -> list[TradeModel]:
    return list(
        session.execute(
            select(TradeModel).where(TradeModel.linked_trade_id == trade_id)
        ).scalars().all()
    )


def _settlement_details(
    trade_type: str,
    quantity: Decimal,
    price: Decimal,
    fee: Decimal,
) -> tuple[str, Decimal]:
    """Return the cash-side trade type and its positive amount."""
    if trade_type == "BUY":
        cash_type = "SELL"
        amount = quantity * price + fee
    else:
        cash_type = "BUY"
        amount = quantity * price - fee
    if amount <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Trade settlement amount must be positive",
        )
    return cash_type, amount


def _new_cash_settlement(
    cash_asset: AssetModel,
    *,
    cash_type: str,
    amount: Decimal,
    trade_date: date,
    linked_trade_id: int,
    note: str | None = None,
) -> TradeModel:
    return TradeModel(
        owner_id=cash_asset.owner_id,
        asset=cash_asset,
        trade_type=cash_type,
        trade_date=trade_date,
        quantity=amount,
        price=Decimal("1"),
        fee=Decimal("0"),
        currency=cash_asset.currency,
        trade_role="TRADE_SETTLEMENT",
        affects_quantity=True,
        affects_cash_flow=False,
        linked_trade_id=linked_trade_id,
        note=note,
    )


def _effective_role(asset: AssetModel, requested: TradeRole | None, trade_type: str) -> str:
    if requested is not None:
        validate_trade_role(asset, requested)
        return requested
    if is_cash_asset(asset):
        return "DEPOSIT" if trade_type == "BUY" else "WITHDRAWAL"
    return "TRADE"


def _validate_role_direction(is_cash: bool, trade_role: str, trade_type: str) -> None:
    if not is_cash:
        return
    if trade_role == "DEPOSIT" and trade_type != "BUY":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="DEPOSIT cash trades must be BUY",
        )
    if trade_role == "WITHDRAWAL" and trade_type != "SELL":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="WITHDRAWAL cash trades must be SELL",
        )


@router.get("", response_model=list[Trade] | TradePage, summary="List trades")
def list_trades(
    assetId: int | None = None,
    tradeType: TradeType | None = None,
    dateFrom: date | None = None,
    dateTo: date | None = None,
    includeTechnical: bool = Query(
        default=False,
        description=(
            "Include technical cash settlement/valuation rows. By default only "
            "user-facing trades and CASH deposits/withdrawals are returned."
        ),
    ),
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
    if not includeTechnical:
        conditions.append(TradeModel.trade_role.in_(USER_TRADE_ROLES))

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
    is_cash = is_cash_asset(asset)
    role = _effective_role(asset, payload.tradeRole, payload.tradeType)
    _validate_role_direction(is_cash, role, payload.tradeType)

    if is_cash:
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
        if payload.settlementAssetId is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="settlementAssetId is not allowed for CASH trades",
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
        if (
            payload.settlementAssetId is not None
            and role not in CASH_SETTLED_SECURITY_ROLES
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "settlementAssetId is only allowed for cash-settled "
                    "security trades"
                ),
            )
        quantity = Decimal(str(payload.quantity))
        price = Decimal(str(payload.price))
        fee = Decimal(str(payload.fee))

    if not is_cash and (payload.linkedTradeId is not None or payload.linkedIncomeId is not None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="linkedTradeId and linkedIncomeId are only allowed for CASH trades",
        )
    _validate_links(
        session,
        user.id,
        linked_trade_id=payload.linkedTradeId,
        linked_income_id=payload.linkedIncomeId,
    )

    settlement_cash: AssetModel | None = None
    settlement_type = ""
    settlement_amount = Decimal("0")
    if not is_cash and role in CASH_SETTLED_SECURITY_ROLES and payload.createCashSettlement:
        settlement_cash = resolve_cash_asset(
            session,
            user.id,
            currency=currency,
            custodian=asset.custodian,
            cash_asset_id=payload.settlementAssetId,
        )
        settlement_type, settlement_amount = _settlement_details(
            payload.tradeType, quantity, price, fee
        )

    trade = TradeModel(
        owner_id=user.id,
        asset=asset,
        trade_type=payload.tradeType,
        trade_date=payload.tradeDate,
        quantity=quantity,
        price=price,
        fee=fee,
        currency=currency,
        trade_role=role,
        affects_quantity=affects_quantity_for_role(role),
        affects_cash_flow=affects_cash_flow_for_role(role),
        linked_trade_id=payload.linkedTradeId,
        linked_income_id=payload.linkedIncomeId,
        note=payload.note,
    )
    session.add(trade)
    session.flush()

    recalculate_position(session, asset)
    asset.current_price = trade.price

    if settlement_cash is not None:
        linked = _new_cash_settlement(
            settlement_cash,
            cash_type=settlement_type,
            amount=settlement_amount,
            trade_date=payload.tradeDate,
            linked_trade_id=trade.id,
        )
        session.add(linked)
        session.flush()
        recalculate_position(session, settlement_cash)
        settlement_cash.current_price = Decimal("1")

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
    is_cash = is_cash_asset(asset)
    linked_trades = _find_linked_trades(session, trade.id)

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

    if "tradeRole" in data and data["tradeRole"] is not None:
        validate_trade_role(asset, data["tradeRole"])
        trade.trade_role = data["tradeRole"]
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

    _validate_role_direction(is_cash, trade.trade_role, trade.trade_type)
    trade.affects_quantity = affects_quantity_for_role(trade.trade_role)
    trade.affects_cash_flow = affects_cash_flow_for_role(trade.trade_role)

    session.flush()

    recalculate_position(session, asset)
    if is_cash:
        asset.current_price = trade.price

    affected_cash_assets: dict[int, AssetModel] = {}
    if not is_cash:
        if trade.trade_role in CASH_SETTLED_SECURITY_ROLES:
            cash_type, amount = _settlement_details(
                trade.trade_type, trade.quantity, trade.price, trade.fee
            )
            if linked_trades:
                for linked in linked_trades:
                    cash_asset = session.execute(
                        select(AssetModel).where(AssetModel.id == linked.asset_id)
                    ).scalar_one()
                    if cash_asset.currency != trade.currency:
                        raise HTTPException(
                            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                            detail="Linked cash account currency does not match the trade",
                        )
                    linked.trade_type = cash_type
                    linked.trade_date = trade.trade_date
                    linked.quantity = amount
                    linked.price = Decimal("1")
                    linked.fee = Decimal("0")
                    affected_cash_assets[cash_asset.id] = cash_asset
        elif linked_trades:
            for linked in linked_trades:
                cash_asset = session.execute(
                    select(AssetModel).where(AssetModel.id == linked.asset_id)
                ).scalar_one()
                affected_cash_assets[cash_asset.id] = cash_asset
                session.delete(linked)

    session.flush()
    for cash_asset in affected_cash_assets.values():
        recalculate_position(session, cash_asset)
        cash_asset.current_price = Decimal("1")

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
    is_cash = is_cash_asset(asset)

    cash_assets: dict[int, AssetModel] = {}
    if not is_cash:
        for linked in _find_linked_trades(session, trade.id):
            cash_asset = session.execute(
                select(AssetModel).where(AssetModel.id == linked.asset_id)
            ).scalar_one()
            cash_assets[cash_asset.id] = cash_asset
            # The linked cash row is removed by the ON DELETE CASCADE FK.

    session.delete(trade)
    session.flush()
    recalculate_position(session, asset)
    for cash_asset in cash_assets.values():
        recalculate_position(session, cash_asset)
        cash_asset.current_price = Decimal("1")
    session.commit()

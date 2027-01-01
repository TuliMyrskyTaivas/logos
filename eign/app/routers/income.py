from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import get_frontend_db
from ..income_tax import net_of_income_tax
from ..models import Asset as AssetModel
from ..models import IncomePlan as IncomePlanModel
from ..models import IncomePlanFact as IncomeModel
from ..models import Trade as TradeModel
from ..models import User as UserModel
from ..reporting import income_monthly_totals
from ..trading import recalculate_position, resolve_cash_asset
from ..schemas import (
    IncomeCreate,
    IncomePage,
    IncomePlanFact,
    IncomeSortField,
    IncomeSummary,
    IncomeType,
    IncomeUpdate,
    MonthlyIncome,
    SortDirection,
)

router = APIRouter(prefix="/income", tags=["income"])

MONEY = Decimal("0.01")


def _money(value: Decimal) -> float:
    return float(value.quantize(MONEY, rounding=ROUND_HALF_UP))


def _to_api(row: IncomeModel, income_tax_rate: Decimal) -> IncomePlanFact:
    planned_net = (
        net_of_income_tax(row.planned_amount, income_tax_rate)
        if row.planned_amount is not None
        else None
    )
    return IncomePlanFact(
        id=row.id,
        assetId=row.asset_id,
        month=row.month,
        incomeType=cast(IncomeType, row.income_type),
        currency=row.currency,
        plannedAmount=(
            float(row.planned_amount) if row.planned_amount is not None else None
        ),
        plannedAmountNet=float(planned_net) if planned_net is not None else None,
        actualAmount=float(row.actual_amount) if row.actual_amount is not None else None,
        creditCash=row.credit_cash,
        note=row.note,
    )


def _get_owned(session: Session, owner_id: int, income_id: int) -> IncomeModel:
    row = session.execute(
        select(IncomeModel).where(
            IncomeModel.id == income_id, IncomeModel.owner_id == owner_id
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Income entry not found"
        )
    return row


def _get_asset(session: Session, owner_id: int, asset_id: int) -> AssetModel:
    asset = session.execute(
        select(AssetModel).where(
            AssetModel.id == asset_id, AssetModel.owner_id == owner_id
        )
    ).scalar_one_or_none()
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found"
        )
    return asset


def _find_linked_cash_trades(
    session: Session, owner_id: int, income_id: int
) -> list[TradeModel]:
    return list(
        session.execute(
            select(TradeModel).where(
                TradeModel.owner_id == owner_id,
                TradeModel.linked_income_id == income_id,
            )
        ).scalars().all()
    )


def _income_cash_note(row: IncomeModel) -> str:
    return f"Доход: {row.income_type} за {row.month:%Y-%m}"


def _sync_income_cash(
    session: Session,
    row: IncomeModel,
    asset: AssetModel | None,
    linked_trades: list[TradeModel],
    cash_asset_id: int | None,
) -> None:
    """Create, update or remove the CASH credit linked to an actual income row."""
    affected: dict[int, AssetModel] = {}
    actual = row.actual_amount
    if actual is None or actual <= 0:
        if cash_asset_id is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="cashAssetId requires a positive actualAmount",
            )
        for linked in linked_trades:
            cash_asset = session.execute(
                select(AssetModel).where(AssetModel.id == linked.asset_id)
            ).scalar_one()
            affected[cash_asset.id] = cash_asset
            session.delete(linked)
        session.flush()
        for current in affected.values():
            recalculate_position(session, current)
            current.current_price = Decimal("1")
        return

    target = resolve_cash_asset(
        session,
        row.owner_id,
        currency=row.currency,
        custodian=asset.custodian if asset is not None else None,
        cash_asset_id=cash_asset_id,
    )
    affected[target.id] = target
    if linked_trades:
        primary = linked_trades[0]
        if primary.asset_id != target.id:
            previous = session.execute(
                select(AssetModel).where(AssetModel.id == primary.asset_id)
            ).scalar_one()
            affected[previous.id] = previous
        primary.asset_id = target.id
        primary.trade_type = "BUY"
        primary.trade_date = row.month
        primary.quantity = actual
        primary.price = Decimal("1")
        primary.fee = Decimal("0")
        primary.currency = target.currency
        primary.trade_role = "INCOME_SETTLEMENT"
        primary.affects_quantity = True
        primary.affects_cash_flow = False
        primary.linked_income_id = row.id
        primary.note = _income_cash_note(row)
        for extra in linked_trades[1:]:
            previous = session.execute(
                select(AssetModel).where(AssetModel.id == extra.asset_id)
            ).scalar_one()
            affected[previous.id] = previous
            session.delete(extra)
    else:
        session.add(
            TradeModel(
                owner_id=row.owner_id,
                asset=target,
                trade_type="BUY",
                trade_date=row.month,
                quantity=actual,
                price=Decimal("1"),
                fee=Decimal("0"),
                currency=target.currency,
                trade_role="INCOME_SETTLEMENT",
                affects_quantity=True,
                affects_cash_flow=False,
                linked_income_id=row.id,
                note=_income_cash_note(row),
            )
        )
    session.flush()
    for current in affected.values():
        recalculate_position(session, current)
        current.current_price = Decimal("1")


def _remove_income_cash(
    session: Session, linked_trades: list[TradeModel]
) -> None:
    affected: dict[int, AssetModel] = {}
    for linked in linked_trades:
        cash_asset = session.execute(
            select(AssetModel).where(AssetModel.id == linked.asset_id)
        ).scalar_one()
        affected[cash_asset.id] = cash_asset
        session.delete(linked)
    session.flush()
    for current in affected.values():
        recalculate_position(session, current)
        current.current_price = Decimal("1")


def _ensure_amounts(planned: Decimal | None, actual: Decimal | None) -> None:
    if planned is None and actual is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one of plannedAmount or actualAmount is required",
        )


def _ensure_unique(
    session: Session,
    owner_id: int,
    asset_id: int | None,
    month: date,
    income_type: str,
    exclude_id: int | None = None,
) -> None:
    stmt = select(IncomeModel.id).where(
        IncomeModel.owner_id == owner_id,
        IncomeModel.month == month,
        IncomeModel.income_type == income_type,
    )
    stmt = stmt.where(
        IncomeModel.asset_id.is_(None) if asset_id is None else IncomeModel.asset_id == asset_id
    )
    if exclude_id is not None:
        stmt = stmt.where(IncomeModel.id != exclude_id)
    if session.execute(stmt.limit(1)).first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Income for this position, month and type already exists; "
                "update the existing entry instead"
            ),
        )


@router.get("", response_model=list[IncomePlanFact] | IncomePage, summary="List income plan/fact rows")
def list_income(
    assetId: int | None = None,
    year: int | None = None,
    incomeType: IncomeType | None = None,
    search: str | None = Query(default=None, max_length=200),
    noAsset: bool = False,
    sortBy: IncomeSortField | None = None,
    sortDir: SortDirection = "asc",
    limit: int | None = Query(default=None, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> list[IncomePlanFact] | IncomePage:
    """Return income rows with optional filtering, sorting and paging."""
    conditions = [IncomeModel.owner_id == user.id]
    if noAsset:
        conditions.append(IncomeModel.asset_id.is_(None))
    elif assetId is not None:
        conditions.append(IncomeModel.asset_id == assetId)
    if year is not None:
        conditions.append(IncomeModel.month >= date(year, 1, 1))
        conditions.append(IncomeModel.month <= date(year, 12, 31))
    if incomeType is not None:
        conditions.append(IncomeModel.income_type == incomeType)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        conditions.append(
            or_(
                IncomeModel.note.ilike(pattern),
                IncomeModel.income_type.ilike(pattern),
                IncomeModel.currency.ilike(pattern),
            )
        )

    stmt = select(IncomeModel).where(*conditions)
    if sortBy is None:
        stmt = stmt.order_by(IncomeModel.month.desc(), IncomeModel.id.desc())
    else:
        order_column = (
            IncomeModel.month if sortBy == "month" else IncomeModel.income_type
        )
        if sortDir == "desc":
            stmt = stmt.order_by(order_column.desc(), IncomeModel.id.desc())
        else:
            stmt = stmt.order_by(order_column.asc(), IncomeModel.id.asc())

    if limit is not None:
        total = session.execute(
            select(func.count()).select_from(IncomeModel).where(*conditions)
        ).scalar_one()
        rows = session.execute(stmt.limit(limit).offset(offset)).scalars().all()
        return IncomePage(
            items=[_to_api(row, user.income_tax_rate) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    if offset:
        stmt = stmt.offset(offset)
    rows = session.execute(stmt).scalars().all()
    return [_to_api(row, user.income_tax_rate) for row in rows]


@router.get("/summary", response_model=IncomeSummary, summary="Plan/fact summary by month")
def get_income_summary(
    year: int | None = Query(default=None, ge=2000, le=2200),
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> IncomeSummary:
    """Return plan/fact totals per month of a year in the base currency."""
    base_currency = (user.base_currency or "RUB").strip().upper()
    report_year = year or date.today().year
    totals, unconverted = income_monthly_totals(
        session,
        user.id,
        base_currency,
        year=report_year,
        as_of=date.today(),
        income_tax_rate=user.income_tax_rate,
    )

    return IncomeSummary(
        baseCurrency=base_currency,
        year=report_year,
        months=[
            MonthlyIncome(
                month=item.month,
                plannedBase=_money(item.planned),
                actualBase=_money(item.actual),
                planCount=item.plan_count,
                factCount=item.fact_count,
            )
            for item in totals
        ],
        plannedYearToDate=_money(sum((item.planned for item in totals), Decimal(0))),
        actualYearToDate=_money(sum((item.actual for item in totals), Decimal(0))),
        unconvertedCount=unconverted,
    )


@router.get(
    "/years",
    response_model=list[int],
    summary="List income years",
)
def list_income_years(
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> list[int]:
    """Return distinct years with income rows or active income plans, newest first."""
    income_months = session.execute(
        select(IncomeModel.month)
        .where(IncomeModel.owner_id == user.id)
        .distinct()
    ).scalars().all()
    plan_months = session.execute(
        select(IncomePlanModel.month)
        .where(
            IncomePlanModel.owner_id == user.id,
            IncomePlanModel.status != "cancelled",
        )
        .distinct()
    ).scalars().all()
    return sorted(
        {month.year for month in income_months} | {month.year for month in plan_months},
        reverse=True,
    )


@router.post(
    "",
    response_model=IncomePlanFact,
    status_code=status.HTTP_201_CREATED,
    summary="Add an income row",
)
def create_income(
    payload: IncomeCreate,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> IncomePlanFact:
    """Record planned and/or actual income of a position for a month."""
    asset = (
        _get_asset(session, user.id, payload.assetId)
        if payload.assetId is not None
        else None
    )
    month = payload.month.replace(day=1)
    planned = (
        Decimal(str(payload.plannedAmount))
        if payload.plannedAmount is not None
        else None
    )
    actual = (
        Decimal(str(payload.actualAmount))
        if payload.actualAmount is not None
        else None
    )
    _ensure_amounts(planned, actual)
    _ensure_unique(session, user.id, asset.id if asset else None, month, payload.incomeType)

    currency = (
        payload.currency
        or (asset.currency if asset is not None else user.base_currency)
    ).strip().upper()

    if payload.cashAssetId is not None and (actual is None or actual <= 0):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="cashAssetId requires a positive actualAmount",
        )
    if not payload.creditCash and payload.cashAssetId is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="cashAssetId cannot be used with creditCash=false",
        )

    row = IncomeModel(
        owner_id=user.id,
        asset_id=asset.id if asset is not None else None,
        month=month,
        income_type=payload.incomeType,
        currency=currency,
        planned_amount=planned,
        actual_amount=actual,
        credit_cash=payload.creditCash,
        note=payload.note,
    )
    session.add(row)
    session.flush()
    if payload.creditCash:
        _sync_income_cash(session, row, asset, [], payload.cashAssetId)
    session.commit()
    session.refresh(row)
    return _to_api(row, user.income_tax_rate)


@router.patch("/{incomeId}", response_model=IncomePlanFact, summary="Correct an income row")
def update_income(
    incomeId: int,
    payload: IncomeUpdate,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> IncomePlanFact:
    """Change amounts or details of an income row."""
    row = _get_owned(session, user.id, incomeId)
    data = payload.model_dump(exclude_unset=True)
    linked_trades = _find_linked_cash_trades(session, user.id, row.id)
    cash_asset_id = data.get("cashAssetId")

    if "assetId" in data:
        if data["assetId"] is None:
            row.asset_id = None
        else:
            row.asset_id = _get_asset(session, user.id, data["assetId"]).id
    if data.get("month") is not None:
        row.month = data["month"].replace(day=1)
    if data.get("incomeType") is not None:
        row.income_type = data["incomeType"]
    if data.get("currency") is not None:
        row.currency = data["currency"].strip().upper()
    if "plannedAmount" in data:
        row.planned_amount = (
            Decimal(str(data["plannedAmount"]))
            if data["plannedAmount"] is not None
            else None
        )
    if "actualAmount" in data:
        row.actual_amount = (
            Decimal(str(data["actualAmount"]))
            if data["actualAmount"] is not None
            else None
        )
    if "note" in data:
        row.note = data["note"]

    _ensure_amounts(row.planned_amount, row.actual_amount)
    _ensure_unique(
        session,
        user.id,
        row.asset_id,
        row.month,
        row.income_type,
        exclude_id=row.id,
    )
    if cash_asset_id is not None and (
        row.actual_amount is None or row.actual_amount <= 0
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="cashAssetId requires a positive actualAmount",
        )
    if not row.credit_cash:
        if cash_asset_id is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="cashAssetId cannot be used with creditCash=false",
            )
        expected_trades = _find_linked_cash_trades(session, user.id, row.id)
        if expected_trades:
            # Keep legacy rows consistent if a linked cash row already exists.
            asset = (
                _get_asset(session, user.id, row.asset_id)
                if row.asset_id is not None
                else None
            )
            _sync_income_cash(session, row, asset, expected_trades, None)
    else:
        asset = (
            _get_asset(session, user.id, row.asset_id)
            if row.asset_id is not None
            else None
        )
        _sync_income_cash(session, row, asset, linked_trades, cash_asset_id)

    session.commit()
    session.refresh(row)
    return _to_api(row, user.income_tax_rate)


@router.delete(
    "/{incomeId}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete an income row"
)
def delete_income(
    incomeId: int,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> None:
    """Delete an income row."""
    row = _get_owned(session, user.id, incomeId)
    linked_trades = _find_linked_cash_trades(session, user.id, row.id)
    _remove_income_cash(session, linked_trades)
    session.delete(row)
    session.commit()

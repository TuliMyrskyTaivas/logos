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
from ..models import User as UserModel
from ..reporting import income_monthly_totals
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

    row = IncomeModel(
        owner_id=user.id,
        asset_id=asset.id if asset is not None else None,
        month=month,
        income_type=payload.incomeType,
        currency=currency,
        planned_amount=planned,
        actual_amount=actual,
        note=payload.note,
    )
    session.add(row)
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
    session.delete(row)
    session.commit()

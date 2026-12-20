from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import get_frontend_db
from ..income_tax import net_of_income_tax
from ..models import Asset as AssetModel
from ..models import IncomePlan as IncomePlanModel
from ..models import IncomePlanFact as IncomeFactModel
from ..models import User as UserModel
from ..schemas import (
    IncomePlan,
    IncomePlanCreate,
    IncomePlanUpdate,
    IncomeType,
    PlanStatus,
)

router = APIRouter(prefix="/income-plan", tags=["income-plan"])

IncomeActualKey = tuple[date, int, str, str]


def month_start(value: date) -> date:
    """Normalise any date to the first day of its month."""
    return value.replace(day=1)


def _load_actuals(session: Session, owner_id: int) -> dict[IncomeActualKey, Decimal]:
    """Sum actual income per month, position, type and currency."""
    month = func.date_trunc("month", IncomeFactModel.month).label("month")
    rows = session.execute(
        select(
            month,
            IncomeFactModel.asset_id,
            IncomeFactModel.income_type,
            IncomeFactModel.currency,
            func.sum(IncomeFactModel.actual_amount),
        )
        .where(
            IncomeFactModel.owner_id == owner_id,
            IncomeFactModel.asset_id.is_not(None),
            IncomeFactModel.actual_amount.is_not(None),
        )
        .group_by(
            month,
            IncomeFactModel.asset_id,
            IncomeFactModel.income_type,
            IncomeFactModel.currency,
        )
    ).all()

    actuals: dict[IncomeActualKey, Decimal] = {}
    for month_value, asset_id, income_type, currency, total in rows:
        if asset_id is None:
            continue
        key: IncomeActualKey = (
            month_value.date(),
            int(asset_id),
            str(income_type),
            str(currency).strip().upper(),
        )
        actuals[key] = Decimal(str(total or 0))
    return actuals


def _load_asset_quantities(session: Session, owner_id: int) -> dict[int, Decimal]:
    """Return the current quantity of every position of the user."""
    rows = session.execute(
        select(AssetModel.id, AssetModel.quantity).where(
            AssetModel.owner_id == owner_id
        )
    ).all()
    return {int(asset_id): Decimal(str(quantity or 0)) for asset_id, quantity in rows}


def _filled(plan: IncomePlanModel, actuals: dict[IncomeActualKey, Decimal]) -> Decimal:
    key: IncomeActualKey = (
        plan.month,
        plan.asset_id,
        plan.income_type,
        plan.currency.strip().upper(),
    )
    return actuals.get(key, Decimal("0"))


def _planned_totals(
    plan: IncomePlanModel, quantities: dict[int, Decimal]
) -> tuple[Decimal, Decimal]:
    quantity = quantities.get(plan.asset_id, Decimal("0"))
    gross = plan.amount_per_unit * quantity
    net = net_of_income_tax(gross, plan.tax_rate)
    return gross, net


def _effective_status(
    plan: IncomePlanModel, filled: Decimal, planned_net: Decimal
) -> str:
    """`executed` is derived from actual income; overfulfilment is fine."""
    if plan.status == "cancelled":
        return "cancelled"
    return "executed" if planned_net > 0 and filled >= planned_net else "planned"


def to_api_plan(
    plan: IncomePlanModel,
    actuals: dict[IncomeActualKey, Decimal],
    quantities: dict[int, Decimal],
) -> IncomePlan:
    """Convert the ORM income plan row into the API representation."""
    quantity = quantities.get(plan.asset_id, Decimal("0"))
    planned_gross, planned_net = _planned_totals(plan, quantities)
    filled = _filled(plan, actuals)
    return IncomePlan(
        id=plan.id,
        assetId=plan.asset_id,
        month=plan.month,
        incomeType=cast(IncomeType, plan.income_type),
        currency=plan.currency,
        amountPerUnit=float(plan.amount_per_unit),
        taxRate=float(plan.tax_rate),
        quantity=float(quantity),
        plannedGross=float(planned_gross),
        plannedNet=float(planned_net),
        filled=float(filled),
        status=cast(PlanStatus, _effective_status(plan, filled, planned_net)),
        note=plan.note,
        createdAt=plan.created_at,
    )


def _get_owned_plan(
    session: Session, owner_id: int, plan_id: int
) -> IncomePlanModel:
    plan = session.execute(
        select(IncomePlanModel).where(
            IncomePlanModel.id == plan_id, IncomePlanModel.owner_id == owner_id
        )
    ).scalar_one_or_none()
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Income plan entry not found"
        )
    return plan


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


def _ensure_unique(
    session: Session,
    owner_id: int,
    asset_id: int,
    month: date,
    income_type: str,
    exclude_id: int | None = None,
) -> None:
    stmt = select(IncomePlanModel.id).where(
        IncomePlanModel.owner_id == owner_id,
        IncomePlanModel.asset_id == asset_id,
        IncomePlanModel.month == month,
        IncomePlanModel.income_type == income_type,
    )
    if exclude_id is not None:
        stmt = stmt.where(IncomePlanModel.id != exclude_id)
    with session.no_autoflush:
        exists = session.execute(stmt.limit(1)).first() is not None
    if exists:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Income plan for this position, month and type already exists; "
                "update the existing entry instead"
            ),
        )


@router.get("", response_model=list[IncomePlan], summary="List planned income")
def list_income_plan(
    month: date | None = None,
    status_filter: PlanStatus | None = Query(default=None, alias="status"),
    assetId: int | None = None,
    incomeType: IncomeType | None = None,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> list[IncomePlan]:
    """Return planned income of the current user with progress from actual income."""
    stmt = (
        select(IncomePlanModel)
        .where(IncomePlanModel.owner_id == user.id)
        .order_by(IncomePlanModel.month, IncomePlanModel.id)
    )
    if month is not None:
        stmt = stmt.where(IncomePlanModel.month == month_start(month))
    if assetId is not None:
        stmt = stmt.where(IncomePlanModel.asset_id == assetId)
    if incomeType is not None:
        stmt = stmt.where(IncomePlanModel.income_type == incomeType)
    plans = session.execute(stmt).scalars().all()

    actuals = _load_actuals(session, user.id)
    quantities = _load_asset_quantities(session, user.id)
    result = [to_api_plan(plan, actuals, quantities) for plan in plans]
    if status_filter is not None:
        result = [plan for plan in result if plan.status == status_filter]
    return result


@router.post(
    "",
    response_model=IncomePlan,
    status_code=status.HTTP_201_CREATED,
    summary="Plan income",
)
def create_income_plan(
    payload: IncomePlanCreate,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> IncomePlan:
    """Plan income of one position for a month."""
    asset = _get_asset(session, user.id, payload.assetId)
    month = month_start(payload.month)
    _ensure_unique(session, user.id, asset.id, month, payload.incomeType)

    currency = (payload.currency or asset.currency).strip().upper()
    tax_rate = (
        Decimal(str(payload.taxRate))
        if payload.taxRate is not None
        else user.income_tax_rate
    )
    plan = IncomePlanModel(
        owner_id=user.id,
        asset_id=asset.id,
        month=month,
        income_type=payload.incomeType,
        currency=currency,
        amount_per_unit=Decimal(str(payload.amountPerUnit)),
        tax_rate=tax_rate,
        note=payload.note,
    )
    session.add(plan)
    session.commit()
    session.refresh(plan)
    return to_api_plan(
        plan,
        _load_actuals(session, user.id),
        _load_asset_quantities(session, user.id),
    )


@router.patch("/{planId}", response_model=IncomePlan, summary="Change a planned income")
def update_income_plan(
    planId: int,
    payload: IncomePlanUpdate,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> IncomePlan:
    """Update a planned income payment."""
    plan = _get_owned_plan(session, user.id, planId)
    data = payload.model_dump(exclude_unset=True)

    resolved_asset: AssetModel | None = None
    if "assetId" in data:
        if data["assetId"] is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="assetId is required",
            )
        resolved_asset = _get_asset(session, user.id, data["assetId"])
        plan.asset_id = resolved_asset.id
    if data.get("month") is not None:
        plan.month = month_start(data["month"])
    if data.get("incomeType") is not None:
        plan.income_type = data["incomeType"]
    if "amountPerUnit" in data:
        if data["amountPerUnit"] is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="amountPerUnit is required",
            )
        plan.amount_per_unit = Decimal(str(data["amountPerUnit"]))
    if "taxRate" in data:
        plan.tax_rate = (
            Decimal(str(data["taxRate"]))
            if data["taxRate"] is not None
            else user.income_tax_rate
        )
    if "currency" in data:
        if data["currency"] is None:
            resolved_asset = resolved_asset or _get_asset(
                session, user.id, plan.asset_id
            )
            plan.currency = resolved_asset.currency.strip().upper()
        else:
            plan.currency = data["currency"].strip().upper()
    elif resolved_asset is not None:
        plan.currency = resolved_asset.currency.strip().upper()
    if data.get("status") is not None:
        plan.status = data["status"]
    if "note" in data:
        plan.note = data["note"]

    _ensure_unique(
        session,
        user.id,
        plan.asset_id,
        plan.month,
        plan.income_type,
        exclude_id=plan.id,
    )
    session.commit()
    session.refresh(plan)
    return to_api_plan(
        plan,
        _load_actuals(session, user.id),
        _load_asset_quantities(session, user.id),
    )


@router.delete(
    "/{planId}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a planned income",
)
def delete_income_plan(
    planId: int,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> None:
    """Delete a planned income payment."""
    plan = _get_owned_plan(session, user.id, planId)
    session.delete(plan)
    session.commit()

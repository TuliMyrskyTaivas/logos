from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..auth import get_current_user
from ..config import Settings, get_settings
from ..database import get_frontend_db
from ..jobs.prices import refresh_asset_prices
from ..models import Asset as AssetModel
from ..models import Price as PriceModel
from ..models import User as UserModel
from ..schemas import Price, PriceCreate, PriceInstrumentType, PriceRefreshResult

router = APIRouter(prefix="/prices", tags=["prices"])


def _to_api_price(row: PriceModel) -> Price:
    return Price(
        id=row.id,
        instrument=row.instrument,
        instrumentType=cast(PriceInstrumentType, row.instrument_type),
        source=row.source,
        priceDate=row.price_date,
        price=float(row.price),
        currency=row.currency,
    )


@router.post(
    "",
    response_model=Price,
    status_code=status.HTTP_201_CREATED,
    summary="Enter a quote manually",
)
def create_manual_price(
    payload: PriceCreate,
    _user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> Price:
    """Store a manual quote; it takes precedence over fetched quotes of that day."""
    instrument = payload.instrument.strip().upper()
    if not instrument:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="instrument must not be empty",
        )
    price_date = payload.priceDate or date.today()
    if price_date > date.today():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="priceDate must not be in the future",
        )

    row = session.execute(
        select(PriceModel).where(
            PriceModel.instrument == instrument,
            PriceModel.source == "manual",
            PriceModel.price_date == price_date,
        )
    ).scalar_one_or_none()

    if row is None:
        row = PriceModel(
            instrument=instrument,
            instrument_type=payload.instrumentType,
            source="manual",
            price_date=price_date,
            price=Decimal(str(payload.price)),
            currency=payload.currency,
        )
        session.add(row)
    else:
        row.instrument_type = payload.instrumentType
        row.price = Decimal(str(payload.price))
        row.currency = payload.currency

    session.commit()
    session.refresh(row)
    return _to_api_price(row)


@router.post(
    "/refresh",
    response_model=PriceRefreshResult,
    summary="Refresh market quotes",
)
def refresh_market_prices(
    user: UserModel = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_frontend_db),
) -> PriceRefreshResult:
    """Fetch market quotes for the user's open positions.

    MOEX is used for tickers/ISINs, gûldvegt for bullion weights and coins.
    Quotes are stored in the `prices` cache for today, and a same-day manual
    quote is never overwritten.
    """
    price_date = date.today()
    assets = session.execute(
        select(AssetModel)
        .options(joinedload(AssetModel.asset_class))
        .where(AssetModel.owner_id == user.id, AssetModel.quantity > 0)
        .order_by(AssetModel.id)
    ).scalars().all()
    result = refresh_asset_prices(
        session,
        assets,
        price_date=price_date,
        settings=settings,
        replace_existing=True,
    )
    session.commit()
    return PriceRefreshResult(
        asOf=price_date,
        instruments=result.instruments,
        stored=result.stored,
        skippedManual=result.skipped_manual,
        failed=result.failed,
    )

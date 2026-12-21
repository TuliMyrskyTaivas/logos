from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..auth import get_current_user
from ..config import Settings, get_settings
from ..database import get_frontend_db
from ..marketdata import moex
from ..marketdata.base import PriceQuote
from ..marketdata.http import make_fetcher
from ..models import Asset as AssetModel
from ..models import Price as PriceModel
from ..models import User as UserModel
from ..schemas import Price, PriceCreate, PriceInstrumentType, PriceRefreshResult
from ..valuation import Instrument, instrument_of

router = APIRouter(prefix="/prices", tags=["prices"])
logger = logging.getLogger("eign.prices")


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


def _has_manual_price(session: Session, instrument: str, price_date: date) -> bool:
    return (
        session.execute(
            select(PriceModel.id)
            .where(
                PriceModel.instrument == instrument,
                PriceModel.source == "manual",
                PriceModel.price_date == price_date,
            )
            .limit(1)
        ).first()
        is not None
    )


def _upsert_quote(
    session: Session,
    instrument: Instrument,
    quote: PriceQuote,
    price_date: date,
) -> None:
    row = session.execute(
        select(PriceModel).where(
            PriceModel.instrument == instrument.identifier,
            PriceModel.source == quote.source,
            PriceModel.price_date == price_date,
        )
    ).scalar_one_or_none()
    if row is None:
        session.add(
            PriceModel(
                instrument=instrument.identifier,
                instrument_type=instrument.instrument_type,
                source=quote.source,
                price_date=price_date,
                price=quote.price,
                currency=quote.currency,
            )
        )
        return
    row.instrument_type = instrument.instrument_type
    row.price = quote.price
    row.currency = quote.currency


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
    summary="Refresh MOEX quotes",
)
def refresh_moex_prices(
    user: UserModel = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_frontend_db),
) -> PriceRefreshResult:
    """Fetch MOEX quotes for the user's open positions with ticker or ISIN.

    The current trade price is used first; when it is unavailable, the close
    of the previous trading day is taken from MOEX ISS history. Quotes are
    stored in the `prices` cache for today, and a same-day manual quote is
    never overwritten.
    """
    price_date = date.today()
    assets = session.execute(
        select(AssetModel)
        .options(joinedload(AssetModel.asset_class))
        .where(AssetModel.owner_id == user.id, AssetModel.quantity > 0)
        .order_by(AssetModel.id)
    ).scalars().all()

    instruments: dict[Instrument, None] = {}
    for asset in assets:
        instrument = instrument_of(asset)
        if instrument is not None and instrument.instrument_type in ("ticker", "isin"):
            instruments.setdefault(instrument, None)

    fetcher = make_fetcher(settings.marketdata_timeout)
    stored = 0
    skipped_manual = 0
    failed = 0

    for instrument in instruments:
        try:
            quote = moex.fetch_quote(
                instrument.identifier,
                fetcher=fetcher,
                base_url=settings.moex_url,
                as_of=price_date,
            )
        except Exception as exc:  # noqa: BLE001 - one provider failure must not stop the run
            logger.warning(
                "MOEX price fetch failed for %s (%s): %s",
                instrument.identifier,
                instrument.instrument_type,
                exc,
            )
            failed += 1
            continue

        if quote is None:
            failed += 1
            continue
        if _has_manual_price(session, instrument.identifier, price_date):
            skipped_manual += 1
            continue
        _upsert_quote(session, instrument, quote, price_date)
        stored += 1

    session.commit()
    return PriceRefreshResult(
        asOf=price_date,
        instruments=len(instruments),
        stored=stored,
        skippedManual=skipped_manual,
        failed=failed,
    )

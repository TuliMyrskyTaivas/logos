from __future__ import annotations

import logging
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..config import Settings, get_settings
from ..database import backend_session_scope
from ..marketdata import cbr, guldvegt, moex
from ..marketdata.base import PriceQuote, TextFetcher
from ..marketdata.http import make_fetcher
from ..models import Asset as AssetModel
from ..models import Price as PriceModel
from ..models import User as UserModel
from ..valuation import (
    Instrument,
    bullion_instrument,
    instrument_of,
    load_bullion_holdings,
)

logger = logging.getLogger("eign.jobs.prices")

MAX_PRICE_FETCH_WORKERS = 8


@dataclass
class RefreshResult:
    """Summary of one price refresh run."""

    instruments: int = 0
    stored: int = 0
    skipped_manual: int = 0
    failed: int = 0
    rates: int = 0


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


def _store(
    session: Session,
    instrument: Instrument,
    quote: PriceQuote,
    price_date: date,
    *,
    replace_existing: bool = False,
) -> bool:
    row = session.execute(
        select(PriceModel).where(
            PriceModel.instrument == instrument.identifier,
            PriceModel.source == quote.source,
            PriceModel.price_date == price_date,
        )
    ).scalar_one_or_none()
    if row is not None:
        if not replace_existing:
            return False
        row.instrument_type = instrument.instrument_type
        row.price = quote.price
        row.currency = quote.currency
        session.flush()
        return True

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
    session.flush()
    return True


def _record_quote(
    session: Session,
    instrument: Instrument,
    quote: PriceQuote | None,
    price_date: date,
    result: RefreshResult,
    *,
    replace_existing: bool = False,
) -> None:
    if quote is None:
        logger.info(
            "no quote for %s (%s)",
            instrument.identifier,
            instrument.instrument_type,
        )
        result.failed += 1
        return
    if _has_manual_price(session, instrument.identifier, price_date):
        result.skipped_manual += 1
        return
    if _store(session, instrument, quote, price_date, replace_existing=replace_existing):
        result.stored += 1


def _guldvegt_fetcher(
    settings: Settings, fetcher: TextFetcher | None
) -> TextFetcher:
    if fetcher is not None:
        return fetcher
    return make_fetcher(
        settings.marketdata_timeout,
        headers=guldvegt.auth_headers(settings.guldvegt_secret),
    )


def refresh_asset_prices(
    session: Session,
    assets: Sequence[AssetModel],
    *,
    price_date: date,
    settings: Settings,
    fetcher: TextFetcher | None = None,
    replace_existing: bool = False,
) -> RefreshResult:
    """Fetch quotes for the given positions and cache them in `prices`.

    MOEX quotes are fetched for tickers/ISINs, gûldvegt quotes for bullion
    weights and coins. The caller controls the transaction and commits it.
    """
    result = RefreshResult()
    holdings = load_bullion_holdings(session, assets)

    moex_instruments: dict[Instrument, None] = {}
    bullion_instruments: dict[Instrument, tuple[str, Decimal]] = {}
    coin_instruments: dict[Instrument, tuple[str, Decimal]] = {}
    for asset in assets:
        instrument = instrument_of(asset)
        if instrument is not None:
            if instrument.instrument_type in ("ticker", "isin"):
                moex_instruments[instrument] = None
            elif instrument.instrument_type == "metal" and asset.coin_weight is not None:
                coin_instruments[instrument] = (
                    (asset.metal_code or "").strip().upper(),
                    asset.coin_weight,
                )
        asset_holdings = holdings.get(asset.id)
        if asset_holdings:
            metal_code = (asset.metal_code or "").strip().upper()
            for weight in asset_holdings:
                bullion_instruments[bullion_instrument(metal_code, weight)] = (
                    metal_code,
                    weight,
                )

    bullion_metals = {metal_code for metal_code, _ in bullion_instruments.values()}
    result.instruments = (
        len(moex_instruments)
        + len(bullion_instruments)
        + len(coin_instruments)
        + len(bullion_metals)
    )

    moex_fetcher = fetcher or make_fetcher(settings.marketdata_timeout)
    task_count = (
        len(moex_instruments)
        + (1 if bullion_instruments else 0)
        + (1 if coin_instruments else 0)
    )
    if task_count == 0:
        return result

    with ThreadPoolExecutor(
        max_workers=min(MAX_PRICE_FETCH_WORKERS, task_count),
        thread_name_prefix="eign-price",
    ) as executor:
        moex_futures: dict[Future[PriceQuote | None], Instrument] = {
            executor.submit(
                moex.fetch_quote,
                instrument.identifier,
                fetcher=moex_fetcher,
                base_url=settings.moex_url,
                as_of=price_date,
            ): instrument
            for instrument in moex_instruments
        }
        bullion_future: Future[list[guldvegt.BullionQuote]] | None = None
        if bullion_instruments:
            bullion_future = executor.submit(
                guldvegt.fetch_bullion_quotes,
                base_url=settings.guldvegt_url,
                fetcher=_guldvegt_fetcher(settings, fetcher),
            )
        coin_future: Future[list[guldvegt.CoinQuote]] | None = None
        if coin_instruments:
            coin_future = executor.submit(
                guldvegt.fetch_coin_quotes,
                base_url=settings.guldvegt_url,
                fetcher=_guldvegt_fetcher(settings, fetcher),
            )

        for future in as_completed(moex_futures):
            instrument = moex_futures[future]
            try:
                quote = future.result()
            except Exception as exc:  # noqa: BLE001 - one provider must not stop the run
                logger.warning(
                    "price fetch failed for %s (%s): %s",
                    instrument.identifier,
                    instrument.instrument_type,
                    exc,
                )
                result.failed += 1
                continue
            _record_quote(
                session,
                instrument,
                quote,
                price_date,
                result,
                replace_existing=replace_existing,
            )

        if bullion_future is not None:
            try:
                bullion_quotes = bullion_future.result()
            except Exception as exc:  # noqa: BLE001 - one provider must not stop the run
                logger.warning("gûldvegt bullion fetch failed: %s", exc)
                result.failed += len(bullion_instruments)
            else:
                for metal_code in sorted(bullion_metals):
                    generic_instrument = Instrument(metal_code, "metal")
                    generic_quote = guldvegt.max_bullion_price_per_gram(
                        bullion_quotes, metal_code
                    )
                    _record_quote(
                        session,
                        generic_instrument,
                        generic_quote,
                        price_date,
                        result,
                        replace_existing=replace_existing,
                    )
                for instrument, (metal_code, weight) in bullion_instruments.items():
                    quote = guldvegt.max_bullion_quote(
                        bullion_quotes, metal_code, weight
                    )
                    _record_quote(
                        session,
                        instrument,
                        quote,
                        price_date,
                        result,
                        replace_existing=replace_existing,
                    )

        if coin_future is not None:
            try:
                coin_quotes = coin_future.result()
            except Exception as exc:  # noqa: BLE001 - one provider must not stop the run
                logger.warning("gûldvegt coin fetch failed: %s", exc)
                result.failed += len(coin_instruments)
            else:
                for instrument, (metal_code, weight) in coin_instruments.items():
                    quote = guldvegt.max_coin_quote(
                        coin_quotes, weight, metal_code=metal_code
                    )
                    _record_quote(
                        session,
                        instrument,
                        quote,
                        price_date,
                        result,
                        replace_existing=replace_existing,
                    )

    return result


def refresh_prices(
    *,
    today: date | None = None,
    fetcher: TextFetcher | None = None,
    settings: Settings | None = None,
) -> RefreshResult:
    """Fetch quotes for every instrument used by positions and cache them.

    Runs under the `eign_backend` role: it may write `prices` but not the
    positions themselves. Manual quotes entered for the same day are never
    overwritten.
    """
    settings = settings or get_settings()
    price_date = today or date.today()

    with backend_session_scope() as session:
        assets = session.execute(
            select(AssetModel).options(joinedload(AssetModel.asset_class))
        ).scalars().all()
        result = refresh_asset_prices(
            session,
            assets,
            price_date=price_date,
            settings=settings,
            fetcher=fetcher,
        )

        currencies = {asset.currency.upper() for asset in assets}
        currencies |= {
            code.upper()
            for code in session.execute(select(UserModel.base_currency)).scalars()
            if code
        }
        currencies.discard("RUB")
        if currencies:
            cbr_fetcher = fetcher or make_fetcher(settings.marketdata_timeout)
            try:
                cbr_rates = cbr.fetch_rates(fetcher=cbr_fetcher, base_url=settings.cbr_url)
            except Exception as exc:  # noqa: BLE001
                logger.warning("CBR rates fetch failed: %s", exc)
                cbr_rates = None

            if cbr_rates is not None:
                for code in sorted(currencies):
                    rate = cbr_rates.rates.get(code)
                    if rate is None:
                        logger.info("CBR has no rate for %s", code)
                        continue
                    if _has_manual_price(session, code, cbr_rates.date):
                        result.skipped_manual += 1
                        continue
                    quote = PriceQuote(price=rate, currency="RUB", source="cbr")
                    if _store(session, Instrument(code, "currency"), quote, cbr_rates.date):
                        result.rates += 1

    logger.info(
        "price refresh: instruments=%d stored=%d rates=%d skipped_manual=%d failed=%d",
        result.instruments,
        result.stored,
        result.rates,
        result.skipped_manual,
        result.failed,
    )
    return result

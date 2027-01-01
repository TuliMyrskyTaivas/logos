from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .config import Settings
from .holdings import (
    CorporateActionRecord,
    TradeEvent,
    load_corporate_actions,
    quantity_on,
)
from .marketdata import cbr, moex
from .marketdata.base import TextFetcher
from .marketdata.http import make_fetcher
from .models import Asset as AssetModel
from .models import Price as PriceModel
from .models import Trade as TradeModel
from .valuation import (
    CASH_CLASS_CODE,
    Instrument,
    convert_to_base,
    instrument_of,
    latest_rate_map,
    store_valuation_snapshot,
)

logger = logging.getLogger("eign.backfill")

PRICE_QUANTUM = Decimal("0.00000001")


class BackfillError(Exception):
    """Base error of the valuation backfill task."""


class BackfillValidationError(BackfillError):
    """The backfill request is inconsistent."""


class BackfillNotFoundError(BackfillError):
    """A position referenced by the backfill request does not belong to the user."""


class BackfillUpstreamError(BackfillError):
    """Required market data could not be loaded."""


@dataclass(frozen=True)
class BackfillPosition:
    """A report position and its closing quantity from the broker report."""

    asset_id: int
    closing_quantity: Decimal


@dataclass(frozen=True)
class SkippedAsset:
    """An asset excluded from the historical valuation."""

    asset_id: int
    name: str
    isin: str | None
    reason: str


@dataclass(frozen=True)
class SkippedMonth:
    """A grid month for which no snapshot could be stored."""

    month: date
    reason: str


@dataclass(frozen=True)
class BackfillSnapshot:
    """One stored historical valuation."""

    valuation_date: date
    total_value: Decimal
    priced_assets: int
    unpriced_assets: int


@dataclass(frozen=True)
class BackfillSummary:
    """Result of a backfill run."""

    base_currency: str
    date_from: date
    date_to: date
    snapshots: list[BackfillSnapshot]
    created: int
    updated: int
    replaced: int
    prices_stored: int
    rates_stored: int
    skipped_assets: list[SkippedAsset]
    skipped_months: list[SkippedMonth]


@dataclass(frozen=True)
class _AssetHistory:
    asset: AssetModel
    instrument: Instrument | None
    quotes: list[moex.HistoricalQuote]
    is_cash: bool = False


def _month_start(value: date) -> date:
    return value.replace(day=1)


def _next_month(value: date) -> date:
    if value.month == 12:
        return date(value.year + 1, 1, 1)
    return date(value.year, value.month + 1, 1)


def _month_end(value: date) -> date:
    return _next_month(_month_start(value)) - timedelta(days=1)


def _iter_months(start: date, end: date) -> list[date]:
    months: list[date] = []
    current = _month_start(start)
    last = _month_start(end)
    while current <= last:
        months.append(current)
        current = _next_month(current)
    return months


def _first_trade_date(events: Sequence[TradeEvent]) -> date | None:
    return events[0].trade_date if events else None


def _position_months(
    *,
    asset: AssetModel,
    events: Sequence[TradeEvent],
    actions: Sequence[CorporateActionRecord],
    closing_quantity: Decimal,
    date_from: date,
    date_to: date,
) -> list[date]:
    """Months of the current report in which a report position is backfilled."""
    first_date = _first_trade_date(events)
    if first_date is None and asset.quantity > 0:
        first_date = asset.created_at.date()
    if first_date is None or first_date > date_to:
        return []

    start_month = _month_start(max(date_from, first_date))
    last_month = _month_start(date_to)
    if start_month > last_month:
        return []

    if closing_quantity > 0:
        end_month = last_month
    else:
        end_month = None
        for month in _iter_months(start_month, last_month):
            if quantity_on(events, actions, _month_end(month)) > 0:
                end_month = month
        if end_month is None:
            return []
    return _iter_months(start_month, end_month)


def _monthly_closes(quotes: Sequence[moex.HistoricalQuote]) -> list[moex.HistoricalQuote]:
    """Keep the last quote of each calendar month."""
    by_month: dict[date, moex.HistoricalQuote] = {}
    for quote in quotes:
        by_month[_month_start(quote.date)] = quote
    return [by_month[month] for month in sorted(by_month)]


def _latest_quote(
    quotes: Sequence[moex.HistoricalQuote], day: date
) -> moex.HistoricalQuote | None:
    latest: moex.HistoricalQuote | None = None
    for quote in quotes:
        if quote.date > day:
            break
        latest = quote
    return latest


def _upsert_price(
    session: Session,
    *,
    instrument: str,
    instrument_type: str,
    source: str,
    price_date: date,
    price: Decimal,
    currency: str,
) -> bool:
    """Insert or update one cached price; return whether the stored value changed."""
    row = session.execute(
        select(PriceModel).where(
            PriceModel.instrument == instrument,
            PriceModel.source == source,
            PriceModel.price_date == price_date,
        )
    ).scalar_one_or_none()
    quantized = price.quantize(PRICE_QUANTUM)
    currency_code = currency.strip().upper()
    if row is None:
        session.add(
            PriceModel(
                instrument=instrument,
                instrument_type=instrument_type,
                source=source,
                price_date=price_date,
                price=quantized,
                currency=currency_code,
            )
        )
        session.flush()
        return True
    changed = (
        row.instrument_type != instrument_type
        or row.price != quantized
        or row.currency != currency_code
    )
    if changed:
        row.instrument_type = instrument_type
        row.price = quantized
        row.currency = currency_code
        session.flush()
    return changed


def backfill_valuations(
    session: Session,
    *,
    owner_id: int,
    base_currency: str,
    date_from: date,
    date_to: date,
    positions: Sequence[BackfillPosition],
    settings: Settings,
    fetcher: TextFetcher | None = None,
    today: date | None = None,
) -> BackfillSummary:
    """Build monthly valuation snapshots from historical MOEX prices.

    CASH assets are valued at face value (1 in their currency) from the
    reconstructed trade balance and do not require ISIN/MOEX history. The
    report period is `[date_from, date_to]`. Only months of this report are
    backfilled; for each report position the range starts with the month of
    its first appearance in Eign and ends with the report end when the
    position still exists there (`closing_quantity > 0`), otherwise with the
    last month-end when the reconstructed quantity was positive.
    """
    if date_from > date_to:
        raise BackfillValidationError("dateFrom must not be later than dateTo")

    base = (base_currency or "RUB").strip().upper()
    text_fetcher = fetcher or make_fetcher(settings.marketdata_timeout)
    current_day = today or date.today()
    cutoff = min(date_to, current_day)

    assets = session.execute(
        select(AssetModel)
        .options(joinedload(AssetModel.asset_class))
        .where(AssetModel.owner_id == owner_id)
        .order_by(AssetModel.id)
    ).scalars().all()
    assets_by_id = {asset.id: asset for asset in assets}

    trade_rows = session.execute(
        select(TradeModel)
        .where(
            TradeModel.owner_id == owner_id,
            TradeModel.affects_quantity.is_(True),
        )
        .order_by(TradeModel.asset_id, TradeModel.trade_date, TradeModel.id)
    ).scalars().all()
    events_by_asset: dict[int, list[TradeEvent]] = {}
    for trade in trade_rows:
        delta = trade.quantity if trade.trade_type == "BUY" else -trade.quantity
        events_by_asset.setdefault(trade.asset_id, []).append(
            TradeEvent(trade_date=trade.trade_date, delta=delta)
        )
    actions_by_asset = load_corporate_actions(session, assets_by_id.keys())

    report_months: set[date] = set()
    for position in positions:
        if position.closing_quantity < 0:
            raise BackfillValidationError("closingQuantity must not be negative")
        asset = assets_by_id.get(position.asset_id)
        if asset is None:
            raise BackfillNotFoundError(
                f"Asset {position.asset_id} not found in the portfolio"
            )
        months = _position_months(
            asset=asset,
            events=events_by_asset.get(asset.id, []),
            actions=actions_by_asset.get(asset.id, []),
            closing_quantity=position.closing_quantity,
            date_from=date_from,
            date_to=date_to,
        )
        report_months.update(months)

    if not report_months:
        return BackfillSummary(
            base_currency=base,
            date_from=date_from,
            date_to=date_to,
            snapshots=[],
            created=0,
            updated=0,
            replaced=0,
            prices_stored=0,
            rates_stored=0,
            skipped_assets=[],
            skipped_months=[],
        )

    months = sorted(report_months)
    min_month = months[0]
    max_month = months[-1]

    try:
        trading_days = moex.fetch_trading_days(
            fetcher=text_fetcher,
            base_url=settings.moex_url,
            date_from=min_month,
            date_to=cutoff,
        )
    except Exception as exc:  # noqa: BLE001 - surface as an upstream API error
        raise BackfillUpstreamError(
            f"Failed to load MOEX trading calendar: {exc}"
        ) from exc
    if not trading_days:
        raise BackfillUpstreamError("MOEX trading calendar is empty")

    grid_dates: dict[date, date] = {}
    skipped_months: list[SkippedMonth] = []
    for month in months:
        candidates = [
            day
            for day in trading_days
            if _month_start(day) == month and day <= cutoff
        ]
        if candidates:
            grid_dates[month] = max(candidates)
        else:
            skipped_months.append(SkippedMonth(month=month, reason="no_trading_day"))

    if not grid_dates:
        return BackfillSummary(
            base_currency=base,
            date_from=date_from,
            date_to=date_to,
            snapshots=[],
            created=0,
            updated=0,
            replaced=0,
            prices_stored=0,
            rates_stored=0,
            skipped_assets=[],
            skipped_months=skipped_months,
        )

    grid_day_list = sorted(set(grid_dates.values()))
    history_start = _month_start(min_month - timedelta(days=1))
    history_end = max(grid_day_list)

    skipped_assets: list[SkippedAsset] = []
    histories: list[_AssetHistory] = []
    history_by_isin: dict[str, list[moex.HistoricalQuote] | None] = {}

    for asset in assets:
        events = events_by_asset.get(asset.id, [])
        actions = actions_by_asset.get(asset.id, [])
        held = any(quantity_on(events, actions, day) > 0 for day in grid_day_list)
        if not held:
            continue

        if asset.asset_class.code == CASH_CLASS_CODE:
            histories.append(
                _AssetHistory(
                    asset=asset,
                    instrument=None,
                    quotes=[],
                    is_cash=True,
                )
            )
            continue

        isin = (asset.isin or "").strip().upper()
        if not isin:
            skipped_assets.append(
                SkippedAsset(
                    asset_id=asset.id,
                    name=asset.name,
                    isin=None,
                    reason="no_isin",
                )
            )
            continue

        instrument = instrument_of(asset)
        if instrument is None or instrument.instrument_type not in ("ticker", "isin"):
            skipped_assets.append(
                SkippedAsset(
                    asset_id=asset.id,
                    name=asset.name,
                    isin=isin,
                    reason="unsupported_instrument",
                )
            )
            continue

        if isin not in history_by_isin:
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    history_by_isin[isin] = moex.fetch_history(
                        isin,
                        fetcher=text_fetcher,
                        base_url=settings.moex_url,
                        date_from=history_start,
                        date_to=history_end,
                        require_exact=True,
                    )
                    last_error = None
                    break
                except Exception as exc:  # noqa: BLE001 - retry transient network errors
                    last_error = exc
                    if attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
            if last_error is not None:
                logger.warning(
                    "MOEX history failed for %s (%s): %s", asset.name, isin, last_error
                )
                history_by_isin[isin] = None
        daily_quotes = history_by_isin[isin]
        if not daily_quotes:
            skipped_assets.append(
                SkippedAsset(
                    asset_id=asset.id,
                    name=asset.name,
                    isin=isin,
                    reason="no_moex_history",
                )
            )
            continue

        quotes = _monthly_closes(daily_quotes)
        if not quotes:
            skipped_assets.append(
                SkippedAsset(
                    asset_id=asset.id,
                    name=asset.name,
                    isin=isin,
                    reason="no_moex_history",
                )
            )
            continue
        histories.append(
            _AssetHistory(asset=asset, instrument=instrument, quotes=quotes)
        )

    prices_stored = 0
    stored_price_keys: set[tuple[str, date]] = set()
    for history_item in histories:
        if history_item.is_cash or history_item.instrument is None:
            continue
        instrument = history_item.instrument
        for quote in history_item.quotes:
            key = (instrument.identifier, quote.date)
            if key in stored_price_keys:
                continue
            stored_price_keys.add(key)
            if _upsert_price(
                session,
                instrument=instrument.identifier,
                instrument_type=instrument.instrument_type,
                source="moex",
                price_date=quote.date,
                price=quote.price,
                currency=quote.currency,
            ):
                prices_stored += 1

    required_currencies: set[str] = {base}
    for history_item in histories:
        if history_item.is_cash:
            required_currencies.add(history_item.asset.currency.strip().upper())
            continue
        for quote in history_item.quotes:
            required_currencies.add(quote.currency.strip().upper())

    rates_stored = 0
    if required_currencies - {"RUB"}:
        for snapshot_day in grid_day_list:
            rates = None
            last_error = None
            for attempt in range(3):
                try:
                    rates = cbr.fetch_rates(
                        fetcher=text_fetcher,
                        base_url=settings.cbr_url,
                        as_of=snapshot_day,
                    )
                    last_error = None
                    break
                except Exception as exc:  # noqa: BLE001 - retry transient network errors
                    last_error = exc
                    if attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
            if last_error is not None:
                logger.warning("CBR rates failed for %s: %s", snapshot_day, last_error)
                continue
            if rates is None:
                continue
            for code in sorted(required_currencies - {"RUB"}):
                rate = rates.rates.get(code)
                if rate is None:
                    continue
                if _upsert_price(
                    session,
                    instrument=code,
                    instrument_type="currency",
                    source="cbr",
                    price_date=rates.date,
                    price=rate,
                    currency="RUB",
                ):
                    rates_stored += 1

    needed_rate_codes = required_currencies - {"RUB"}
    snapshots: list[BackfillSnapshot] = []
    created = 0
    updated = 0
    replaced = 0

    for month in months:
        snapshot_day = grid_dates.get(month)
        if snapshot_day is None:
            continue

        rates_map = latest_rate_map(session, needed_rate_codes, as_of=snapshot_day)
        total = Decimal(0)
        by_class: dict[int, tuple[str, Decimal]] = {}
        priced_assets = 0
        unpriced_assets = 0

        for history_item in histories:
            asset = history_item.asset
            events = events_by_asset.get(asset.id, [])
            actions = actions_by_asset.get(asset.id, [])
            quantity = quantity_on(events, actions, snapshot_day)
            if quantity <= 0:
                continue
            if history_item.is_cash:
                value = quantity
                value_currency = asset.currency
            else:
                quote = _latest_quote(history_item.quotes, snapshot_day)
                if quote is None:
                    unpriced_assets += 1
                    continue
                value = quantity * quote.price
                value_currency = quote.currency
            value_base = convert_to_base(
                value,
                value_currency.strip().upper(),
                base,
                rates_map,
            )
            if value_base is None:
                unpriced_assets += 1
                continue

            priced_assets += 1
            total += value_base
            class_id = asset.asset_class_id
            class_code = asset.asset_class.code
            _existing_code, class_total = by_class.get(
                class_id, (class_code, Decimal(0))
            )
            by_class[class_id] = (class_code, class_total + value_base)

        if priced_assets == 0:
            skipped_months.append(
                SkippedMonth(month=month, reason="no_priced_positions")
            )
            continue
        if total == 0 and unpriced_assets > 0:
            skipped_months.append(SkippedMonth(month=month, reason="no_value"))
            continue

        _snapshot, was_created, replaced_count = store_valuation_snapshot(
            session,
            owner_id=owner_id,
            valuation_date=snapshot_day,
            total_value=total,
            currency=base,
            created_by="backfill",
            by_class=by_class,
        )
        if was_created:
            created += 1
        else:
            updated += 1
        replaced += replaced_count
        snapshots.append(
            BackfillSnapshot(
                valuation_date=snapshot_day,
                total_value=total,
                priced_assets=priced_assets,
                unpriced_assets=unpriced_assets,
            )
        )

    skipped_months.sort(key=lambda item: item.month)
    return BackfillSummary(
        base_currency=base,
        date_from=date_from,
        date_to=date_to,
        snapshots=snapshots,
        created=created,
        updated=updated,
        replaced=replaced,
        prices_stored=prices_stored,
        rates_stored=rates_stored,
        skipped_assets=skipped_assets,
        skipped_months=skipped_months,
    )

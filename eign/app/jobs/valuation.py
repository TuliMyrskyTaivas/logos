from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select

from ..config import Settings, get_settings
from ..database import backend_session_scope
from ..marketdata import moex
from ..marketdata.base import TextFetcher
from ..marketdata.http import make_fetcher
from ..models import User as UserModel
from ..valuation import store_valuation_snapshot, value_portfolio

logger = logging.getLogger("eign.jobs.valuation")


@dataclass
class SnapshotResult:
    """Summary of one snapshot run."""

    users: int = 0
    snapshots: int = 0
    skipped: int = 0
    unpriced: int = 0
    replaced: int = 0


def _last_weekday_of_month(day: date) -> date:
    last_day = date(day.year + (day.month == 12), (day.month % 12) + 1, 1) - timedelta(days=1)
    while last_day.weekday() >= 5:
        last_day -= timedelta(days=1)
    return last_day


def previous_month_last_trading_day(
    today: date,
    *,
    settings: Settings,
    fetcher: TextFetcher | None = None,
) -> date:
    """Last MOEX trading day of the month preceding `today`."""
    previous_month_end = today.replace(day=1) - timedelta(days=1)
    month_start = previous_month_end.replace(day=1)
    try:
        trading_days = moex.fetch_trading_days(
            fetcher=fetcher or make_fetcher(settings.marketdata_timeout),
            base_url=settings.moex_url,
            date_from=month_start,
            date_to=previous_month_end,
        )
    except Exception as exc:  # noqa: BLE001 - the snapshot must still be attempted
        logger.warning("MOEX trading calendar is unavailable: %s", exc)
        trading_days = []
    if trading_days:
        return max(trading_days)
    return _last_weekday_of_month(previous_month_end)


def snapshot_valuations(
    *,
    as_of: date | None = None,
    settings: Settings | None = None,
    fetcher: TextFetcher | None = None,
) -> SnapshotResult:
    """Store a valuation snapshot per user for the given date.

    Uses the `eign_backend` role: it reads positions and prices and writes
    `valuations` / `valuation_items`, which the API role cannot modify.
    When `as_of` is omitted, the snapshot date is the last MOEX trading day of
    the previous month (the job runs on the 1st at 03:00). Re-running for the
    same date updates the existing snapshot, and any other snapshot in the same
    calendar month is replaced, so a monthly run is idempotent and safe to
    repeat after a price fix.
    """
    settings = settings or get_settings()
    valuation_date = as_of or previous_month_last_trading_day(
        date.today(), settings=settings, fetcher=fetcher
    )
    result = SnapshotResult()

    with backend_session_scope() as session:
        users = session.execute(
            select(UserModel).where(UserModel.is_active.is_(True)).order_by(UserModel.id)
        ).scalars().all()

        for user in users:
            valuation = value_portfolio(
                session, user.id, user.base_currency, valuation_date
            )
            if not valuation.positions:
                # Nothing to value: keep the history free of empty entries.
                result.skipped += 1
                continue

            if valuation.total == 0 and valuation.unpriced_count > 0:
                logger.warning(
                    "user %s: no position could be valued on %s",
                    user.id,
                    valuation_date,
                )
                result.skipped += 1
                continue

            result.users += 1
            result.unpriced += valuation.unpriced_count
            _snapshot, _created, replaced = store_valuation_snapshot(
                session,
                owner_id=user.id,
                valuation_date=valuation_date,
                total_value=valuation.total,
                currency=valuation.base_currency,
                created_by="backend",
                by_class=valuation.by_class,
            )
            result.replaced += replaced
            result.snapshots += 1

    logger.info(
        "valuation snapshot %s: users=%d snapshots=%d skipped=%d unpriced_positions=%d",
        valuation_date,
        result.users,
        result.snapshots,
        result.skipped,
        result.unpriced,
    )
    return result

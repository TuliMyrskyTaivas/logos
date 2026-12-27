from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, cast
from urllib.parse import quote

from .base import PriceQuote, TextFetcher
from .http import fetch_text

DEFAULT_BASE_URL = "https://iss.moex.com"
# A liquid MOEX share used to derive the exchange trading calendar.
CALENDAR_SECURITY = "SBER"
# Percentage-priced instruments (bonds) are quoted in percent of the face value.
PERCENT_UNIT = "%"
# ISS returns history in pages; this guards against a broken cursor block.
MAX_HISTORY_PAGES = 1000


@dataclass(frozen=True)
class Board:
    """A MOEX trading board of a security."""

    secid: str
    boardid: str
    engine: str
    market: str
    unit: str
    currency: str


@dataclass(frozen=True)
class HistoricalQuote:
    """A daily close of a MOEX security."""

    date: date
    price: Decimal
    currency: str


def _table(payload: object, name: str) -> tuple[list[str], list[list[Any]]]:
    """Return the (columns, rows) of one ISS table."""
    if not isinstance(payload, dict):
        return [], []
    table = cast(dict[str, Any], payload).get(name)
    if not isinstance(table, dict):
        return [], []
    table_data = cast(dict[str, Any], table)
    columns_raw = table_data.get("columns")
    rows_raw = table_data.get("data")
    columns = (
        [str(column) for column in cast(list[Any], columns_raw)]
        if isinstance(columns_raw, list)
        else []
    )
    rows = (
        [cast(list[Any], row) for row in cast(list[Any], rows_raw) if isinstance(row, list)]
        if isinstance(rows_raw, list)
        else []
    )
    return columns, rows


def _records(payload: Any, name: str) -> list[dict[str, Any]]:
    columns, rows = _table(payload, name)
    return [dict(zip(columns, row, strict=False)) for row in rows]


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError):
        return None


def resolve_secid(
    identifier: str,
    fetcher: TextFetcher,
    base_url: str,
    *,
    require_exact: bool = False,
) -> str | None:
    """Find the MOEX security code for a ticker or an ISIN.

    With `require_exact=True` only an exact ISIN or secid match is accepted;
    the fallback to the first search result is useful for current quotes but
    not for historical backfill of a concrete position.
    """
    url = (
        f"{base_url}/iss/securities.json?q={quote(identifier)}"
        "&iss.meta=off&iss.only=securities"
    )
    records = _records(json.loads(fetcher(url)), "securities")
    wanted = identifier.strip().upper()
    traded = [record for record in records if record.get("is_traded") == 1]
    for record in traded:
        if str(record.get("isin") or "").upper() == wanted:
            return str(record["secid"])
        if str(record.get("secid") or "").upper() == wanted:
            return str(record["secid"])
    if require_exact:
        for record in records:
            if str(record.get("isin") or "").upper() == wanted:
                return str(record["secid"])
            if str(record.get("secid") or "").upper() == wanted:
                return str(record["secid"])
        return None
    return str(traded[0]["secid"]) if traded else None


def _pick_board(
    boards: list[dict[str, Any]], *, allow_untraded: bool = False
) -> dict[str, Any] | None:
    """Prefer the primary trading board, otherwise a traded one."""
    for board in boards:
        if board.get("is_primary") == 1 and board.get("is_traded") == 1:
            return board
    for board in boards:
        if board.get("is_traded") == 1:
            return board
    if allow_untraded:
        for board in boards:
            if board.get("is_primary") == 1:
                return board
        if boards:
            return boards[0]
    return None


def _face_value(description: list[dict[str, Any]]) -> Decimal | None:
    for record in description:
        if record.get("name") == "FACEVALUE":
            return _decimal(record.get("value"))
    return None


def _market_price(marketdata: list[dict[str, Any]]) -> Decimal | None:
    if not marketdata:
        return None
    row = marketdata[0]
    for field in ("LAST", "LCURRENTPRICE"):
        value = row.get(field)
        if value is None:
            continue
        price = _decimal(value)
        if price is not None and price > 0:
            return price
    return None


def _history_price(record: dict[str, Any]) -> Decimal | None:
    for field in ("CLOSE", "LEGALCLOSEPRICE"):
        price = _decimal(record.get(field))
        if price is not None and price > 0:
            return price
    return None


def _record_date(value: object) -> date | None:
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _security_details(
    identifier: str,
    fetcher: TextFetcher,
    base_url: str,
    *,
    require_exact: bool = False,
) -> tuple[str, Board, Decimal | None] | None:
    secid = resolve_secid(identifier, fetcher, base_url, require_exact=require_exact)
    if secid is None:
        return None

    details = json.loads(
        fetcher(
            f"{base_url}/iss/securities/{quote(secid)}.json"
            "?iss.meta=off&iss.only=boards,description"
        )
    )
    board_row = _pick_board(
        _records(details, "boards"), allow_untraded=require_exact
    )
    if board_row is None:
        return None

    board = Board(
        secid=str(board_row["secid"]),
        boardid=str(board_row["boardid"]),
        engine=str(board_row.get("engine") or "stock"),
        market=str(board_row.get("market") or "shares"),
        unit=str(board_row.get("unit") or ""),
        currency=str(board_row.get("currencyid") or "RUB"),
    )
    return board.secid, board, _face_value(_records(details, "description"))


def _history_url(
    board: Board,
    *,
    base_url: str,
    date_from: date,
    date_to: date,
    start: int,
) -> str:
    url = (
        f"{base_url}/iss/history/engines/{quote(board.engine)}/markets/{quote(board.market)}"
        f"/boards/{quote(board.boardid)}/securities/{quote(board.secid)}.json"
        f"?iss.meta=off&iss.only=history,history.cursor&from={date_from.isoformat()}"
        f"&till={date_to.isoformat()}"
    )
    if start:
        url += f"&start={start}"
    return url


def fetch_history(
    identifier: str,
    *,
    fetcher: TextFetcher = fetch_text,
    base_url: str = DEFAULT_BASE_URL,
    date_from: date,
    date_to: date,
    require_exact: bool = False,
) -> list[HistoricalQuote]:
    """Return daily closes of a MOEX security for a date range, oldest first.

    Bonds quoted as a percentage of their face value are converted to a price
    per unit, using the historical `FACEVALUE` from the history row when it is
    available and the issue description as a fallback.
    """
    resolved = _security_details(
        identifier, fetcher, base_url, require_exact=require_exact
    )
    if resolved is None:
        return []
    secid, board, description_face = resolved
    if secid != board.secid:
        board = Board(
            secid=secid,
            boardid=board.boardid,
            engine=board.engine,
            market=board.market,
            unit=board.unit,
            currency=board.currency,
        )

    quotes: dict[date, HistoricalQuote] = {}
    start = 0
    for _ in range(MAX_HISTORY_PAGES):
        url = _history_url(
            board, base_url=base_url, date_from=date_from, date_to=date_to, start=start
        )
        payload = json.loads(fetcher(url))
        records = _records(payload, "history")
        if not records:
            break
        for record in records:
            tradedate = _record_date(record.get("TRADEDATE"))
            price = _history_price(record)
            if tradedate is None or price is None:
                continue
            if board.unit == PERCENT_UNIT:
                face = _decimal(record.get("FACEVALUE")) or description_face
                if face is None or face <= 0:
                    continue
                price = price * face / Decimal(100)
            if tradedate < date_from or tradedate > date_to:
                continue
            quotes[tradedate] = HistoricalQuote(
                date=tradedate,
                price=price.quantize(Decimal("0.00000001")),
                currency=board.currency,
            )

        cursor_rows = _records(payload, "history.cursor")
        total: int | None = None
        if cursor_rows:
            total_value = _decimal(cursor_rows[0].get("TOTAL"))
            if total_value is not None:
                total = int(total_value)
        start += len(records)
        if total is None or start >= total:
            break

    return [quotes[key] for key in sorted(quotes)]


def fetch_trading_days(
    *,
    fetcher: TextFetcher = fetch_text,
    base_url: str = DEFAULT_BASE_URL,
    date_from: date,
    date_to: date,
) -> list[date]:
    """Return MOEX trading days in a date range using a liquid benchmark share."""
    quotes = fetch_history(
        CALENDAR_SECURITY,
        fetcher=fetcher,
        base_url=base_url,
        date_from=date_from,
        date_to=date_to,
    )
    return sorted({quote.date for quote in quotes})


def _previous_close(
    board: Board,
    fetcher: TextFetcher,
    base_url: str,
    as_of: date,
) -> Decimal | None:
    """Return the close of the last trading day before `as_of`."""
    start = as_of - timedelta(days=30)
    end = as_of - timedelta(days=1)
    url = _history_url(board, base_url=base_url, date_from=start, date_to=end, start=0)
    records = _records(json.loads(fetcher(url)), "history")

    closes: list[tuple[str, Decimal]] = []
    for record in records:
        tradedate = str(record.get("TRADEDATE") or "")
        for field in ("CLOSE", "LEGALCLOSEPRICE"):
            value = record.get(field)
            if value is None:
                continue
            close = _decimal(value)
            if close is not None and close > 0:
                closes.append((tradedate, close))
                break
    if not closes:
        return None
    return max(closes, key=lambda item: item[0])[1]


def fetch_quote(
    identifier: str,
    *,
    fetcher: TextFetcher = fetch_text,
    base_url: str = DEFAULT_BASE_URL,
    as_of: date | None = None,
) -> PriceQuote | None:
    """Return the current price of a MOEX security, or its previous close.

    The last trade price (`LAST` then `LCURRENTPRICE`) is used first; when no
    current trade price is available, the close of the previous trading day is
    taken from MOEX ISS history. Bonds are quoted in percent of the face
    value, so the result is converted to a price per unit in the board
    currency.
    """
    resolved = _security_details(identifier, fetcher, base_url)
    if resolved is None:
        return None
    _secid, board, face_value = resolved

    marketdata = _records(
        json.loads(
            fetcher(
                f"{base_url}/iss/engines/{quote(board.engine)}/markets/{quote(board.market)}"
                f"/boards/{quote(board.boardid)}/securities/{quote(board.secid)}.json"
                "?iss.meta=off&iss.only=marketdata"
            )
        ),
        "marketdata",
    )
    price = _market_price(marketdata)
    if price is None:
        price = _previous_close(
            board, fetcher, base_url, as_of or date.today()
        )
    if price is None:
        return None

    if board.unit == PERCENT_UNIT:
        if face_value is None:
            return None
        price = price * face_value / Decimal(100)

    return PriceQuote(
        price=price.quantize(Decimal("0.00000001")),
        currency=board.currency,
        source="moex",
    )

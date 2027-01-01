"""Import trades and incomes from an Alfa-Bank broker Excel report into Eign via the HTTP API.

The script reads the report sheets:

* ``Динамика позиций`` — the instrument catalogue and the opening/closing
  positions;
* ``Завершенные сделки`` — completed securities trades;
* ``Движение ДС`` — all cash movements, cash balances, dividends and ZPIF
  payouts.

The trade side is encoded by the quantity sign: a negative quantity is a sale,
a positive one is a purchase. The first line of the ``№ сделки`` cell is the
trade number. Opening balances are restored as BUY trades dated at the report
period start, and skipped when prior Eign history already holds the same
position before the period start, so consecutive yearly reports can be layered
without double counting.

Positions are created under the custodian ``Альфа-Банк`` and matched only among
assets of that custodian, so a position of another broker with the same ISIN is
kept separate. Every cash flow row is imported as a CASH trade using its
currency account: transfers are external DEPOSIT/WITHDRAWAL flows, trade
settlements/fees/taxes are internal, and income payments are registered both as
``POST /income`` (``creditCash=false``) and as linked internal CASH credits.
Promotional payments (``Деньги за первые инвестиции``, ``Акция в подарок``) are
not investment income but are still imported as external cash deposits.
Multiple income payments for the same asset, month and income type are
aggregated into one income row. Opening/closing cash balances are reconciled;
differences produce a CASH_ADJUSTMENT with a warning. Unrecognised cash
operations are treated as CASH_ADJUSTMENT and reported.

The script is idempotent: a trade is identified by its note (the Alfa-Bank trade
number, or the opening balance marker), and incomes are skipped when Eign
already has a row for the same position, month and type. Sells rejected by the
API with ``409`` (more units sold than held) are skipped with a warning and
reported at the end.

Usage (from the ``eign`` directory):

    python import_alpha_broker_report.py --input ..\alpha-2025.xlsx --dry-run
    python import_alpha_broker_report.py --input ..\alpha-2025.xlsx
    python import_alpha_broker_report.py --help
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import ssl
import tempfile
import urllib.error
import urllib.request
import warnings
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, cast

import openpyxl

# 127.0.0.1 avoids the ~2 s Windows fallback when `localhost` resolves to ::1
# first while the API listens only on IPv4.
DEFAULT_API_URL = "http://127.0.0.1:8080"
DEFAULT_LOGIN = "admin"
DEFAULT_CUSTODIAN = "Альфа-Банк"
DEFAULT_CURRENCY = "RUB"

MONEY_QUANTUM = Decimal("0.00000001")
OPENING_QUANTITY_TOLERANCE = Decimal("0.000001")
ISIN_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{4,}$")
PERIOD_PATTERN = re.compile(
    r"(\d{2}\.\d{2}\.\d{4})\s*[-–—]\s*(\d{2}\.\d{2}\.\d{4})"
)
FOOTNOTE_PATTERN = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]")

POSITIONS_SHEET = "Динамика позиций"
TRADES_SHEET = "Завершенные сделки"
CASHFLOW_SHEET = "Движение ДС"

CATEGORY_TO_ASSET: dict[str, tuple[str, str, str | None, str | None]] = {
    "акция": ("EQUITY", "share", None, None),
    "облигация": ("BOND", "bond", None, None),
    "пай": ("REIT", "unit", None, None),
    "металл": ("METAL", "g", None, "BULLION"),
}

FUND_MARKERS = ("зпиф", "бпиф", "паиф", "етф", "etf", "пай", "фонд", "парус")
METAL_MARKERS = ("золото", "серебро", "платин", "паллад")

# Income comments sometimes name the issuer rather than the report instrument.
INCOME_ISSUER_ALIASES: dict[str, str] = {
    "total s.a.": "TTE US Equity",
    "totalenergies": "TTE US Equity",
    "british american tobacco": "BTI US Equity",
    "citibank n.a.": "BTI US Equity",
    "the coca-cola company": "KO US Equity",
    "coca-cola": "KO US Equity",
    "chevron corporation": "CVX US Equity",
    "chevron": "CVX US Equity",
    "sturm, ruger": "RGR US",
    "sturm ruger": "RGR US",
    "archer-daniels-midland": "ADM US Equity",
    "archer daniels midland": "ADM US Equity",
    "группа черкизово": "ЧеркизГ-ао",
    "черкизово": "ЧеркизГ-ао",
    "северсталь": "СевСт-ао",
    "газпром нефть": "Газпрнефть",
    "пнк-рентал": "ЗПИФ ПНК",
    "пнк рентал": "ЗПИФ ПНК",
}

INCOME_NAME_STOPWORDS = frozenset(
    {
        "ао",
        "пао",
        "оао",
        "зао",
        "ооо",
        "ак",
        "а",
        "зпиф",
        "etf",
        "us",
        "equity",
        "li",
        "class",
        "group",
        "групп",
        "группа",
        "груп",
        "компаний",
        "фонд",
        "фонда",
    }
)


@dataclass(frozen=True)
class Instrument:
    """Security or instrument parsed from the report."""

    name: str
    isin: str | None
    registration: str | None
    category: str
    opening_quantity: Decimal = Decimal("0")
    opening_value: Decimal = Decimal("0")
    closing_quantity: Decimal = Decimal("0")
    closing_value: Decimal = Decimal("0")
    row: int = 0


@dataclass(frozen=True)
class ReportTrade:
    """A single trade parsed from the report."""

    row: int
    instrument: Instrument
    trade_datetime: datetime
    trade_type: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    currency: str
    trade_number: str
    note: str
    source: str = "trade"


@dataclass(frozen=True)
class ReportIncome:
    """An income payment parsed from the cash flow section of the report."""

    row: int
    instrument: Instrument | None
    payment_date: date
    amount: Decimal
    currency: str
    income_type: str
    comment: str


@dataclass(frozen=True)
class CashFlow:
    """A single signed cash movement from the broker cash flow sheet."""

    row: int
    trade_date: date
    amount: Decimal
    currency: str
    operation: str
    comment: str
    trade_role: str


@dataclass(frozen=True)
class CashBalances:
    """Opening and closing cash balances by currency."""

    opening: dict[str, Decimal]
    closing: dict[str, Decimal]


@dataclass(frozen=True)
class AssetSpec:
    """Position (asset) required by the imported trades."""

    instrument_key: str
    name: str
    isin: str | None
    asset_class_code: str
    unit: str
    currency: str
    metal_code: str | None
    metal_form: str | None
    custodian: str


class EignApiError(RuntimeError):
    """An HTTP error returned by the Eign API."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


def _ssl_context_from_files(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    """Build a client TLS context from a PEM certificate and private key."""
    context = ssl.create_default_context()
    try:
        context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    except (OSError, ssl.SSLError, ValueError) as exc:
        raise RuntimeError(f"cannot load client certificate/key: {exc}") from exc
    return context


def _ssl_context_from_pfx(pfx_path: Path) -> ssl.SSLContext:
    """Build a client TLS context from a PKCS#12/PFX container."""
    try:
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
            pkcs12,
        )
    except ImportError as exc:
        raise RuntimeError(
            "PFX authentication requires the 'cryptography' package "
            "(install it with `pip install cryptography`)"
        ) from exc

    password = os.getenv("EIGN_PFX_PASSWORD")
    if password is None:
        password = getpass.getpass(f"PFX password for {pfx_path}: ")
    password_bytes = password.encode("utf-8") if password else None

    try:
        private_key, certificate, additional_certificates = pkcs12.load_key_and_certificates(
            pfx_path.read_bytes(), password_bytes
        )
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"cannot load PFX container {pfx_path}: {exc}") from exc
    if private_key is None or certificate is None:
        raise RuntimeError(f"PFX container {pfx_path} has no certificate or private key")

    cert_pem = certificate.public_bytes(Encoding.PEM) + b"".join(
        cert.public_bytes(Encoding.PEM) for cert in (additional_certificates or [])
    )
    key_pem = private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    with tempfile.TemporaryDirectory() as tmp_dir:
        cert_path = Path(tmp_dir) / "client-cert.pem"
        key_path = Path(tmp_dir) / "client-key.pem"
        cert_path.write_bytes(cert_pem)
        key_path.write_bytes(key_pem)
        return _ssl_context_from_files(cert_path, key_path)


class EignClient:
    """Minimal JSON client for the Eign API."""

    def __init__(
        self,
        base_url: str,
        login: str | None = None,
        *,
        ssl_context: ssl.SSLContext | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.login = login
        self.ssl_context = ssl_context
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if self.login is not None:
            headers["X-Client-CN"] = self.login
            headers["X-SSL-Client-Verify"] = "SUCCESS"
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=timeout if timeout is not None else self.timeout,
                context=self.ssl_context,
            ) as response:
                payload = response.read().decode("utf-8")
                return json.loads(payload) if payload else None
        except urllib.error.HTTPError as exc:
            raw_detail = exc.read().decode("utf-8", errors="replace")
            raise EignApiError(exc.code, _decode_error_detail(raw_detail)) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"cannot reach Eign API at {self.base_url}: {exc.reason}") from exc

    def get_asset_classes(self) -> list[dict[str, Any]]:
        return list(self._request("GET", "/asset-classes"))

    def get_assets(self) -> list[dict[str, Any]]:
        return list(self._request("GET", "/assets"))

    def create_asset(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(self._request("POST", "/assets", payload))

    def get_trades(self) -> list[dict[str, Any]]:
        return list(self._request("GET", "/trades?includeTechnical=true"))

    def create_trade(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(self._request("POST", "/trades", payload))

    def get_incomes(self) -> list[dict[str, Any]]:
        return list(self._request("GET", "/income"))

    def create_income(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(self._request("POST", "/income", payload))

    def backfill_valuations(
        self,
        date_from: date,
        date_to: date,
        positions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return dict(
            self._request(
                "POST",
                "/valuations/backfill",
                {
                    "dateFrom": date_from.isoformat(),
                    "dateTo": date_to.isoformat(),
                    "positions": positions,
                },
                timeout=300.0,
            )
        )


def _decode_error_detail(payload: str) -> str:
    """Extract the error detail from an Eign/FastAPI JSON error response."""
    try:
        decoded = json.loads(payload)
    except ValueError:
        return payload.strip() or "no response body"
    if isinstance(decoded, dict):
        detail = cast(dict[str, object], decoded).get("detail")
        if detail is not None:
            return detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
    return payload.strip()


def _normalize(text: object) -> str:
    """Normalize report text for case-insensitive, whitespace-tolerant matching."""
    return (
        " ".join(str(text or "").replace("ё", "е").replace("Ё", "Е").split()).lower()
    )


def _clean_header_text(value: object) -> str:
    """Normalize a report header, dropping line breaks and footnote markers."""
    text = str(value or "").replace("\u00a0", " ").replace("ё", "е").replace("Ё", "Е")
    text = FOOTNOTE_PATTERN.sub("", text)
    return " ".join(text.split()).lower()


def _parse_decimal_text(text: str) -> Decimal:
    cleaned = text.strip().replace(" ", "").replace("\u00a0", "")
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        if re.search(r",\d{3}(?:\D|$)", cleaned):
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(",", ".")
    return Decimal(cleaned)


def _to_decimal(value: object, *, default: Decimal | None = None) -> Decimal:
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is not None:
            return default
        raise ValueError("missing numeric value")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    return _parse_decimal_text(str(value))


def _to_money(value: Decimal) -> float:
    return float(value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP))


def _format_decimal(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _parse_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = " ".join(str(value or "").replace("\u00a0", " ").split())
    if not text:
        raise ValueError("missing date or time value")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
    raise ValueError(f"unsupported date/time value: {text!r}")


def _normalize_currency(value: object) -> str:
    code = str(value or "").strip().upper()
    if code == "RUR":
        code = "RUB"
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise ValueError(f"unsupported currency: {value!r}")
    return code


def _instrument_key(instrument: Instrument) -> str:
    if instrument.isin:
        return f"isin:{instrument.isin.upper()}"
    if instrument.registration:
        return f"reg:{_normalize(instrument.registration)}"
    return f"name:{_normalize(instrument.name)}"


def _instrument_label(instrument: Instrument) -> str:
    if instrument.isin:
        return f"{instrument.name} ({instrument.isin})"
    if instrument.registration:
        return f"{instrument.name} ({instrument.registration})"
    return instrument.name


def _merged_value(ws: Any, row: int, col: int) -> Any:
    """Return the cell value or the top-left value of the merged range covering it."""
    value = ws.cell(row, col).value
    if value not in (None, ""):
        return value
    for merged in ws.merged_cells.ranges:
        if merged.min_row <= row <= merged.max_row and merged.min_col <= col <= merged.max_col:
            return ws.cell(merged.min_row, merged.min_col).value
    return value


def _find_sheet(workbook: Any, title: str) -> Any:
    wanted = _normalize(title)
    for ws in workbook.worksheets:
        if _normalize(ws.title) == wanted:
            return ws
    raise ValueError(f"worksheet {title!r} not found in the report")


def _parse_period(workbook: Any) -> tuple[date, date]:
    """Parse the report period dates from the header of any sheet."""
    for ws in workbook.worksheets:
        for row in range(1, min(ws.max_row, 10) + 1):
            for col in range(1, ws.max_column + 1):
                raw = ws.cell(row, col).value
                if not isinstance(raw, str):
                    continue
                match = PERIOD_PATTERN.search(raw)
                if match is None:
                    continue
                start = datetime.strptime(match.group(1), "%d.%m.%Y").date()
                end = datetime.strptime(match.group(2), "%d.%m.%Y").date()
                return start, end
    raise ValueError("report period is not found in the workbook header")


def _infer_instrument_category(
    name: str,
    registration: str | None,
    *,
    from_other_group: bool = False,
) -> str:
    normalized = _normalize(name)
    if "облигац" in normalized:
        return "облигация"
    if any(marker in normalized for marker in FUND_MARKERS):
        return "пай"
    if any(marker in normalized for marker in METAL_MARKERS):
        return "металл"
    if registration and _normalize(registration).startswith("4b"):
        return "облигация"
    if from_other_group:
        return "пай"
    return "акция"


def _normalize_category(
    raw_category: str | None,
    name: str,
    registration: str | None,
) -> str | None:
    normalized = _normalize(raw_category or "")
    if not normalized:
        return None
    if normalized.startswith("акци"):
        return "акция"
    if normalized.startswith("облигац"):
        return "облигация"
    if normalized.startswith("валют") or "денежн" in normalized:
        return None
    if "металл" in normalized or "драгоценн" in normalized:
        return "металл"
    if (
        normalized.startswith("прочее")
        or normalized.startswith("прочие")
        or normalized.startswith("иное")
    ):
        return _infer_instrument_category(name, registration, from_other_group=True)
    return _infer_instrument_category(name, registration)


def _parse_positions(workbook: Any) -> dict[str, Instrument]:
    """Parse the instrument catalogue and opening/closing quantities."""
    ws = _find_sheet(workbook, POSITIONS_SHEET)
    header_row: int | None = None
    for row in range(1, min(ws.max_row, 40) + 1):
        texts = [
            _clean_header_text(ws.cell(row, col).value)
            for col in range(1, ws.max_column + 1)
        ]
        if "инструмент" in texts and "актив" in texts:
            header_row = row
            break
    if header_row is None:
        raise ValueError("header row not found in the positions sheet")

    parent_row = header_row - 1 if header_row > 1 else None
    instrument_col: int | None = None
    asset_col: int | None = None
    opening_qty_col: int | None = None
    opening_value_col: int | None = None
    closing_qty_col: int | None = None
    closing_value_col: int | None = None
    for col in range(1, ws.max_column + 1):
        header = _clean_header_text(ws.cell(header_row, col).value)
        if not header:
            continue
        parent = (
            _clean_header_text(_merged_value(ws, parent_row, col))
            if parent_row is not None
            else ""
        )
        if header == "инструмент":
            instrument_col = col
        elif header == "актив":
            asset_col = col
        elif header.startswith("кол-во") and parent.startswith("на начало"):
            opening_qty_col = col
        elif header.startswith("стоимость") and parent.startswith("на начало"):
            opening_value_col = col
        elif header.startswith("кол-во") and parent.startswith("на конец"):
            closing_qty_col = col
        elif header.startswith("стоимость") and parent.startswith("на конец"):
            closing_value_col = col
    columns = (
        instrument_col,
        asset_col,
        opening_qty_col,
        opening_value_col,
        closing_qty_col,
        closing_value_col,
    )
    if any(column is None for column in columns):
        raise ValueError("cannot find the positions sheet columns")
    assert instrument_col is not None
    assert asset_col is not None
    assert opening_qty_col is not None
    assert opening_value_col is not None
    assert closing_qty_col is not None
    assert closing_value_col is not None

    instruments: dict[str, Instrument] = {}
    current_category: str | None = None
    last_key: str | None = None
    row = header_row + 1
    while row <= ws.max_row:
        raw_category = ws.cell(row, instrument_col).value
        if raw_category not in (None, ""):
            current_category = str(raw_category).strip()
        raw_asset = ws.cell(row, asset_col).value
        if raw_asset in (None, ""):
            row += 1
            continue

        asset_text = " ".join(str(raw_asset).replace("\u00a0", " ").split())
        normalized_asset = _normalize(asset_text)
        if normalized_asset.startswith("стоимость всех позиций") or normalized_asset.startswith(
            "итого"
        ):
            break

        if ISIN_PATTERN.match(asset_text.upper()):
            # Identifier row that was not consumed by the look-ahead below.
            if last_key is not None:
                previous = instruments.get(last_key)
                if previous is not None and previous.isin is None:
                    updated = replace(previous, isin=asset_text.upper())
                    instruments.pop(last_key)
                    last_key = _instrument_key(updated)
                    instruments[last_key] = updated
            row += 1
            continue

        name_lines = [line.strip() for line in str(raw_asset).splitlines() if line.strip()]
        name = " ".join(name_lines) if name_lines else asset_text
        isin: str | None = None
        registration: str | None = None
        if len(name_lines) >= 2 and ISIN_PATTERN.match(name_lines[-1].upper()):
            isin = name_lines[-1].upper()
            name = " ".join(name_lines[:-1])

        consumed_next = False
        if row < ws.max_row:
            next_raw = ws.cell(row + 1, asset_col).value
            next_text = (
                " ".join(str(next_raw).replace("\u00a0", " ").split())
                if next_raw not in (None, "")
                else ""
            )
            if next_text and ISIN_PATTERN.match(next_text.upper()):
                isin = next_text.upper()
                consumed_next = True
            elif (
                next_text
                and IDENTIFIER_PATTERN.match(next_text)
                and any(ch.isdigit() for ch in next_text)
            ):
                registration = next_text
                consumed_next = True

        category = _normalize_category(current_category, name, registration)
        if category is None:
            row += 2 if consumed_next else 1
            continue

        instrument = Instrument(
            name=name,
            isin=isin,
            registration=registration,
            category=category,
            opening_quantity=_to_decimal(
                ws.cell(row, opening_qty_col).value, default=Decimal("0")
            ),
            opening_value=_to_decimal(
                ws.cell(row, opening_value_col).value, default=Decimal("0")
            ),
            closing_quantity=_to_decimal(
                ws.cell(row, closing_qty_col).value, default=Decimal("0")
            ),
            closing_value=_to_decimal(
                ws.cell(row, closing_value_col).value, default=Decimal("0")
            ),
            row=row,
        )
        key = _instrument_key(instrument)
        instruments[key] = instrument
        last_key = key
        row += 2 if consumed_next else 1

    if not instruments:
        raise ValueError("no instruments found in the positions sheet")
    return instruments


def _resolve_instrument(
    instruments: dict[str, Instrument],
    name: str,
    isin: str | None,
    registration: str | None,
    row: int,
) -> Instrument:
    """Find an instrument in the catalogue or register a new one inferred from a trade."""
    if isin:
        for instrument in instruments.values():
            if instrument.isin and instrument.isin.upper() == isin.upper():
                return instrument

    normalized_name = _normalize(name)
    for key, instrument in list(instruments.items()):
        if _normalize(instrument.name) != normalized_name:
            continue
        if isin and instrument.isin and instrument.isin.upper() != isin.upper():
            continue
        if isin and instrument.isin is None:
            updated = replace(
                instrument,
                isin=isin.upper(),
                registration=instrument.registration or registration,
            )
            instruments.pop(key)
            instruments[_instrument_key(updated)] = updated
            return updated
        if registration and instrument.registration is None:
            updated = replace(instrument, registration=registration)
            instruments.pop(key)
            instruments[_instrument_key(updated)] = updated
            return updated
        return instrument

    inferred_category = _infer_instrument_category(name, registration)
    instrument = Instrument(
        name=name,
        isin=isin.upper() if isin else None,
        registration=registration,
        category=inferred_category,
        row=row,
    )
    instruments[_instrument_key(instrument)] = instrument
    return instrument


def _parse_trades(workbook: Any, instruments: dict[str, Instrument]) -> list[ReportTrade]:
    """Parse completed securities trades from the trades sheet."""
    ws = _find_sheet(workbook, TRADES_SHEET)
    header_row: int | None = None
    for row in range(1, min(ws.max_row, 40) + 1):
        texts = [
            _clean_header_text(ws.cell(row, col).value)
            for col in range(1, ws.max_column + 1)
        ]
        if any("№ сделк" in text for text in texts) and "актив" in texts:
            header_row = row
            break
    if header_row is None:
        raise ValueError("header row not found in the completed trades sheet")

    columns: dict[str, int] = {}
    for col in range(1, ws.max_column + 1):
        text = _clean_header_text(ws.cell(header_row, col).value)
        if not text:
            continue
        if "№ сделк" in text:
            columns["trade_no"] = col
        elif text.startswith("дата заключ"):
            columns["datetime"] = col
        elif "isin" in text:
            columns["isin"] = col
        elif text == "актив":
            columns["instrument"] = col
        elif text.startswith("количество"):
            columns["quantity"] = col
        elif text == "цена":
            columns["price"] = col
        elif text.startswith("сумма сделки"):
            columns["total"] = col
        elif text.startswith("валюта расчет"):
            columns["currency"] = col
        elif text.startswith("валюта комиссии"):
            columns["fee_currency"] = col
        elif text.startswith("комиссия"):
            columns["fee"] = col
    required = (
        "trade_no",
        "datetime",
        "isin",
        "instrument",
        "quantity",
        "price",
        "total",
        "currency",
        "fee",
        "fee_currency",
    )
    missing = [name for name in required if name not in columns]
    if missing:
        raise ValueError(
            "cannot find the completed trades columns: " + ", ".join(missing)
        )

    trades: list[ReportTrade] = []
    for row in range(header_row + 1, ws.max_row + 1):
        raw_number = ws.cell(row, columns["trade_no"]).value
        raw_instrument = ws.cell(row, columns["instrument"]).value
        if raw_number in (None, "") and raw_instrument in (None, ""):
            break
        if raw_instrument in (None, ""):
            raise ValueError(f"missing instrument name in row {row}")

        number_lines = [
            line.strip() for line in str(raw_number or "").splitlines() if line.strip()
        ]
        if not number_lines:
            raise ValueError(f"missing Alfa-Bank trade number in row {row}")
        trade_number = number_lines[0]

        instrument_name = " ".join(
            str(raw_instrument).replace("\u00a0", " ").split()
        )
        raw_isin = ws.cell(row, columns["isin"]).value
        isin_text = (
            " ".join(str(raw_isin).replace("\u00a0", " ").split()).upper()
            if raw_isin not in (None, "")
            else ""
        )
        isin: str | None = None
        registration: str | None = None
        if isin_text:
            if ISIN_PATTERN.match(isin_text):
                isin = isin_text
            else:
                registration = isin_text
        instrument = _resolve_instrument(
            instruments, instrument_name, isin, registration, row
        )

        trade_datetime = _parse_datetime(ws.cell(row, columns["datetime"]).value)
        raw_quantity = _to_decimal(ws.cell(row, columns["quantity"]).value)
        if raw_quantity == 0:
            raise ValueError(f"zero trade quantity in row {row}")
        trade_type = "BUY" if raw_quantity > 0 else "SELL"
        quantity = abs(raw_quantity)

        currency = _normalize_currency(ws.cell(row, columns["currency"]).value)
        if instrument.category == "облигация":
            # The bond trade amount includes accrued coupon income (НКД).
            total = abs(_to_decimal(ws.cell(row, columns["total"]).value))
            price = total / quantity
        else:
            price = _to_decimal(ws.cell(row, columns["price"]).value)
        if price < 0:
            raise ValueError(f"negative price {price} in row {row}")

        fee = _to_decimal(
            ws.cell(row, columns["fee"]).value, default=Decimal("0")
        )
        if fee < 0:
            raise ValueError(f"negative fee {fee} in row {row}")
        raw_fee_currency = ws.cell(row, columns["fee_currency"]).value
        fee_currency = (
            _normalize_currency(raw_fee_currency)
            if raw_fee_currency not in (None, "")
            else currency
        )
        if fee != 0 and fee_currency != currency:
            raise ValueError(
                f"fee currency {fee_currency} differs from settlement currency "
                f"{currency} in row {row}"
            )

        trades.append(
            ReportTrade(
                row=row,
                instrument=instrument,
                trade_datetime=trade_datetime,
                trade_type=trade_type,
                quantity=quantity,
                price=price,
                fee=fee,
                currency=currency,
                trade_number=trade_number,
                note=f"Альфа-Банк, № сделки {trade_number}",
            )
        )
    return trades


def _instrument_name_tokens(name: str) -> list[str]:
    tokens = re.findall(r"[a-zа-я0-9]+", _normalize(name))
    return [
        token
        for token in tokens
        if len(token) >= 3
        and token not in INCOME_NAME_STOPWORDS
        and not (token.startswith("ао") and token[2:].isdigit())
    ]


def _match_income_instrument(
    comment: str, instruments: dict[str, Instrument]
) -> Instrument | None:
    """Match an income payment comment to an instrument by ISIN, registration or name."""
    text = _normalize(comment)
    if not text:
        return None

    for instrument in instruments.values():
        if instrument.isin and instrument.isin.lower() in text:
            return instrument

    exact: list[tuple[int, int, Instrument]] = []
    prefixed: list[tuple[int, int, Instrument]] = []
    for instrument in instruments.values():
        if not instrument.registration:
            continue
        normalized_registration = _normalize(instrument.registration).strip("_ ")
        if not normalized_registration:
            continue
        exact_pattern = rf"(?<![\w-]){re.escape(normalized_registration)}(?![\w-])"
        exact_match = re.search(exact_pattern, text)
        if exact_match is not None:
            exact.append((len(normalized_registration), exact_match.start(), instrument))
            continue
        temporary_pattern = rf"(?<![\w-]){re.escape(normalized_registration)}-[\w-]+"
        temporary_match = re.search(temporary_pattern, text)
        if temporary_match is not None:
            prefixed.append(
                (len(normalized_registration), temporary_match.start(), instrument)
            )
    matches = exact or prefixed
    if matches:
        matches.sort(key=lambda item: (item[0], -item[1]), reverse=True)
        return matches[0][2]

    for alias, instrument_name in INCOME_ISSUER_ALIASES.items():
        if _normalize(alias) not in text:
            continue
        target = _normalize(instrument_name)
        for instrument in instruments.values():
            if _normalize(instrument.name) == target:
                return instrument

    best: tuple[float, int, Instrument] | None = None
    for instrument in instruments.values():
        tokens = _instrument_name_tokens(instrument.name)
        if not tokens:
            continue
        matched = [
            token
            for token in tokens
            if re.search(rf"(?<!\w){re.escape(token)}(?!\w)", text)
        ]
        if not matched:
            continue
        total_chars = sum(len(token) for token in tokens)
        matched_chars = sum(len(token) for token in matched)
        ratio = matched_chars / total_chars if total_chars else 0.0
        score = (ratio, matched_chars)
        if best is None or score > (best[0], best[1]):
            best = (ratio, matched_chars, instrument)

    if best is not None and best[0] >= 0.5:
        return best[2]
    return None


def _is_promo_payment(text: str) -> bool:
    if "выплата по поручению клиента в рамках" in text:
        return True
    return (
        "правилами проведения акции" in text
        and "дивиденд" not in text
        and "купон" not in text
    )


def _classify_income_operation(operation: object, comment: object) -> str | None:
    """Return the Eign income type for a cash flow row, if it is investment income."""
    op = _normalize(operation)
    comment_normalized = _normalize(comment)
    text = f"{op} {comment_normalized}".strip()
    if "дивиденд" in text:
        return "dividend"
    if "купон" in text:
        return "coupon"
    if "процент" in text and "доход" in text:
        return "interest"
    if (
        "доход" in text
        and any(marker in text for marker in ("зпиф", "пай", "паев", "бпиф"))
    ):
        return "dividend"
    if "доход по паям" in op or "доход по паям" in comment_normalized:
        return "dividend"
    return None


def _parse_cash_flow_role(
    operation: str,
    comment: str,
    *,
    amount: Decimal,
    income_type: str | None,
) -> str:
    """Classify a cash flow row into an Eign trade role."""
    if income_type is not None:
        return "INCOME_SETTLEMENT"
    op = _normalize(operation)
    text = f"{op} {_normalize(comment)}"
    if op.startswith("расчеты по сделке"):
        return "TRADE_SETTLEMENT"
    if op.startswith("комиссия по сделке"):
        return "CASH_FEE"
    if "ндфл" in text:
        return "CASH_TAX"
    if op.startswith("перевод"):
        return "DEPOSIT" if amount > 0 else "WITHDRAWAL"
    return "CASH_ADJUSTMENT"


def _parse_block_balance(
    ws: Any, label: str, currency: str
) -> Decimal:
    """Find a cash balance row labelled `label` for `currency`."""
    wanted = _normalize(label)
    for row in range(1, ws.max_row + 1):
        row_text = _normalize(" ".join(
            str(ws.cell(row, col).value or "")
            for col in range(1, ws.max_column + 1)
        ))
        if wanted not in row_text:
            continue
        for probe_row in range(row, min(ws.max_row, row + 5) + 1):
            for col in range(1, ws.max_column + 1):
                cell = str(ws.cell(probe_row, col).value or "").strip().upper()
                if cell != currency:
                    continue
                value_cell = (
                    ws.cell(probe_row + 1, col).value
                    if probe_row < ws.max_row
                    else None
                )
                if value_cell in (None, ""):
                    return Decimal("0")
                return _to_decimal(value_cell)
    return Decimal("0")


def _parse_cash_flows(
    workbook: Any, instruments: dict[str, Instrument]
) -> tuple[
    list[CashFlow],
    list[ReportIncome],
    int,
    list[str],
    CashBalances,
]:
    """Parse all cash movements, incomes and balances from the cash flow sheet."""
    ws = _find_sheet(workbook, CASHFLOW_SHEET)
    header_rows: list[int] = []
    for row in range(1, ws.max_row + 1):
        for col in range(1, ws.max_column + 1):
            if _clean_header_text(ws.cell(row, col).value).startswith(
                "наименование операции"
            ):
                header_rows.append(row)
                break
    if not header_rows:
        raise ValueError("header row not found in the cash flow sheet")

    cash_flows: list[CashFlow] = []
    incomes: list[ReportIncome] = []
    skipped_promo = 0
    unknown_operations: list[str] = []
    opening: dict[str, Decimal] = {}
    closing: dict[str, Decimal] = {}

    for index, header_row in enumerate(header_rows):
        block_end = header_rows[index + 1] - 1 if index + 1 < len(header_rows) else ws.max_row
        operation_col: int | None = None
        comment_col: int | None = None
        date_col: int | None = None
        for col in range(1, ws.max_column + 1):
            text = _clean_header_text(ws.cell(header_row, col).value)
            if not text:
                continue
            if text.startswith("наименование операции"):
                operation_col = col
            elif text.startswith("комментарий"):
                comment_col = col
            elif date_col is None and (text == "дата" or text.startswith("дата ")):
                date_col = col

        amount_col: int | None = None
        block_currency: str | None = None
        subheader_row = header_row + 1
        for col in range(1, ws.max_column + 1):
            raw_currency = _merged_value(ws, subheader_row, col)
            currency_text = str(raw_currency or "").strip().upper()
            if re.fullmatch(r"[A-Z]{3}", currency_text):
                amount_col = col
                block_currency = "RUB" if currency_text == "RUR" else currency_text
                break
        if (
            operation_col is None
            or comment_col is None
            or date_col is None
            or amount_col is None
            or block_currency is None
        ):
            raise ValueError(f"cannot find the cash flow columns after row {header_row}")

        opening[block_currency] = _parse_block_balance(
            ws, "на начало периода", block_currency
        )
        closing[block_currency] = _parse_block_balance(
            ws, "на конец периода", block_currency
        )

        current_date: date | None = None
        for row in range(header_row + 2, block_end + 1):
            stop_row = False
            for col in range(1, ws.max_column + 1):
                text = _clean_header_text(ws.cell(row, col).value)
                if text.startswith("итого") or text.startswith("на конец периода"):
                    stop_row = True
                    break
            if stop_row:
                break

            raw_date = _merged_value(ws, row, date_col)
            if raw_date not in (None, ""):
                current_date = _parse_datetime(raw_date).date()
            raw_operation = ws.cell(row, operation_col).value
            raw_comment = ws.cell(row, comment_col).value
            operation = " ".join(
                str(raw_operation or "").replace("\u00a0", " ").split()
            )
            comment = " ".join(str(raw_comment or "").replace("\u00a0", " ").split())
            if not operation and not comment:
                continue
            raw_amount = ws.cell(row, amount_col).value
            if raw_amount in (None, ""):
                continue
            amount = _to_decimal(raw_amount)
            if amount == 0:
                continue
            if current_date is None:
                raise ValueError(f"missing cash flow date in row {row}")

            normalized_text = _normalize(f"{operation} {comment}")
            is_promo = _is_promo_payment(normalized_text)
            if is_promo:
                skipped_promo += 1
            income_type = _classify_income_operation(operation, comment)
            trade_role = _parse_cash_flow_role(
                operation,
                comment,
                amount=amount,
                income_type=income_type,
            )
            if trade_role == "CASH_ADJUSTMENT":
                unknown_operations.append(
                    f"row {row}: {operation!r} ({comment!r})"
                )
            cash_flows.append(
                CashFlow(
                    row=row,
                    trade_date=current_date,
                    amount=amount,
                    currency=block_currency,
                    operation=operation,
                    comment=comment,
                    trade_role=trade_role,
                )
            )
            if income_type is not None:
                if amount <= 0:
                    raise ValueError(f"non-positive income amount in row {row}")
                instrument = _match_income_instrument(comment, instruments)
                incomes.append(
                    ReportIncome(
                        row=row,
                        instrument=instrument,
                        payment_date=current_date,
                        amount=amount,
                        currency=block_currency,
                        income_type=income_type,
                        comment=comment or operation,
                    )
                )
    return cash_flows, incomes, skipped_promo, unknown_operations, CashBalances(
        opening=opening,
        closing=closing,
    )


def _build_opening_trades(
    instruments: dict[str, Instrument],
    trade_currencies: dict[str, set[str]],
    period_start: date,
) -> list[ReportTrade]:
    opening_trades: list[ReportTrade] = []
    opening_datetime = datetime.combine(period_start, time.min)
    for key, instrument in instruments.items():
        if instrument.opening_quantity <= 0:
            continue
        currencies = trade_currencies.get(key, set())
        if len(currencies) > 1:
            raise ValueError(
                f"instrument {_instrument_label(instrument)!r} has multiple trade currencies: "
                f"{sorted(currencies)}"
            )
        asset_currency = next(iter(currencies)) if currencies else DEFAULT_CURRENCY
        if asset_currency != DEFAULT_CURRENCY:
            raise ValueError(
                f"cannot determine the opening price for {_instrument_label(instrument)!r}: "
                f"the positions sheet values are in RUB, but the position currency is "
                f"{asset_currency}"
            )
        if instrument.opening_value <= 0:
            raise ValueError(
                f"cannot determine opening price for {_instrument_label(instrument)!r}"
            )
        price = instrument.opening_value / instrument.opening_quantity
        opening_trades.append(
            ReportTrade(
                row=instrument.row,
                instrument=instrument,
                trade_datetime=opening_datetime,
                trade_type="BUY",
                quantity=instrument.opening_quantity,
                price=price,
                fee=Decimal("0"),
                currency=asset_currency,
                trade_number=f"OPEN-{period_start:%Y%m%d}-{key}",
                note=(
                    f"Альфа-Банк, входящий остаток на {period_start:%d.%m.%Y}: "
                    f"{_instrument_label(instrument)}"
                ),
                source="opening",
            )
        )
    return opening_trades


def reconcile_positions(
    instruments: dict[str, Instrument], trades: list[ReportTrade]
) -> list[str]:
    """Return closing balance mismatches between the report and the parsed trades."""
    problems: list[str] = []
    for key, instrument in instruments.items():
        net = Decimal("0")
        for trade in trades:
            if _instrument_key(trade.instrument) != key:
                continue
            if trade.trade_type == "BUY":
                net += trade.quantity
            else:
                net -= trade.quantity
        if abs(net - instrument.closing_quantity) > OPENING_QUANTITY_TOLERANCE:
            problems.append(
                f"{_instrument_label(instrument)}: report closing "
                f"{_format_decimal(instrument.closing_quantity)}, trades imply "
                f"{_format_decimal(net)}"
            )
    return problems


def _cash_key(currency: str) -> str:
    return f"cash:{currency}"


def _cash_asset_name(currency: str) -> str:
    return f"Денежные средства {currency}"


def parse_report(
    path: Path,
) -> tuple[
    list[ReportTrade],
    list[ReportIncome],
    int,
    list[str],
    date,
    date,
    dict[str, Decimal],
    list[CashFlow],
    CashBalances,
    list[str],
]:
    """Parse the workbook and return trades, cash flows, incomes and balances."""
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", message="Workbook contains no default style", category=UserWarning
        )
        workbook = openpyxl.load_workbook(path, data_only=True)
    try:
        period_start, period_end = _parse_period(workbook)
        instruments = _parse_positions(workbook)
        completed_trades = _parse_trades(workbook, instruments)
        (
            cash_flows,
            incomes,
            skipped_promo,
            unknown_operations,
            cash_balances,
        ) = _parse_cash_flows(workbook, instruments)
    finally:
        workbook.close()

    trade_currencies: dict[str, set[str]] = {}
    for trade in completed_trades:
        trade_currencies.setdefault(_instrument_key(trade.instrument), set()).add(
            trade.currency
        )
    opening_trades = _build_opening_trades(instruments, trade_currencies, period_start)
    trades = sorted(
        completed_trades + opening_trades,
        key=lambda trade: (trade.trade_datetime, trade.row),
    )
    seen_numbers: set[str] = set()
    seen_notes: set[str] = set()
    for trade in trades:
        if trade.trade_number in seen_numbers:
            raise ValueError(
                f"duplicate Alfa-Bank trade number {trade.trade_number!r} (row {trade.row})"
            )
        seen_numbers.add(trade.trade_number)
        if trade.note in seen_notes:
            raise ValueError(f"duplicate trade note {trade.note!r} (row {trade.row})")
        seen_notes.add(trade.note)
    if not trades:
        raise ValueError("no trades found in the report")
    mismatches = reconcile_positions(instruments, trades)
    closing_quantities = {
        key: instrument.closing_quantity
        for key, instrument in instruments.items()
    }
    cash_currencies = (
        set(cash_balances.opening)
        | set(cash_balances.closing)
        | {flow.currency for flow in cash_flows}
    )
    for currency in sorted(cash_currencies):
        closing = cash_balances.closing.get(currency)
        if closing is None or currency not in cash_balances.closing:
            closing = cash_balances.opening.get(currency, Decimal("0")) + sum(
                (flow.amount for flow in cash_flows if flow.currency == currency),
                Decimal("0"),
            )
        closing_quantities[_cash_key(currency)] = closing
    return (
        trades,
        incomes,
        skipped_promo,
        mismatches,
        period_start,
        period_end,
        closing_quantities,
        cash_flows,
        cash_balances,
        unknown_operations,
    )


def _income_group_key(income: ReportIncome) -> tuple[str | None, date, str]:
    instrument_key = (
        _instrument_key(income.instrument) if income.instrument is not None else None
    )
    return (
        instrument_key,
        income.payment_date.replace(day=1),
        income.income_type,
    )


def _aggregate_incomes(incomes: list[ReportIncome]) -> list[ReportIncome]:
    """Aggregate payments that would collide on Eign's income uniqueness key."""
    groups: dict[tuple[str | None, date, str], list[ReportIncome]] = {}
    for income in incomes:
        groups.setdefault(_income_group_key(income), []).append(income)

    aggregated: list[ReportIncome] = []
    for items in groups.values():
        currencies = {item.currency for item in items}
        if len(currencies) > 1:
            raise ValueError(
                "multiple currencies for the same income source, month and type: "
                f"{sorted(currencies)}"
            )
        month = items[0].payment_date.replace(day=1)
        comments = list(dict.fromkeys(item.comment for item in items if item.comment))
        aggregated.append(
            ReportIncome(
                row=min(item.row for item in items),
                instrument=items[0].instrument,
                payment_date=month,
                amount=sum((item.amount for item in items), Decimal("0")),
                currency=items[0].currency,
                income_type=items[0].income_type,
                comment=" | ".join(comments),
            )
        )
    aggregated.sort(
        key=lambda income: (
            income.payment_date,
            _instrument_label(income.instrument) if income.instrument else "",
            income.income_type,
            income.row,
        )
    )
    return aggregated


def _income_note(comment: str) -> str:
    note = f"Альфа-Банк, {comment}" if comment.strip() else "Альфа-Банк"
    if len(note) <= 512:
        return note
    return f"{note[:509]}..."


def _income_payload(income: ReportIncome, asset_id: int | None) -> dict[str, Any]:
    return {
        "assetId": asset_id,
        "month": income.payment_date.replace(day=1).isoformat(),
        "incomeType": income.income_type,
        "currency": income.currency,
        "actualAmount": _to_money(income.amount),
        "creditCash": False,
        "note": _income_note(income.comment),
    }


def _resolve_income_asset(
    income: ReportIncome,
    spec_by_key: dict[str, AssetSpec],
    asset_id_by_key: dict[str, int],
) -> tuple[int | None, bool]:
    """Return the asset id for an income and whether its instrument is in the report."""
    if income.instrument is None:
        return None, False
    instrument_key = _instrument_key(income.instrument)
    if instrument_key not in spec_by_key:
        return None, False
    return asset_id_by_key.get(instrument_key), True


def _income_api_key(row: dict[str, Any]) -> tuple[int | None, date, str] | None:
    raw_month = str(row.get("month") or "")[:10]
    try:
        month = date.fromisoformat(raw_month).replace(day=1)
    except ValueError:
        return None
    raw_asset_id = row.get("assetId")
    asset_id = int(raw_asset_id) if raw_asset_id is not None else None
    return asset_id, month, str(row.get("incomeType") or "")


def _metal_code(name: str) -> str:
    normalized = _normalize(name)
    if "серебр" in normalized:
        return "XAG"
    if "платин" in normalized:
        return "XPT"
    if "паллад" in normalized:
        return "XPD"
    return "XAU"


def build_asset_specs(trades: list[ReportTrade]) -> list[AssetSpec]:
    """Build the positions required by the parsed trades."""
    instruments: dict[str, Instrument] = {}
    currencies: dict[str, set[str]] = {}
    for trade in trades:
        key = _instrument_key(trade.instrument)
        instruments.setdefault(key, trade.instrument)
        currencies.setdefault(key, set()).add(trade.currency)

    specs: list[AssetSpec] = []
    for key, instrument in instruments.items():
        if instrument.category not in CATEGORY_TO_ASSET:
            raise ValueError(f"unsupported instrument category {instrument.category!r}")
        instrument_currencies = currencies[key]
        if len(instrument_currencies) != 1:
            raise ValueError(
                f"instrument {_instrument_label(instrument)!r} has multiple trade "
                f"currencies: {sorted(instrument_currencies)}"
            )
        if len(instrument.name) > 255:
            raise ValueError(
                f"instrument name is too long for Eign: {instrument.name!r}"
            )
        asset_class_code, unit, metal_code, metal_form = CATEGORY_TO_ASSET[
            instrument.category
        ]
        if asset_class_code == "METAL":
            metal_code = _metal_code(instrument.name)
        specs.append(
            AssetSpec(
                instrument_key=key,
                name=instrument.name,
                isin=instrument.isin,
                asset_class_code=asset_class_code,
                unit=unit,
                currency=next(iter(instrument_currencies)),
                metal_code=metal_code,
                metal_form=metal_form,
                custodian=DEFAULT_CUSTODIAN,
            )
        )
    return specs


def _find_existing_asset(spec: AssetSpec, assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Find an existing position of the same custodian by type/currency, ISIN or name."""
    same_custodian = [
        asset
        for asset in assets
        if str(asset.get("custodian") or "") == spec.custodian
    ]
    if spec.asset_class_code == "CASH":
        for asset in same_custodian:
            if (
                str(asset.get("assetClassCode") or "") == "CASH"
                and str(asset.get("currency") or "").upper() == spec.currency.upper()
            ):
                return asset
        return None
    if spec.isin:
        for asset in same_custodian:
            if str(asset.get("isin") or "").upper() == spec.isin.upper():
                return asset
    for asset in same_custodian:
        if asset.get("name") == spec.name:
            return asset
    return None


def _existing_prior_net_quantity(
    existing_trades: list[dict[str, Any]],
    asset_id: int,
    before_date: date,
) -> tuple[Decimal, bool]:
    """Return the net quantity of existing trades before a date and whether any exist."""
    net = Decimal("0")
    found = False
    for trade in existing_trades:
        if int(trade.get("assetId") or 0) != asset_id:
            continue
        raw_date = trade.get("tradeDate")
        try:
            trade_date = date.fromisoformat(str(raw_date)[:10])
        except ValueError:
            continue
        if trade_date >= before_date:
            continue
        found = True
        quantity = Decimal(str(trade.get("quantity") or 0))
        if trade.get("tradeType") == "BUY":
            net += quantity
        elif trade.get("tradeType") == "SELL":
            net -= quantity
    return net, found


def _asset_payload(spec: AssetSpec, class_id: int) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "assetClassId": class_id,
        "name": spec.name,
        "unit": spec.unit,
        "currency": spec.currency,
        "custodian": spec.custodian,
    }
    if spec.isin:
        payload["isin"] = spec.isin
    if spec.metal_code:
        payload["metalCode"] = spec.metal_code
    if spec.metal_form:
        payload["metalForm"] = spec.metal_form
    return payload


def _trade_role(trade: ReportTrade) -> str:
    if trade.source == "opening":
        return "OPENING_BALANCE"
    return "TRADE"


def _trade_payload(trade: ReportTrade, asset_id: int) -> dict[str, Any]:
    return {
        "assetId": asset_id,
        "tradeType": trade.trade_type,
        "tradeDate": trade.trade_datetime.date().isoformat(),
        "quantity": _to_money(trade.quantity),
        "price": _to_money(trade.price),
        "fee": _to_money(trade.fee),
        "currency": trade.currency,
        "tradeRole": _trade_role(trade),
        "createCashSettlement": False,
        "note": trade.note,
    }


def _cash_trade_note(flow: CashFlow) -> str:
    base = f"Альфа-Банк, ДС, {flow.trade_date:%d.%m.%Y}, {flow.operation}"
    if flow.comment:
        base = f"{base}: {flow.comment}"
    note = f"{base} [строка {flow.row}]"
    if len(note) <= 512:
        return note
    return f"{note[:509]}..."


def _cash_trade_payload(flow: CashFlow, asset_id: int) -> dict[str, Any]:
    return {
        "assetId": asset_id,
        "tradeType": "BUY" if flow.amount > 0 else "SELL",
        "tradeDate": flow.trade_date.isoformat(),
        "amount": _to_money(abs(flow.amount)),
        "currency": flow.currency,
        "tradeRole": flow.trade_role,
        "note": _cash_trade_note(flow),
    }


def _cash_opening_note(period_start: date, currency: str) -> str:
    return (
        f"Альфа-Банк, входящий остаток денежных средств "
        f"на {period_start:%d.%m.%Y}: {currency}"
    )


def _cash_adjustment_note(
    period_end: date, currency: str, difference: Decimal, *, opening: bool
) -> str:
    kind = "входящего" if opening else "исходящего"
    sign = "+" if difference > 0 else ""
    return (
        f"Альфа-Банк, корректировка {kind} остатка денежных средств "
        f"на {period_end:%d.%m.%Y}: {currency} {sign}{_format_decimal(difference)}"
    )


def run_import(input_path: Path, client: EignClient, *, dry_run: bool) -> int:
    (
        trades,
        raw_incomes,
        skipped_promo,
        mismatches,
        period_start,
        period_end,
        closing_quantities,
        cash_flows,
        cash_balances,
        unknown_operations,
    ) = parse_report(input_path)
    income_groups = _aggregate_incomes(raw_incomes)
    specs = build_asset_specs(trades)
    all_cash_currencies = (
        set(cash_balances.opening)
        | set(cash_balances.closing)
        | {flow.currency for flow in cash_flows}
    )
    cash_currencies = sorted(
        currency
        for currency in all_cash_currencies
        if cash_balances.opening.get(currency, Decimal("0")) != 0
        or cash_balances.closing.get(currency, Decimal("0")) != 0
        or any(flow.currency == currency for flow in cash_flows)
    )
    cash_specs = [
        AssetSpec(
            instrument_key=_cash_key(currency),
            name=_cash_asset_name(currency),
            isin=None,
            asset_class_code="CASH",
            unit=currency,
            currency=currency,
            metal_code=None,
            metal_form=None,
            custodian=DEFAULT_CUSTODIAN,
        )
        for currency in cash_currencies
    ]
    all_specs = specs + cash_specs

    print(f"Report: {input_path}")
    opening_count = sum(1 for trade in trades if trade.source == "opening")
    trade_count = sum(1 for trade in trades if trade.source == "trade")
    buy_count = sum(1 for trade in trades if trade.trade_type == "BUY")
    sell_count = sum(1 for trade in trades if trade.trade_type == "SELL")
    print(
        f"Trades to process: {len(trades)} (completed: {trade_count}, "
        f"opening balance: {opening_count}; BUY: {buy_count}, SELL: {sell_count})"
    )
    print(f"Promotional payments (external deposits): {skipped_promo}")
    print(f"Positions referenced by trades: {len(specs)}")
    print(
        f"Cash accounts: {len(cash_specs)} {cash_currencies}; "
        f"cash movements: {len(cash_flows)}"
    )
    if unknown_operations:
        print(
            f"Unknown cash operations treated as CASH_ADJUSTMENT: "
            f"{len(unknown_operations)}"
        )
        for item in unknown_operations:
            print(f"  {item}")
    print(
        f"Income payments: {len(raw_incomes)}; "
        f"grouped by asset/month/type: {len(income_groups)}"
    )
    if mismatches:
        print("Position closing balance warnings:")
        for mismatch in mismatches:
            print(f"  {mismatch}")

    class_ids = {
        str(item["code"]): int(item["id"])
        for item in client.get_asset_classes()
    }
    assets = client.get_assets()
    assets_before = list(assets)
    existing_trades = client.get_trades()
    existing_trade_notes = {
        str(trade["note"])
        for trade in existing_trades
        if trade.get("note")
    }
    existing_income_keys: set[tuple[int | None, date, str]] = set()
    for row in client.get_incomes():
        key = _income_api_key(row)
        if key is not None:
            existing_income_keys.add(key)
    spec_by_key = {spec.instrument_key: spec for spec in all_specs}

    asset_id_by_key: dict[str, int] = {}
    created_assets = 0
    reused_assets = 0
    planned_assets = 0
    for spec in all_specs:
        class_id = class_ids.get(spec.asset_class_code)
        if class_id is None:
            raise RuntimeError(
                f"asset class {spec.asset_class_code} is not configured in Eign"
            )
        existing = _find_existing_asset(spec, assets)
        if existing is not None:
            asset_id_by_key[spec.instrument_key] = int(existing["id"])
            reused_assets += 1
            print(
                f"  asset exists: {spec.name} (id={existing['id']}, "
                f"{spec.asset_class_code}, {spec.currency}, custodian={spec.custodian})"
            )
            continue
        if dry_run:
            planned_assets += 1
            print(
                f"  [dry-run] would create asset: {spec.name} "
                f"({spec.asset_class_code}, {spec.unit}, {spec.currency}, "
                f"isin={spec.isin}, custodian={spec.custodian})"
            )
            continue
        try:
            created = client.create_asset(_asset_payload(spec, class_id))
        except EignApiError as exc:
            if exc.status == 409:
                assets = client.get_assets()
                existing = _find_existing_asset(spec, assets)
                if existing is None:
                    raise
                asset_id_by_key[spec.instrument_key] = int(existing["id"])
                reused_assets += 1
                continue
            raise
        asset_id_by_key[spec.instrument_key] = int(created["id"])
        created_assets += 1
        print(
            f"  created asset: {spec.name} (id={created['id']}, "
            f"{spec.asset_class_code}, {spec.currency}, custodian={spec.custodian})"
        )

    imported = 0
    already_present = 0
    skipped_openings = 0
    skipped_conflicts: list[tuple[ReportTrade, str]] = []
    for trade in trades:
        if trade.note in existing_trade_notes:
            already_present += 1
            continue
        if trade.source == "opening":
            spec = spec_by_key.get(_instrument_key(trade.instrument))
            existing_asset = (
                _find_existing_asset(spec, assets_before) if spec is not None else None
            )
            if existing_asset is not None:
                asset_id = int(existing_asset["id"])
                prior_quantity, has_prior_history = _existing_prior_net_quantity(
                    existing_trades, asset_id, trade.trade_datetime.date()
                )
                if has_prior_history:
                    if abs(prior_quantity - trade.quantity) <= OPENING_QUANTITY_TOLERANCE:
                        skipped_openings += 1
                        print(
                            f"  opening balance already in portfolio: "
                            f"{existing_asset.get('name')} "
                            f"(qty={_format_decimal(prior_quantity)})"
                        )
                        continue
                    raise RuntimeError(
                        f"opening balance for {_instrument_label(trade.instrument)!r} is "
                        f"{_format_decimal(trade.quantity)}, but Eign holds "
                        f"{_format_decimal(prior_quantity)} before "
                        f"{trade.trade_datetime:%d.%m.%Y}; reconcile the position "
                        f"before importing this report"
                    )
        if dry_run:
            imported += 1
            continue
        instrument_key = _instrument_key(trade.instrument)
        asset_id = asset_id_by_key.get(instrument_key)
        if asset_id is None:
            raise RuntimeError(
                f"asset for {_instrument_label(trade.instrument)!r} "
                f"was not created or found"
            )
        try:
            client.create_trade(_trade_payload(trade, asset_id))
        except EignApiError as exc:
            if exc.status == 409:
                skipped_conflicts.append((trade, exc.detail))
                print(
                    f"  skipped (409): row {trade.row} "
                    f"{trade.trade_datetime:%Y-%m-%d} {trade.trade_type} "
                    f"{_format_decimal(trade.quantity)} {trade.instrument.name}: "
                    f"{exc.detail}"
                )
                continue
            raise RuntimeError(
                f"failed to register trade from row {trade.row} "
                f"({trade.instrument.name}, {trade.trade_datetime:%Y-%m-%d %H:%M:%S}, "
                f"{trade.trade_type}): {exc}"
            ) from exc
        imported += 1
        existing_trade_notes.add(trade.note)

    imported_cash = 0
    already_present_cash = 0
    skipped_cash_openings = 0
    cash_conflicts: list[tuple[CashFlow, str]] = []
    cash_adjustments = 0

    for currency in cash_currencies:
        opening = cash_balances.opening.get(currency, Decimal("0"))
        if opening == 0:
            continue
        if opening < 0:
            raise ValueError(f"negative opening cash balance for {currency}: {opening}")
        note = _cash_opening_note(period_start, currency)
        if note in existing_trade_notes:
            already_present_cash += 1
            continue
        spec = spec_by_key.get(_cash_key(currency))
        existing_asset = (
            _find_existing_asset(spec, assets_before) if spec is not None else None
        )
        if existing_asset is not None:
            prior_balance, has_prior_history = _existing_prior_net_quantity(
                existing_trades, int(existing_asset["id"]), period_start
            )
            if has_prior_history:
                if abs(prior_balance - opening) <= OPENING_QUANTITY_TOLERANCE:
                    skipped_cash_openings += 1
                    print(
                        f"  opening cash balance already in portfolio: "
                        f"{currency} ({_format_decimal(prior_balance)})"
                    )
                    continue
                difference = opening - prior_balance
                print(
                    f"  WARNING: opening cash balance mismatch for {currency}: "
                    f"Eign has {_format_decimal(prior_balance)}, report has "
                    f"{_format_decimal(opening)}; creating CASH_ADJUSTMENT "
                    f"{_format_decimal(difference)}"
                )
                adjustment_note = _cash_adjustment_note(
                    period_start, currency, difference, opening=True
                )
                if adjustment_note not in existing_trade_notes:
                    if dry_run:
                        cash_adjustments += 1
                    else:
                        asset_id = asset_id_by_key[_cash_key(currency)]
                        client.create_trade(
                            {
                                "assetId": asset_id,
                                "tradeType": "BUY" if difference > 0 else "SELL",
                                "tradeDate": period_start.isoformat(),
                                "amount": _to_money(abs(difference)),
                                "currency": currency,
                                "tradeRole": "CASH_ADJUSTMENT",
                                "note": adjustment_note,
                            }
                        )
                        existing_trade_notes.add(adjustment_note)
                        cash_adjustments += 1
                continue
        if dry_run:
            imported_cash += 1
            continue
        asset_id = asset_id_by_key.get(_cash_key(currency))
        if asset_id is None:
            raise RuntimeError(f"cash asset for {currency} was not created or found")
        client.create_trade(
            {
                "assetId": asset_id,
                "tradeType": "BUY",
                "tradeDate": period_start.isoformat(),
                "amount": _to_money(opening),
                "currency": currency,
                "tradeRole": "OPENING_BALANCE",
                "note": note,
            }
        )
        imported_cash += 1
        existing_trade_notes.add(note)

    for flow in sorted(
        cash_flows,
        key=lambda item: (
            item.trade_date,
            0 if item.amount > 0 else 1,
            item.row,
        ),
    ):
        if flow.amount == 0:
            continue
        note = _cash_trade_note(flow)
        if note in existing_trade_notes:
            already_present_cash += 1
            continue
        if dry_run:
            imported_cash += 1
            continue
        asset_id = asset_id_by_key.get(_cash_key(flow.currency))
        if asset_id is None:
            raise RuntimeError(
                f"cash asset for {flow.currency} was not created or found"
            )
        try:
            client.create_trade(_cash_trade_payload(flow, asset_id))
        except EignApiError as exc:
            if exc.status == 409:
                cash_conflicts.append((flow, exc.detail))
                print(
                    f"  skipped cash movement (409): row {flow.row} "
                    f"{flow.trade_date:%Y-%m-%d} {flow.trade_role} "
                    f"{_format_decimal(flow.amount)} {flow.currency}: "
                    f"{exc.detail}"
                )
                continue
            raise RuntimeError(
                f"failed to register cash movement from row {flow.row} "
                f"({flow.operation!r}, {flow.trade_date:%Y-%m-%d}, "
                f"{_format_decimal(flow.amount)} {flow.currency}): {exc}"
            ) from exc
        imported_cash += 1
        existing_trade_notes.add(note)

    for currency in cash_currencies:
        opening = cash_balances.opening.get(currency, Decimal("0"))
        computed_closing = opening + sum(
            (flow.amount for flow in cash_flows if flow.currency == currency),
            Decimal("0"),
        )
        target_closing = cash_balances.closing.get(currency, computed_closing)
        difference = target_closing - computed_closing
        if abs(difference) <= OPENING_QUANTITY_TOLERANCE:
            continue
        print(
            f"  WARNING: closing cash balance mismatch for {currency}: "
            f"calculated {_format_decimal(computed_closing)}, report has "
            f"{_format_decimal(target_closing)}; creating CASH_ADJUSTMENT "
            f"{_format_decimal(difference)}"
        )
        adjustment_note = _cash_adjustment_note(
            period_end, currency, difference, opening=False
        )
        if adjustment_note in existing_trade_notes:
            continue
        if dry_run:
            cash_adjustments += 1
            continue
        asset_id = asset_id_by_key.get(_cash_key(currency))
        if asset_id is None:
            raise RuntimeError(f"cash asset for {currency} was not created or found")
        client.create_trade(
            {
                "assetId": asset_id,
                "tradeType": "BUY" if difference > 0 else "SELL",
                "tradeDate": period_end.isoformat(),
                "amount": _to_money(abs(difference)),
                "currency": currency,
                "tradeRole": "CASH_ADJUSTMENT",
                "note": adjustment_note,
            }
        )
        existing_trade_notes.add(adjustment_note)
        cash_adjustments += 1

    imported_incomes = 0
    already_present_incomes = 0
    portfolio_incomes = 0
    for income in income_groups:
        asset_id, matched_asset = _resolve_income_asset(
            income, spec_by_key, asset_id_by_key
        )
        if matched_asset and asset_id is None and not dry_run:
            assert income.instrument is not None
            raise RuntimeError(
                f"asset for income source {_instrument_label(income.instrument)!r} "
                f"(row {income.row}) was not created or found"
            )
        if not matched_asset:
            portfolio_incomes += 1
            source = (
                _instrument_label(income.instrument)
                if income.instrument
                else income.comment
            )
            print(
                f"  income without matching asset -> portfolio: "
                f"row {income.row} {income.payment_date:%d.%m.%Y} "
                f"{income.income_type} {_format_decimal(income.amount)} "
                f"{income.currency}: {source}"
            )
        income_key = (
            asset_id,
            income.payment_date.replace(day=1),
            income.income_type,
        )
        if (asset_id is not None or not matched_asset) and income_key in existing_income_keys:
            already_present_incomes += 1
            continue
        if dry_run:
            imported_incomes += 1
            continue
        try:
            client.create_income(_income_payload(income, asset_id))
        except EignApiError as exc:
            if exc.status == 409:
                already_present_incomes += 1
                print(
                    f"  income already exists (409): row {income.row} "
                    f"{income.payment_date:%d.%m.%Y} {income.income_type} "
                    f"{_format_decimal(income.amount)} {income.currency}: {exc.detail}"
                )
                continue
            raise RuntimeError(
                f"failed to register income from row {income.row} "
                f"({income.income_type}, {income.payment_date:%d.%m.%Y}, "
                f"{_format_decimal(income.amount)} {income.currency}): {exc}"
            ) from exc
        imported_incomes += 1
        existing_income_keys.add(income_key)

    print()
    if dry_run:
        print("Dry run: no changes were made.")
        print(f"Assets to create: {planned_assets}; existing assets: {reused_assets}")
        print(
            f"Trades to import: {imported}; already present: {already_present}; "
            f"opening balances matched: {skipped_openings}"
        )
        print(
            f"Cash movements to import: {imported_cash}; "
            f"already present: {already_present_cash}; "
            f"opening balances matched: {skipped_cash_openings}; "
            f"adjustments: {cash_adjustments}"
        )
        print(
            f"Incomes to import: {imported_incomes}; "
            f"already present: {already_present_incomes}; "
            f"portfolio fallback: {portfolio_incomes}"
        )
        return 0

    backfill: dict[str, Any] | None = None
    backfill_failed = False
    positions_payload = [
        {
            "assetId": int(asset_id_by_key[key]),
            "closingQuantity": _to_money(closing),
        }
        for key, closing in closing_quantities.items()
        if key in asset_id_by_key
    ]
    if positions_payload:
        try:
            backfill = client.backfill_valuations(
                period_start, period_end, positions_payload
            )
        except (EignApiError, RuntimeError) as exc:
            backfill_failed = True
            print(f"Valuation backfill failed: {exc}")

    print(f"Created assets: {created_assets}; existing assets reused: {reused_assets}")
    print(
        f"Imported trades: {imported}; already present: {already_present}; "
        f"opening balances matched: {skipped_openings}; "
        f"skipped with 409: {len(skipped_conflicts)}"
    )
    print(
        f"Imported cash movements: {imported_cash}; "
        f"already present: {already_present_cash}; "
        f"opening balances matched: {skipped_cash_openings}; "
        f"adjustments: {cash_adjustments}; "
        f"skipped with 409: {len(cash_conflicts)}"
    )
    print(
        f"Imported incomes: {imported_incomes}; "
        f"already present: {already_present_incomes}; "
        f"portfolio fallback: {portfolio_incomes}"
    )
    if backfill is not None:
        print(
            f"Valuation backfill: snapshots={len(backfill.get('snapshots', []))} "
            f"(created={backfill.get('created', 0)}, "
            f"updated={backfill.get('updated', 0)}, "
            f"replaced={backfill.get('replaced', 0)}); "
            f"prices={backfill.get('pricesStored', 0)}; "
            f"rates={backfill.get('ratesStored', 0)}; "
            f"skipped assets={len(backfill.get('skippedAssets', []))}; "
            f"skipped months={len(backfill.get('skippedMonths', []))}"
        )
        for item in backfill.get("skippedAssets", []):
            print(
                f"  backfill skipped asset: {item.get('name')} "
                f"{item.get('isin') or ''} ({item.get('reason')})"
            )
    if skipped_conflicts:
        print("Skipped trades (sell exceeds the held quantity):")
        for trade, detail in skipped_conflicts:
            print(
                f"  row {trade.row} {trade.trade_datetime:%Y-%m-%d %H:%M:%S} "
                f"{trade.trade_type} {_format_decimal(trade.quantity)} "
                f"{_instrument_label(trade.instrument)}: {detail}"
            )
    return 1 if backfill_failed else 0


def _resolve_auth(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> tuple[str | None, ssl.SSLContext | None]:
    """Resolve CLI authentication into dev headers or a client TLS context."""
    has_key = args.key is not None
    has_cert = args.cert is not None
    has_pfx = args.pfx is not None
    if has_pfx and (has_key or has_cert):
        parser.error("--pfx cannot be combined with --key or --cert")
    if has_key != has_cert:
        parser.error("--key and --cert must be specified together")
    if args.dev_login is not None and (has_pfx or has_key):
        parser.error("--dev-login cannot be combined with certificate authentication")
    if has_pfx:
        if not args.pfx.exists():
            parser.error(f"PFX file not found: {args.pfx}")
        try:
            return None, _ssl_context_from_pfx(args.pfx)
        except RuntimeError as exc:
            parser.error(str(exc))
    if has_key:
        for option, path in (("--key", args.key), ("--cert", args.cert)):
            if not path.exists():
                parser.error(f"{option} file not found: {path}")
        try:
            return None, _ssl_context_from_files(args.cert, args.key)
        except RuntimeError as exc:
            parser.error(str(exc))
    dev_login = (
        args.dev_login
        or os.getenv("EIGN_DEV_LOGIN")
        or os.getenv("EIGN_CLIENT_CN")
        or DEFAULT_LOGIN
    )
    return dev_login, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Import Alfa-Bank broker report trades and incomes into Eign via the HTTP API. "
            "Completed securities trades, opening balances, dividends and ZPIF payouts are "
            "imported; promotional payments and duplicate rows are skipped."
        ),
        epilog=(
            "Examples:\n"
            "  python import_alpha_broker_report.py --input ..\\alpha-2025.xlsx --dry-run\n"
            "  python import_alpha_broker_report.py --input ..\\alpha-2025.xlsx"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="path to the Alfa-Bank Excel report (required)",
    )
    parser.add_argument(
        "--api-url",
        default=os.getenv("EIGN_API_URL") or DEFAULT_API_URL,
        help="Eign API base URL (default: EIGN_API_URL or http://127.0.0.1:8080)",
    )
    parser.add_argument(
        "--dev-login",
        default=None,
        help=(
            "development-only X-Client-CN identity passed to the API without mTLS "
            "(default: EIGN_DEV_LOGIN or EIGN_CLIENT_CN or admin when no certificate "
            "authentication is configured)"
        ),
    )
    parser.add_argument(
        "--key",
        type=Path,
        help="client private key (PEM) for mTLS; must be used together with --cert",
    )
    parser.add_argument(
        "--cert",
        type=Path,
        help="client certificate (PEM) for mTLS; must be used together with --key",
    )
    parser.add_argument(
        "--pfx",
        type=Path,
        help=(
            "PKCS#12/PFX container with the client certificate and private key; "
            "password is read from EIGN_PFX_PASSWORD or prompted interactively"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="parse the report and show planned changes without modifying Eign",
    )
    args = parser.parse_args(argv)
    if not args.input.exists():
        parser.error(f"input file not found: {args.input}")

    dev_login, ssl_context = _resolve_auth(args, parser)
    client = EignClient(args.api_url, dev_login, ssl_context=ssl_context)
    return run_import(args.input, client, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())

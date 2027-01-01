"""Import trades and incomes from a VTB broker Excel report into Eign via the HTTP API.

The script reads securities trades and gold trades (``GLDRUB_TOM``) from the
report, restores opening balances as BUY trades dated at the report period
start, adds securities redemptions, non-trade transfers and conversions as
SELL/BUY trades, creates the missing positions (assets) and registers every trade with
``POST /trades``. All cash movements from ``Движение денежных средств`` are
imported as CASH trades per currency (``RUB``, ``USD``, ``CNY``, ``BYN``, etc.;
``GLD`` stays part of the gold position): deposits/withdrawals are external
flows, trade settlements, fees, taxes, conversions and transfers are internal.
Informational special-REPO rows that do not move cash are skipped. Dividends,
coupon income and ZPIF unit income are registered with ``POST /income``
(``creditCash=false``) and separate INCOME_SETTLEMENT cash rows; multiple
payments for the same asset, month and income type are aggregated into one
income row. Opening cash balances and closing balances are reconciled; a
discrepancy creates a CASH_ADJUSTMENT with a warning. An opening balance is
skipped when prior Eign history already produces the same position/cash balance
before the report period start, so consecutive yearly reports can be layered
without double counting. The script is idempotent: a trade is identified by
its note (the VTB trade number, opening balance/redemption/transfer marker, or
a stable cash-flow note), and incomes are skipped when Eign already has a row
for the same position, month and type. Sells rejected by the API with ``409``
(more units sold than held) are skipped with a warning and reported at the end.

Usage (from the ``eign`` directory):

    python import_vtb_broker_report.py --input 2025.xlsx --dry-run
    python import_vtb_broker_report.py --input 2025.xlsx
    python import_vtb_broker_report.py --help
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
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, cast

import openpyxl

# 127.0.0.1 avoids the ~2 s Windows fallback when `localhost` resolves to ::1
# first while the API listens only on IPv4.
DEFAULT_API_URL = "http://127.0.0.1:8080"
DEFAULT_LOGIN = "admin"
DEFAULT_CUSTODIAN = "ВТБ"

MONEY_QUANTUM = Decimal("0.00000001")
OPENING_QUANTITY_TOLERANCE = Decimal("0.000001")
ISIN_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")

BALANCE_TITLE = "Отчёт об остатках ценных бумаг"
CASH_BALANCE_TITLE = "Отчёт об остатках денежных средств"
CASHFLOW_TITLE = "Движение денежных средств"
MOVEMENT_TITLE = "Движение ценных бумаг"
SECURITIES_TITLES = (
    "Заключенные в отчетном периоде сделки с ценными бумагами",
    "Завершенные в отчетном периоде сделки с ценными бумагами (обязательства прекращены)",
)
FX_TITLES = (
    "Заключенные в отчетном периоде сделки с иностранной валютой",
    "Завершенные в отчетном периоде сделки с иностранной валютой (обязательства прекращены)",
)

PERIOD_PATTERN = re.compile(
    r"за\s+период\s+с\s+(\d{2}\.\d{2}\.\d{4})\s+по\s+(\d{2}\.\d{2}\.\d{4})"
)
RATE_START_PATTERN = re.compile(
    r"курс\s+([a-z]{3})\s+на\s+начальную\s+дату\s+отчета\s+([0-9][0-9.,]*)"
)
RATE_END_PATTERN = re.compile(
    r"курс\s+([a-z]{3})\s+на\s+конечную\s+дату\s+отчета\s+([0-9][0-9.,]*)"
)

BALANCE_HEADERS = {
    "instrument": "Наименование ценной бумаги, № гос. регистрации, ISIN",
    "currency": "Валюта цены (номинала для облигаций)",
    "opening": "Входящий остаток (шт)",
    "closing": "Исходящий остаток (шт)",
    "price": "Цена (% для облигаций)",
    "nominal": "Номинал",
}
CASH_BALANCE_HEADERS = {
    "currency": "Валюта",
    "incoming": "Входящий остаток денежных средств",
}
CASHFLOW_HEADERS = {
    "date": "Дата",
    "amount": "Сумма",
    "currency": "Валюта",
    "operation": "Тип операции",
    "comment": "Комментарий",
}
MOVEMENT_HEADERS = {
    "instrument": "Наименование ценной бумаги, № гос. регистрации, ISIN",
    "date": "Дата операции",
    "quantity": "Количество (шт.)",
    "operation": "Тип операции",
    "comment": "Комментарий",
}
SECURITIES_HEADERS = {
    "instrument": "Наименование ценной бумаги, № гос. регистрации, ISIN",
    "datetime": "Дата и время заключения сделки",
    "side": "Вид сделки",
    "quantity": "Количество (шт.)",
    "price_currency": "Валюта цены (номинала для облигаций)",
    "price": "Цена (% для облигаций)",
    "currency": "Валюта расчётов",
    "total": "Сумма сделки в валюте расчётов (с учётом НКД для облигаций)",
    "fee_settle": "Комиссия Банка за расчёт по сделке",
    "fee_conclude": "Комиссия Банка за заключение сделки",
    "trade_no": "№ сделки",
}
FX_HEADERS = {
    "instrument": "Финансовый инструмент",
    "datetime": "Дата и время заключения сделки",
    "side": "Вид сделки",
    "quantity": "Количество (шт.)",
    "price": "Цена",
    "currency": "Валюта расчетов",
    "fee_settle": "Комиссия Банка за расчет по сделке",
    "fee_conclude": "Комиссия Банка за заключение сделки",
    "trade_no": "№ сделки",
}

CATEGORY_NAMES = {"акция", "облигация", "еврооблигация", "пай", "депозитарная расписка"}
BOND_CATEGORIES = {"облигация", "еврооблигация"}

# Report balance category -> (Eign asset class code, Eign unit, metal code, metal form).
CATEGORY_TO_ASSET: dict[str, tuple[str, str, str | None, str | None]] = {
    "акция": ("EQUITY", "share", None, None),
    "депозитарная расписка": ("EQUITY", "share", None, None),
    "облигация": ("BOND", "bond", None, None),
    "еврооблигация": ("BOND", "bond", None, None),
    "пай": ("REIT", "unit", None, None),
    "gldrub_tom": ("METAL", "g", "XAU", "PAPER"),
}

GOLD_INSTRUMENT_KEY = "gldrub_tom"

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

    full_name: str
    name: str
    isin: str | None
    category: str
    currency: str | None
    nominal: Decimal | None
    opening_quantity: Decimal = Decimal("0")
    closing_quantity: Decimal = Decimal("0")
    price: Decimal | None = None
    row: int = 0


GOLD_INSTRUMENT = Instrument(
    full_name="GLDRUB_TOM",
    name="Золото",
    isin=None,
    category=GOLD_INSTRUMENT_KEY,
    currency="RUB",
    nominal=None,
)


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
class Redemption:
    """Securities redemption parsed from the securities movement section."""

    row: int
    instrument: Instrument
    redemption_date: date
    quantity: Decimal
    total_amount: Decimal
    currency: str


@dataclass(frozen=True)
class SecuritiesTransfer:
    """Non-trade securities movement (transfer in/out of the depository)."""

    row: int
    instrument: Instrument
    transfer_date: date
    quantity: Decimal
    trade_type: str


@dataclass(frozen=True)
class SecuritiesConversion:
    """Securities conversion movement (corporate action) for a held position."""

    row: int
    instrument: Instrument
    conversion_date: date
    quantity: Decimal
    trade_type: str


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
    """A single signed cash movement from the broker cash flow section."""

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
    ticker: str | None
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


def _convert_price(
    amount: Decimal,
    from_currency: str,
    to_currency: str,
    rates_end: dict[str, Decimal],
) -> Decimal:
    """Convert an amount between currencies using the report end rates to RUB."""
    if from_currency == to_currency:
        return amount

    def rub_rate(currency: str) -> Decimal:
        if currency == "RUB":
            return Decimal(1)
        rate = rates_end.get(currency)
        if rate is None or rate <= 0:
            raise ValueError(f"report has no end-of-period rate for {currency}")
        return rate

    return amount * rub_rate(from_currency) / rub_rate(to_currency)


def _parse_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value or "").strip()
    if not text:
        raise ValueError("missing trade datetime")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
    raise ValueError(f"unsupported trade datetime: {text!r}")


def _normalize_currency(value: object) -> str:
    code = str(value or "").strip().upper()
    if code == "RUR":
        code = "RUB"
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise ValueError(f"unsupported currency: {value!r}")
    return code


def _parse_side(value: object, row: int) -> str:
    side = _normalize(value)
    if side == "покупка":
        return "BUY"
    if side == "продажа":
        return "SELL"
    raise ValueError(f"unknown trade side {value!r} in row {row}")


def _find_section(ws: Any, titles: tuple[str, ...]) -> int:
    wanted = {_normalize(title) for title in titles}
    for row in range(1, ws.max_row + 1):
        for col in range(1, min(ws.max_column, 4) + 1):
            if _normalize(ws.cell(row, col).value) in wanted:
                return row
    raise ValueError(f"report section not found: {titles[0]!r}")


def _find_header_row(ws: Any, title_row: int) -> int:
    for row in range(title_row + 1, min(ws.max_row, title_row + 10) + 1):
        filled = sum(
            1
            for col in range(1, ws.max_column + 1)
            if ws.cell(row, col).value not in (None, "")
        )
        if filled >= 3:
            return row
    raise ValueError(f"header row not found after row {title_row}")


def _read_header_columns(ws: Any, header_row: int, expected: dict[str, str]) -> dict[str, int]:
    normalized_cells = [
        (col, _normalize(ws.cell(header_row, col).value))
        for col in range(1, ws.max_column + 1)
        if _normalize(ws.cell(header_row, col).value)
    ]
    columns: dict[str, int] = {}
    for key, header in expected.items():
        wanted = _normalize(header)
        matches = [col for col, text in normalized_cells if text == wanted]
        if not matches:
            raise ValueError(f"column {header!r} not found in header row {header_row}")
        columns[key] = matches[0]
    return columns


def _parse_period(ws: Any) -> tuple[date, date]:
    for row in range(1, min(ws.max_row, 10) + 1):
        for col in range(1, ws.max_column + 1):
            raw = ws.cell(row, col).value
            if not isinstance(raw, str) or "за период" not in raw.lower():
                continue
            match = PERIOD_PATTERN.search(_normalize(raw))
            if match:
                return (
                    datetime.strptime(match.group(1), "%d.%m.%Y").date(),
                    datetime.strptime(match.group(2), "%d.%m.%Y").date(),
                )
    raise ValueError("report period is not found in the workbook title")


def _parse_rates(ws: Any) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Parse start/end currency rates to RUB from the report header."""
    rates_start: dict[str, Decimal] = {}
    rates_end: dict[str, Decimal] = {}
    for row in range(1, min(ws.max_row, 40) + 1):
        for col in range(1, ws.max_column + 1):
            raw = ws.cell(row, col).value
            if not isinstance(raw, str) or "курс" not in raw.lower():
                continue
            text = _normalize(raw)
            for match in RATE_START_PATTERN.finditer(text):
                code = _normalize_currency(match.group(1).upper())
                rates_start[code] = _parse_decimal_text(match.group(2))
            for match in RATE_END_PATTERN.finditer(text):
                code = _normalize_currency(match.group(1).upper())
                rates_end[code] = _parse_decimal_text(match.group(2))
    return rates_start, rates_end


def _parse_cash_balances(ws: Any) -> CashBalances:
    """Return incoming and outgoing cash balances by currency."""
    title_row = _find_section(ws, (CASH_BALANCE_TITLE,))
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, CASH_BALANCE_HEADERS)

    total_row: int | None = None
    total_cols: list[int] = []
    for row in range(header_row + 1, min(ws.max_row, header_row + 5) + 1):
        hits = [
            col
            for col in range(1, ws.max_column + 1)
            if _normalize(ws.cell(row, col).value) == "итого"
        ]
        if hits:
            total_row = row
            total_cols = sorted(hits)
            break
    if total_row is None or not total_cols:
        raise ValueError("cannot find the cash balance total columns")
    incoming_col = total_cols[0]
    closing_col = total_cols[-1] if len(total_cols) > 1 else incoming_col

    opening: dict[str, Decimal] = {}
    closing: dict[str, Decimal] = {}
    for row in range(total_row + 1, ws.max_row + 1):
        raw_currency = ws.cell(row, columns["currency"]).value
        code = str(raw_currency or "").strip().upper()
        if not code:
            break
        if _normalize(code).startswith("сумма денежных средств"):
            break
        if code == "RUR":
            code = "RUB"
        if not re.fullmatch(r"[A-Z]{3}", code):
            continue
        opening[code] = _to_decimal(
            ws.cell(row, incoming_col).value, default=Decimal("0")
        )
        closing[code] = _to_decimal(
            ws.cell(row, closing_col).value, default=Decimal("0")
        )
    return CashBalances(opening=opening, closing=closing)


def _parse_cash_redemptions(ws: Any) -> list[tuple[date, Decimal, str, str]]:
    title_row = _find_section(ws, (CASHFLOW_TITLE,))
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, CASHFLOW_HEADERS)
    stop_row = _find_section(ws, (BALANCE_TITLE,))

    redemptions: list[tuple[date, Decimal, str, str]] = []
    for row in range(header_row + 1, stop_row):
        operation = ws.cell(row, columns["operation"]).value
        if operation is None or "погашение ценных бумаг" not in _normalize(operation):
            continue
        op_date = _parse_datetime(ws.cell(row, columns["date"]).value).date()
        amount = _to_decimal(ws.cell(row, columns["amount"]).value)
        currency = _normalize_currency(ws.cell(row, columns["currency"]).value)
        comment = str(ws.cell(row, columns["comment"]).value or "").strip()
        redemptions.append((op_date, amount, currency, comment))
    return redemptions


def _instrument_registration_number(full_name: str) -> str | None:
    """Return the state registration number from a report instrument name."""
    parts = [part.strip() for part in full_name.split(",") if part.strip()]
    if len(parts) >= 3:
        registration = parts[-2].strip("_ ")
        return registration or None
    if len(parts) == 2:
        candidate = parts[-1].strip("_ ")
        if candidate and not ISIN_PATTERN.match(candidate.upper()):
            return candidate
    return None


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
    """Match an income payment comment to an instrument by registration or name."""
    text = _normalize(comment)
    if not text:
        return None

    exact: list[tuple[int, int, Instrument]] = []
    prefixed: list[tuple[int, int, Instrument]] = []
    for instrument in instruments.values():
        registration = _instrument_registration_number(instrument.full_name)
        if not registration:
            continue
        normalized_registration = _normalize(registration).strip("_ ")
        if not normalized_registration:
            continue
        exact_pattern = (
            rf"(?<![\w-]){re.escape(normalized_registration)}(?![\w-])"
        )
        exact_match = re.search(exact_pattern, text)
        if exact_match is not None:
            exact.append((len(normalized_registration), exact_match.start(), instrument))
            continue
        temporary_pattern = (
            rf"(?<![\w-]){re.escape(normalized_registration)}-[\w-]+"
        )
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


def _classify_income_operation(operation: object, comment: object) -> str | None:
    """Return the Eign income type for a cash flow operation, if it is income."""
    op = _normalize(operation)
    comment_normalized = _normalize(comment)
    if op.startswith("дивиденды"):
        return "dividend"
    if "купонный доход" in op:
        return "coupon"
    if "доход по паям" in op or "доход по паям" in comment_normalized:
        return "dividend"
    return None


def _is_informational_cash_row(comment: str) -> bool:
    """REPO rate difference rows are informational and do not move cash."""
    text = _normalize(comment)
    return "разница между суммами по специальным сделкам репо" in text


def _parse_cash_flow_role(
    operation: str,
    comment: str,
    *,
    amount: Decimal,
    income_type: str | None,
) -> str:
    """Classify a VTB cash flow operation into an Eign trade role."""
    if income_type is not None:
        return "INCOME_SETTLEMENT"
    op = _normalize(operation)
    text = f"{op} {_normalize(comment)}"
    if op.startswith("зачисление денежных средств"):
        return "DEPOSIT" if amount > 0 else "WITHDRAWAL"
    if op.startswith("списание денежных средств"):
        return "WITHDRAWAL" if amount < 0 else "DEPOSIT"
    if op.startswith("вознаграждение брокера"):
        return "CASH_FEE"
    if "ндфл" in text:
        return "CASH_TAX"
    if "сальдо расчетов по сделкам с ценными бумагами" in op:
        return "TRADE_SETTLEMENT"
    if "сальдо расчетов по сделкам с иностранной валютой" in op:
        return "CASH_CONVERSION"
    if "погашение ценных бумаг" in op:
        return "TRADE_SETTLEMENT"
    if "перевод денежных средств" in op:
        return "CASH_TRANSFER"
    if "вариационная маржа" in op or "иные неторговые операции" in op:
        return "CASH_ADJUSTMENT"
    return "CASH_ADJUSTMENT"


def _parse_cash_flows(
    ws: Any, instruments: dict[str, Instrument]
) -> tuple[list[CashFlow], list[ReportIncome], int, list[str]]:
    """Parse all cash movements and income rows from the cash flow section."""
    title_row = _find_section(ws, (CASHFLOW_TITLE,))
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, CASHFLOW_HEADERS)
    stop_row = _find_section(ws, (BALANCE_TITLE,))

    cash_flows: list[CashFlow] = []
    incomes: list[ReportIncome] = []
    skipped_informational = 0
    unknown_operations: list[str] = []
    for row in range(header_row + 1, stop_row):
        raw_date = ws.cell(row, columns["date"]).value
        raw_amount = ws.cell(row, columns["amount"]).value
        raw_currency = ws.cell(row, columns["currency"]).value
        raw_operation = ws.cell(row, columns["operation"]).value
        if raw_date in (None, "") or raw_amount in (None, "") or raw_operation is None:
            continue
        try:
            payment_date = _parse_datetime(raw_date).date()
            amount = _to_decimal(raw_amount)
            currency = _normalize_currency(raw_currency)
        except ValueError:
            continue
        operation = " ".join(str(raw_operation).split())
        comment_raw = str(ws.cell(row, columns["comment"]).value or "")
        comment = " ".join(comment_raw.split())
        if _is_informational_cash_row(comment):
            skipped_informational += 1
            continue
        if currency == "GLD":
            continue
        if amount == 0:
            continue
        income_type = _classify_income_operation(operation, comment)
        trade_role = _parse_cash_flow_role(
            operation,
            comment,
            amount=amount,
            income_type=income_type,
        )
        normalized_op = _normalize(operation)
        if trade_role == "CASH_ADJUSTMENT" and not (
            "вариационная маржа" in normalized_op
            or "иные неторговые операции" in normalized_op
        ):
            unknown_operations.append(f"row {row}: {operation!r} ({comment!r})")
        cash_flows.append(
            CashFlow(
                row=row,
                trade_date=payment_date,
                amount=amount,
                currency=currency,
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
                    payment_date=payment_date,
                    amount=amount,
                    currency=currency,
                    income_type=income_type,
                    comment=comment or operation,
                )
            )
    return cash_flows, incomes, skipped_informational, unknown_operations


def _income_group_key(
    income: ReportIncome,
) -> tuple[str | None, date, str]:
    instrument_key = (
        _normalize(income.instrument.full_name) if income.instrument else None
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
            income.instrument.full_name if income.instrument else "",
            income.income_type,
            income.row,
        )
    )
    return aggregated


def _income_note(comment: str) -> str:
    note = f"ВТБ, {comment}" if comment.strip() else "ВТБ"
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
    instrument_key = _normalize(income.instrument.full_name)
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


def _comment_matches_instrument(comment: str, full_name: str) -> bool:
    normalized_comment = _normalize(comment)
    for part in full_name.split(","):
        normalized_part = _normalize(part)
        if len(normalized_part) >= 3 and normalized_part in normalized_comment:
            return True
    return False


def _split_instrument_name(full_name: str, row: int) -> tuple[str, str | None]:
    parts = [part.strip() for part in full_name.split(",") if part.strip()]
    if not parts:
        raise ValueError(f"empty instrument name in row {row}")
    name = parts[0]
    isin: str | None = None
    if len(parts) > 1:
        candidate = parts[-1].upper()
        if ISIN_PATTERN.match(candidate):
            isin = candidate
    return name, isin


def _infer_missing_instrument(full_name: str, row: int) -> Instrument:
    """Build an instrument that is absent from the balances section.

    The balances report omits positions that were opened and closed within the
    year, so their class has to be inferred from the registration number and
    the name; anything unidentified is treated as shares.
    """
    name, isin = _split_instrument_name(full_name, row)
    parts = [part.strip() for part in full_name.split(",") if part.strip()]
    registration_number = parts[-2].lower() if len(parts) >= 3 else ""
    normalized = _normalize(full_name)
    if registration_number.startswith("4b"):
        category = "облигация"
    elif any(marker in normalized for marker in ("etf", "зпиф", "парус", "сбл")):
        category = "пай"
    else:
        category = "акция"
    return Instrument(
        full_name=full_name,
        name=name,
        isin=isin,
        category=category,
        currency=None,
        nominal=None,
        row=row,
    )


def _parse_redemptions(ws: Any, instruments: dict[str, Instrument]) -> list[Redemption]:
    """Parse securities redemptions from the securities movement section."""
    cash_redemptions = _parse_cash_redemptions(ws)
    title_row = _find_section(ws, (MOVEMENT_TITLE,))
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, MOVEMENT_HEADERS)
    stop_row = _find_section(ws, SECURITIES_TITLES)

    redemptions: list[Redemption] = []
    for row in range(header_row + 1, stop_row):
        operation = ws.cell(row, columns["operation"]).value
        if operation is None or not _normalize(operation).startswith("погашение"):
            continue
        raw_instrument = ws.cell(row, columns["instrument"]).value
        full_name = str(raw_instrument or "").strip()
        if not full_name:
            continue
        instrument = instruments.get(_normalize(full_name))
        if instrument is None:
            instrument = _infer_missing_instrument(full_name, row)
            instruments[_normalize(full_name)] = instrument

        redemption_date = _parse_datetime(ws.cell(row, columns["date"]).value).date()
        quantity = abs(_to_decimal(ws.cell(row, columns["quantity"]).value))
        if quantity <= 0:
            raise ValueError(f"non-positive redemption quantity in row {row}")
        candidates = [
            item
            for item in cash_redemptions
            if item[0] == redemption_date
            and _comment_matches_instrument(item[3], full_name)
        ]
        if not candidates:
            candidates = [
                item for item in cash_redemptions if item[0] == redemption_date
            ]
        if len(candidates) != 1:
            raise ValueError(
                f"cannot match cash flow redemption for {full_name!r} on "
                f"{redemption_date:%d.%m.%Y} (candidates: {len(candidates)})"
            )
        _, total_amount, currency, _ = candidates[0]
        redemptions.append(
            Redemption(
                row=row,
                instrument=instrument,
                redemption_date=redemption_date,
                quantity=quantity,
                total_amount=total_amount,
                currency=currency,
            )
        )
    return redemptions


def _parse_transfers(ws: Any, instruments: dict[str, Instrument]) -> list[SecuritiesTransfer]:
    """Parse non-trade securities transfers (write-off / receipt) from movements."""
    title_row = _find_section(ws, (MOVEMENT_TITLE,))
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, MOVEMENT_HEADERS)
    stop_row = _find_section(ws, SECURITIES_TITLES)

    transfers: list[SecuritiesTransfer] = []
    for row in range(header_row + 1, stop_row):
        operation = ws.cell(row, columns["operation"]).value
        if operation is None:
            continue
        normalized_operation = _normalize(operation)
        if normalized_operation.startswith("списание"):
            trade_type = "SELL"
        elif normalized_operation.startswith("зачисление"):
            trade_type = "BUY"
        else:
            continue
        raw_instrument = ws.cell(row, columns["instrument"]).value
        full_name = str(raw_instrument or "").strip()
        if not full_name:
            continue
        instrument = instruments.get(_normalize(full_name))
        if instrument is None:
            instrument = _infer_missing_instrument(full_name, row)
            instruments[_normalize(full_name)] = instrument
        transfer_date = _parse_datetime(ws.cell(row, columns["date"]).value).date()
        quantity = abs(_to_decimal(ws.cell(row, columns["quantity"]).value))
        if quantity <= 0:
            raise ValueError(f"non-positive transfer quantity in row {row}")
        transfers.append(
            SecuritiesTransfer(
                row=row,
                instrument=instrument,
                transfer_date=transfer_date,
                quantity=quantity,
                trade_type=trade_type,
            )
        )
    return transfers


def _parse_conversions(
    ws: Any,
    instruments: dict[str, Instrument],
    balance_keys: frozenset[str],
) -> list[SecuritiesConversion]:
    """Parse securities conversions for instruments present in the balances."""
    title_row = _find_section(ws, (MOVEMENT_TITLE,))
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, MOVEMENT_HEADERS)
    stop_row = _find_section(ws, SECURITIES_TITLES)

    conversions: list[SecuritiesConversion] = []
    for row in range(header_row + 1, stop_row):
        operation = ws.cell(row, columns["operation"]).value
        if operation is None or not _normalize(operation).startswith("конвертация"):
            continue
        raw_instrument = ws.cell(row, columns["instrument"]).value
        full_name = str(raw_instrument or "").strip()
        if not full_name:
            continue
        key = _normalize(full_name)
        if key not in balance_keys:
            # Temporary tickers absent from the balances (net zero) are skipped.
            continue
        instrument = instruments.get(key)
        if instrument is None:
            instrument = _infer_missing_instrument(full_name, row)
            instruments[key] = instrument
        raw_quantity = _to_decimal(ws.cell(row, columns["quantity"]).value)
        if raw_quantity == 0:
            continue
        conversion_date = _parse_datetime(ws.cell(row, columns["date"]).value).date()
        conversions.append(
            SecuritiesConversion(
                row=row,
                instrument=instrument,
                conversion_date=conversion_date,
                quantity=abs(raw_quantity),
                trade_type="BUY" if raw_quantity > 0 else "SELL",
            )
        )
    return conversions


def _parse_instruments(ws: Any) -> dict[str, Instrument]:
    title_row = _find_section(ws, (BALANCE_TITLE,))
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, BALANCE_HEADERS)

    instruments: dict[str, Instrument] = {}
    category: str | None = None
    for row in range(header_row + 1, ws.max_row + 1):
        raw_name = ws.cell(row, columns["instrument"]).value
        full_name = str(raw_name).strip() if raw_name is not None else ""
        normalized = _normalize(full_name)
        if not full_name:
            break
        if normalized in CATEGORY_NAMES:
            category = normalized
            continue
        if normalized.startswith("итого"):
            break
        if category is None:
            continue

        name, isin = _split_instrument_name(full_name, row)
        raw_currency = ws.cell(row, columns["currency"]).value
        currency = (
            _normalize_currency(raw_currency)
            if raw_currency not in (None, "")
            else None
        )
        raw_nominal = ws.cell(row, columns["nominal"]).value
        nominal = (
            _to_decimal(raw_nominal) if raw_nominal not in (None, "") else None
        )
        raw_price = ws.cell(row, columns["price"]).value
        price = (
            _to_decimal(raw_price) if raw_price not in (None, "") else None
        )
        instruments[normalized] = Instrument(
            full_name=full_name,
            name=name,
            isin=isin,
            category=category,
            currency=currency,
            nominal=nominal,
            opening_quantity=_to_decimal(
                ws.cell(row, columns["opening"]).value, default=Decimal("0")
            ),
            closing_quantity=_to_decimal(
                ws.cell(row, columns["closing"]).value, default=Decimal("0")
            ),
            price=price,
            row=row,
        )
    if not instruments:
        raise ValueError("no instruments found in the securities balances section")
    return instruments


def _parse_securities_trades(ws: Any, instruments: dict[str, Instrument]) -> list[ReportTrade]:
    title_row = _find_section(ws, SECURITIES_TITLES)
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, SECURITIES_HEADERS)

    trades: list[ReportTrade] = []
    for row in range(header_row + 1, ws.max_row + 1):
        raw_name = ws.cell(row, columns["instrument"]).value
        full_name = str(raw_name).strip() if raw_name is not None else ""
        if not full_name:
            break
        instrument = instruments.get(_normalize(full_name))
        if instrument is None:
            instrument = _infer_missing_instrument(full_name, row)
            instruments[_normalize(full_name)] = instrument

        trade_datetime = _parse_datetime(ws.cell(row, columns["datetime"]).value)
        trade_type = _parse_side(ws.cell(row, columns["side"]).value, row)
        quantity = _to_decimal(ws.cell(row, columns["quantity"]).value)
        if quantity <= 0:
            raise ValueError(f"non-positive quantity {quantity} in row {row}")

        if instrument.category in BOND_CATEGORIES:
            # Bond prices in the report are percentages of the face value and
            # the trade amount includes accrued coupon income (НКД).
            total = _to_decimal(ws.cell(row, columns["total"]).value)
            price = total / quantity
        else:
            price = _to_decimal(ws.cell(row, columns["price"]).value)
        if price < 0:
            raise ValueError(f"negative price {price} in row {row}")

        currency = _normalize_currency(ws.cell(row, columns["currency"]).value)
        raw_price_currency = ws.cell(row, columns["price_currency"]).value
        price_currency = (
            _normalize_currency(raw_price_currency)
            if raw_price_currency not in (None, "")
            else currency
        )
        if price_currency != currency:
            raise ValueError(
                f"price currency {price_currency} differs from settlement currency "
                f"{currency} in row {row}"
            )

        fee = _to_decimal(
            ws.cell(row, columns["fee_settle"]).value, default=Decimal("0")
        ) + _to_decimal(
            ws.cell(row, columns["fee_conclude"]).value, default=Decimal("0")
        )
        trade_number = str(ws.cell(row, columns["trade_no"]).value or "").strip()
        if not trade_number:
            raise ValueError(f"missing VTB trade number in row {row}")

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
                note=f"ВТБ, № сделки {trade_number}",
            )
        )
    return trades


def _parse_fx_trades(ws: Any) -> tuple[list[ReportTrade], int]:
    title_row = _find_section(ws, FX_TITLES)
    header_row = _find_header_row(ws, title_row)
    columns = _read_header_columns(ws, header_row, FX_HEADERS)

    trades: list[ReportTrade] = []
    ignored = 0
    for row in range(header_row + 1, ws.max_row + 1):
        raw_name = ws.cell(row, columns["instrument"]).value
        instrument_name = str(raw_name).strip() if raw_name is not None else ""
        if not instrument_name:
            break
        if _normalize(instrument_name) != GOLD_INSTRUMENT_KEY:
            ignored += 1
            continue

        trade_datetime = _parse_datetime(ws.cell(row, columns["datetime"]).value)
        trade_type = _parse_side(ws.cell(row, columns["side"]).value, row)
        quantity = _to_decimal(ws.cell(row, columns["quantity"]).value)
        if quantity <= 0:
            raise ValueError(f"non-positive quantity {quantity} in row {row}")
        price = _to_decimal(ws.cell(row, columns["price"]).value)
        if price < 0:
            raise ValueError(f"negative price {price} in row {row}")
        currency = _normalize_currency(ws.cell(row, columns["currency"]).value)
        fee = _to_decimal(
            ws.cell(row, columns["fee_settle"]).value, default=Decimal("0")
        ) + _to_decimal(
            ws.cell(row, columns["fee_conclude"]).value, default=Decimal("0")
        )
        trade_number = str(ws.cell(row, columns["trade_no"]).value or "").strip()
        if not trade_number:
            raise ValueError(f"missing VTB trade number in row {row}")

        trades.append(
            ReportTrade(
                row=row,
                instrument=GOLD_INSTRUMENT,
                trade_datetime=trade_datetime,
                trade_type=trade_type,
                quantity=quantity,
                price=price,
                fee=fee,
                currency=currency,
                trade_number=trade_number,
                note=f"ВТБ, № сделки {trade_number}",
            )
        )
    return trades, ignored


def _opening_price(
    instrument: Instrument,
    asset_currency: str,
    redemption_terms: tuple[Decimal, str] | None,
    rates_end: dict[str, Decimal],
) -> Decimal:
    balance_currency = instrument.currency
    if instrument.category in BOND_CATEGORIES:
        if (
            instrument.price is not None
            and instrument.price > 0
            and instrument.nominal is not None
            and instrument.nominal > 0
        ):
            price = instrument.price / Decimal(100) * instrument.nominal
        elif redemption_terms is not None:
            price, balance_currency = redemption_terms
        else:
            raise ValueError(
                f"cannot determine opening price for bond {instrument.full_name!r}"
            )
    elif instrument.price is not None and instrument.price > 0:
        price = instrument.price
    elif redemption_terms is not None:
        price, balance_currency = redemption_terms
    else:
        raise ValueError(
            f"cannot determine opening price for {instrument.full_name!r}"
        )

    if balance_currency is not None and balance_currency != asset_currency:
        price = _convert_price(price, balance_currency, asset_currency, rates_end)
    return price


def _resolve_asset_currency(
    key: str,
    instrument: Instrument,
    trade_currencies: dict[str, set[str]],
    redemption_terms: dict[str, tuple[Decimal, str]],
) -> str:
    currencies = trade_currencies.get(key, set())
    if len(currencies) > 1:
        raise ValueError(
            f"instrument {instrument.full_name!r} has multiple trade currencies: "
            f"{sorted(currencies)}"
        )
    if currencies:
        return next(iter(currencies))
    if instrument.currency is not None:
        return instrument.currency
    redemption = redemption_terms.get(key)
    if redemption is not None:
        return redemption[1]
    raise ValueError(
        f"cannot determine currency for {instrument.full_name!r}"
    )


def _build_opening_trades(
    instruments: dict[str, Instrument],
    trade_currencies: dict[str, set[str]],
    redemption_terms: dict[str, tuple[Decimal, str]],
    period_start: date,
    rates_end: dict[str, Decimal],
) -> list[ReportTrade]:
    opening_trades: list[ReportTrade] = []
    opening_datetime = datetime.combine(period_start, time.min)
    for key, instrument in instruments.items():
        if instrument.opening_quantity <= 0:
            continue
        redemption = redemption_terms.get(key)
        asset_currency = _resolve_asset_currency(
            key, instrument, trade_currencies, redemption_terms
        )

        price = _opening_price(instrument, asset_currency, redemption, rates_end)
        if price <= 0:
            raise ValueError(
                f"cannot determine positive opening price for {instrument.full_name!r}"
            )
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
                    f"ВТБ, входящий остаток на {period_start:%d.%m.%Y}: "
                    f"{instrument.full_name}"
                ),
                source="opening",
            )
        )
    return opening_trades


def _build_redemption_trades(
    redemptions: list[Redemption],
) -> tuple[list[ReportTrade], dict[str, tuple[Decimal, str]]]:
    trades: list[ReportTrade] = []
    terms: dict[str, tuple[Decimal, str]] = {}
    for redemption in redemptions:
        price = redemption.total_amount / redemption.quantity
        key = _normalize(redemption.instrument.full_name)
        terms.setdefault(key, (price, redemption.currency))
        trades.append(
            ReportTrade(
                row=redemption.row,
                instrument=redemption.instrument,
                trade_datetime=datetime.combine(redemption.redemption_date, time.min),
                trade_type="SELL",
                quantity=redemption.quantity,
                price=price,
                fee=Decimal("0"),
                currency=redemption.currency,
                trade_number=(
                    f"REDEMPTION-{redemption.redemption_date:%Y%m%d}"
                    f"-{redemption.row}"
                ),
                note=(
                    f"ВТБ, погашение ЦБ {redemption.redemption_date:%d.%m.%Y}: "
                    f"{redemption.instrument.full_name}"
                ),
                source="redemption",
            )
        )
    return trades, terms


def _build_transfer_trades(
    transfers: list[SecuritiesTransfer],
    trade_currencies: dict[str, set[str]],
    redemption_terms: dict[str, tuple[Decimal, str]],
) -> list[ReportTrade]:
    trades: list[ReportTrade] = []
    for transfer in transfers:
        key = _normalize(transfer.instrument.full_name)
        currency = _resolve_asset_currency(
            key, transfer.instrument, trade_currencies, redemption_terms
        )
        label = "списание ЦБ" if transfer.trade_type == "SELL" else "зачисление ЦБ"
        trades.append(
            ReportTrade(
                row=transfer.row,
                instrument=transfer.instrument,
                trade_datetime=datetime.combine(transfer.transfer_date, time.min),
                trade_type=transfer.trade_type,
                quantity=transfer.quantity,
                price=Decimal("0"),
                fee=Decimal("0"),
                currency=currency,
                trade_number=(
                    f"TRANSFER-{transfer.transfer_date:%Y%m%d}-{transfer.row}"
                ),
                note=(
                    f"ВТБ, {label} {transfer.transfer_date:%d.%m.%Y}: "
                    f"{transfer.instrument.full_name}"
                ),
                source="transfer",
            )
        )
    return trades


def _build_conversion_trades(
    conversions: list[SecuritiesConversion],
    trade_currencies: dict[str, set[str]],
    redemption_terms: dict[str, tuple[Decimal, str]],
    rates_end: dict[str, Decimal],
) -> list[ReportTrade]:
    trades: list[ReportTrade] = []
    for conversion in conversions:
        key = _normalize(conversion.instrument.full_name)
        currency = _resolve_asset_currency(
            key, conversion.instrument, trade_currencies, redemption_terms
        )
        price = _opening_price(
            conversion.instrument,
            currency,
            redemption_terms.get(key),
            rates_end,
        )
        trades.append(
            ReportTrade(
                row=conversion.row,
                instrument=conversion.instrument,
                trade_datetime=datetime.combine(conversion.conversion_date, time.min),
                trade_type=conversion.trade_type,
                quantity=conversion.quantity,
                price=price,
                fee=Decimal("0"),
                currency=currency,
                trade_number=(
                    f"CONVERSION-{conversion.conversion_date:%Y%m%d}"
                    f"-{conversion.row}"
                ),
                note=(
                    f"ВТБ, конвертация ЦБ {conversion.conversion_date:%d.%m.%Y}: "
                    f"{conversion.instrument.full_name}"
                ),
                source="conversion",
            )
        )
    return trades


def _build_gold_opening_trade(
    fx_trades: list[ReportTrade],
    cash_balances: dict[str, Decimal],
    period_start: date,
    rates_start: dict[str, Decimal],
) -> ReportTrade | None:
    has_gold_trades = any(
        _normalize(trade.instrument.full_name) == GOLD_INSTRUMENT_KEY
        for trade in fx_trades
    )
    if not has_gold_trades:
        return None
    quantity = cash_balances.get("GLD", Decimal("0"))
    if quantity <= 0:
        return None
    rate = rates_start.get("GLD")
    if rate is None or rate <= 0:
        raise ValueError(
            "report has no GLD start rate for the gold opening balance"
        )
    return ReportTrade(
        row=0,
        instrument=GOLD_INSTRUMENT,
        trade_datetime=datetime.combine(period_start, time.min),
        trade_type="BUY",
        quantity=quantity,
        price=rate,
        fee=Decimal("0"),
        currency="RUB",
        trade_number=f"OPEN-{period_start:%Y%m%d}-GLD",
        note=(
            f"ВТБ, входящий остаток на {period_start:%d.%m.%Y}: "
            f"{GOLD_INSTRUMENT.full_name}"
        ),
        source="opening",
    )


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
    date,
    date,
    dict[str, Decimal],
    list[CashFlow],
    CashBalances,
    int,
    list[str],
]:
    """Parse the workbook and return trades, cash flows, incomes and balances."""
    with warnings.catch_warnings():
        # The VTB workbook has no default style; openpyxl warns about it.
        warnings.filterwarnings(
            "ignore", message="Workbook contains no default style", category=UserWarning
        )
        workbook = openpyxl.load_workbook(path, data_only=True)
    try:
        ws = workbook.active
        period_start, period_end = _parse_period(ws)
        rates_start, rates_end = _parse_rates(ws)
        cash_balances = _parse_cash_balances(ws)
        instruments = _parse_instruments(ws)
        balance_keys = frozenset(instruments.keys())
        securities_trades = _parse_securities_trades(ws, instruments)
        fx_trades, ignored_fx = _parse_fx_trades(ws)
        redemptions = _parse_redemptions(ws, instruments)
        transfers = _parse_transfers(ws, instruments)
        conversions = _parse_conversions(ws, instruments, balance_keys)
        (
            cash_flows,
            incomes,
            skipped_informational,
            unknown_operations,
        ) = _parse_cash_flows(ws, instruments)
    finally:
        workbook.close()

    regular_trades = securities_trades + fx_trades
    trade_currencies: dict[str, set[str]] = {}
    for trade in regular_trades:
        key = _normalize(trade.instrument.full_name)
        trade_currencies.setdefault(key, set()).add(trade.currency)

    redemption_trades, redemption_terms = _build_redemption_trades(redemptions)
    opening_trades = _build_opening_trades(
        instruments, trade_currencies, redemption_terms, period_start, rates_end
    )
    gold_opening = _build_gold_opening_trade(
        fx_trades, cash_balances.opening, period_start, rates_start
    )
    if gold_opening is not None:
        opening_trades.append(gold_opening)
    transfer_trades = _build_transfer_trades(
        transfers, trade_currencies, redemption_terms
    )
    conversion_trades = _build_conversion_trades(
        conversions, trade_currencies, redemption_terms, rates_end
    )

    trades = sorted(
        regular_trades
        + opening_trades
        + redemption_trades
        + transfer_trades
        + conversion_trades,
        key=lambda trade: (trade.trade_datetime, trade.row),
    )
    seen_numbers: set[str] = set()
    seen_notes: set[str] = set()
    for trade in trades:
        if trade.trade_number in seen_numbers:
            raise ValueError(
                f"duplicate VTB trade number {trade.trade_number!r} (row {trade.row})"
            )
        seen_numbers.add(trade.trade_number)
        if trade.note in seen_notes:
            raise ValueError(f"duplicate trade note {trade.note!r} (row {trade.row})")
        seen_notes.add(trade.note)
    if not trades:
        raise ValueError("no trades found in the report")
    closing_quantities = {
        key: instrument.closing_quantity
        for key, instrument in instruments.items()
    }
    cash_currencies = (
        (set(cash_balances.opening) | set(cash_balances.closing) | {
            flow.currency for flow in cash_flows
        })
        - {"GLD"}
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
        ignored_fx,
        period_start,
        period_end,
        closing_quantities,
        cash_flows,
        cash_balances,
        skipped_informational,
        unknown_operations,
    )


def build_asset_specs(trades: list[ReportTrade]) -> list[AssetSpec]:
    """Build the positions required by the parsed trades."""
    instruments: dict[str, Instrument] = {}
    currencies: dict[str, set[str]] = {}
    for trade in trades:
        key = _normalize(trade.instrument.full_name)
        instruments.setdefault(key, trade.instrument)
        currencies.setdefault(key, set()).add(trade.currency)

    specs: list[AssetSpec] = []
    for key, instrument in instruments.items():
        if instrument.category not in CATEGORY_TO_ASSET:
            raise ValueError(f"unsupported instrument category {instrument.category!r}")
        instrument_currencies = currencies[key]
        if len(instrument_currencies) != 1:
            raise ValueError(
                f"instrument {instrument.full_name!r} has multiple trade currencies: "
                f"{sorted(instrument_currencies)}"
            )
        asset_class_code, unit, metal_code, metal_form = CATEGORY_TO_ASSET[
            instrument.category
        ]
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
                ticker=instrument.full_name if metal_form == "PAPER" else None,
                custodian=DEFAULT_CUSTODIAN,
            )
        )
    return specs


def _find_existing_asset(spec: AssetSpec, assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    if spec.asset_class_code == "CASH":
        for asset in assets:
            if (
                str(asset.get("assetClassCode") or "") == "CASH"
                and str(asset.get("currency") or "").upper() == spec.currency.upper()
                and str(asset.get("custodian") or "") == spec.custodian
            ):
                return asset
        return None
    if spec.isin:
        for asset in assets:
            if str(asset.get("isin") or "").upper() == spec.isin.upper():
                return asset
    for asset in assets:
        if (
            asset.get("name") == spec.name
            and asset.get("custodian") == spec.custodian
        ):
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
    if spec.ticker:
        payload["ticker"] = spec.ticker
    if spec.metal_code:
        payload["metalCode"] = spec.metal_code
    if spec.metal_form:
        payload["metalForm"] = spec.metal_form
    return payload


def _trade_role(trade: ReportTrade) -> str:
    return {
        "opening": "OPENING_BALANCE",
        "redemption": "REDEMPTION",
        "transfer": "TRANSFER",
        "conversion": "CONVERSION",
        "trade": "TRADE",
    }.get(trade.source, "TRADE")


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
    base = f"ВТБ, ДС, {flow.trade_date:%d.%m.%Y}, {flow.operation}"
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
        f"ВТБ, входящий остаток денежных средств "
        f"на {period_start:%d.%m.%Y}: {currency}"
    )


def _cash_adjustment_note(
    period_end: date, currency: str, difference: Decimal, *, opening: bool
) -> str:
    kind = "входящего" if opening else "исходящего"
    sign = "+" if difference > 0 else ""
    return (
        f"ВТБ, корректировка {kind} остатка денежных средств "
        f"на {period_end:%d.%m.%Y}: {currency} {sign}{_format_decimal(difference)}"
    )


def run_import(input_path: Path, client: EignClient, *, dry_run: bool) -> int:
    (
        trades,
        raw_incomes,
        ignored_fx,
        period_start,
        period_end,
        closing_quantities,
        cash_flows,
        cash_balances,
        skipped_informational,
        unknown_operations,
    ) = parse_report(input_path)
    income_groups = _aggregate_incomes(raw_incomes)
    specs = build_asset_specs(trades)
    all_cash_currencies = (
        set(cash_balances.opening)
        | set(cash_balances.closing)
        | {flow.currency for flow in cash_flows}
    ) - {"GLD"}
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
            ticker=None,
            custodian=DEFAULT_CUSTODIAN,
        )
        for currency in cash_currencies
    ]
    all_specs = specs + cash_specs

    print(f"Report: {input_path}")
    opening_count = sum(1 for trade in trades if trade.source == "opening")
    redemption_count = sum(1 for trade in trades if trade.source == "redemption")
    transfer_count = sum(1 for trade in trades if trade.source == "transfer")
    conversion_count = sum(1 for trade in trades if trade.source == "conversion")
    print(
        f"Trades to process: {len(trades)} (securities + GLDRUB_TOM gold; "
        f"opening balance: {opening_count}, redemptions: {redemption_count}, "
        f"transfers: {transfer_count}, conversions: {conversion_count})"
    )
    print(f"Ignored non-gold FX trades: {ignored_fx}")
    print(f"Positions referenced by trades: {len(specs)}")
    print(
        f"Cash accounts: {len(cash_specs)} {cash_currencies}; "
        f"cash movements: {len(cash_flows)}; "
        f"skipped informational rows: {skipped_informational}"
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
                f"{spec.asset_class_code}, {spec.currency})"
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
            f"{spec.asset_class_code}, {spec.currency})"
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
            spec = spec_by_key.get(_normalize(trade.instrument.full_name))
            existing_asset = (
                _find_existing_asset(spec, assets_before) if spec is not None else None
            )
            if existing_asset is not None:
                asset_id = int(existing_asset["id"])
                prior_quantity, has_prior_history = _existing_prior_net_quantity(
                    existing_trades, asset_id, trade.trade_datetime.date()
                )
                if has_prior_history:
                    if (
                        abs(prior_quantity - trade.quantity)
                        <= OPENING_QUANTITY_TOLERANCE
                    ):
                        skipped_openings += 1
                        print(
                            f"  opening balance already in portfolio: "
                            f"{existing_asset.get('name')} "
                            f"(qty={_format_decimal(prior_quantity)})"
                        )
                        continue
                    raise RuntimeError(
                        f"opening balance for {trade.instrument.full_name!r} is "
                        f"{_format_decimal(trade.quantity)}, but Eign holds "
                        f"{_format_decimal(prior_quantity)} before "
                        f"{trade.trade_datetime:%d.%m.%Y}; reconcile the position "
                        f"before importing this report"
                    )
        if dry_run:
            imported += 1
            continue
        instrument_key = _normalize(trade.instrument.full_name)
        asset_id = asset_id_by_key.get(instrument_key)
        if asset_id is None:
            raise RuntimeError(
                f"asset for {trade.instrument.full_name!r} was not created or found"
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
                f"asset for income source {income.instrument.full_name!r} "
                f"(row {income.row}) was not created or found"
            )
        if not matched_asset:
            portfolio_incomes += 1
            source = income.instrument.full_name if income.instrument else income.comment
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
                f"{trade.instrument.full_name}: {detail}"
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
            "Import VTB broker report trades and incomes into Eign via the HTTP API. "
            "Securities trades, GLDRUB_TOM gold trades, dividends, coupons and ZPIF "
            "income are imported; duplicate rows are skipped."
        ),
        epilog=(
            "Examples:\n"
            "  python import_vtb_broker_report.py --input 2025.xlsx --dry-run\n"
            "  python import_vtb_broker_report.py --input 2025.xlsx"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="path to the VTB Excel report (required)",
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

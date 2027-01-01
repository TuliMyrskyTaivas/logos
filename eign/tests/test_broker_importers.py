"""Parser tests for the broker import scripts (real reports when available)."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import import_alpha_broker_report as alfa
import import_vtb_broker_report as vtb

REPORTS_DIR = Path(
    os.getenv("EIGN_BROKER_REPORTS_DIR", r"D:\Broker reports")
)
HAS_REPORTS = REPORTS_DIR.is_dir()


def test_vtb_cash_operation_roles() -> None:
    assert vtb._parse_cash_flow_role(
        "Зачисление денежных средств", "", amount=Decimal("100"), income_type=None
    ) == "DEPOSIT"
    assert vtb._parse_cash_flow_role(
        "Списание денежных средств", "", amount=Decimal("-100"), income_type=None
    ) == "WITHDRAWAL"
    assert vtb._parse_cash_flow_role(
        "Вознаграждение брокера", "", amount=Decimal("-1"), income_type=None
    ) == "CASH_FEE"
    assert vtb._parse_cash_flow_role(
        "НДФЛ", "", amount=Decimal("-1"), income_type=None
    ) == "CASH_TAX"
    assert vtb._parse_cash_flow_role(
        "Сальдо расчётов по сделкам с ценными бумагами",
        "",
        amount=Decimal("-1"),
        income_type=None,
    ) == "TRADE_SETTLEMENT"
    assert vtb._parse_cash_flow_role(
        "Сальдо расчётов по сделкам с иностранной валютой",
        "",
        amount=Decimal("-1"),
        income_type=None,
    ) == "CASH_CONVERSION"
    assert vtb._parse_cash_flow_role(
        "Дивиденды", "", amount=Decimal("1"), income_type="dividend"
    ) == "INCOME_SETTLEMENT"
    assert vtb._is_informational_cash_row(
        "Разница между суммами по специальным сделкам РЕПО1"
    )


def test_alfa_cash_operation_roles() -> None:
    assert alfa._parse_cash_flow_role(
        "Перевод", 'из АО "Альфа-Банк"', amount=Decimal("100"), income_type=None
    ) == "DEPOSIT"
    assert alfa._parse_cash_flow_role(
        "Перевод", "Возврат средств", amount=Decimal("-100"), income_type=None
    ) == "WITHDRAWAL"
    assert alfa._parse_cash_flow_role(
        "Расчеты по сделке 1", "c ПАРУС", amount=Decimal("-100"), income_type=None
    ) == "TRADE_SETTLEMENT"
    assert alfa._parse_cash_flow_role(
        "Комиссия по сделке 1", "по сделке", amount=Decimal("-1"), income_type=None
    ) == "CASH_FEE"
    assert alfa._parse_cash_flow_role(
        "НДФЛ", "", amount=Decimal("-1"), income_type=None
    ) == "CASH_TAX"
    assert alfa._parse_cash_flow_role(
        "Перевод", "Доход за июнь по ЗПИФ", amount=Decimal("10"), income_type="dividend"
    ) == "INCOME_SETTLEMENT"


@pytest.mark.skipif(not HAS_REPORTS, reason="real broker reports are not available")
def test_vtb_real_report_parser_covers_cash_flows() -> None:
    result = vtb.parse_report(REPORTS_DIR / "2021.xlsx")
    trades, incomes, _ignored_fx, start, end, closing, flows, balances, skipped, unknown = result
    assert start == date(2021, 1, 1)
    assert end == date(2021, 12, 31)
    assert trades
    assert incomes
    assert flows
    assert skipped == 1
    assert unknown == []
    assert balances.opening["RUB"] == Decimal("8705.57")
    assert balances.closing["RUB"] == Decimal("29492.81")
    assert closing[vtb._cash_key("RUB")] == Decimal("29492.81")
    assert closing[vtb._cash_key("USD")] == Decimal("37.92")
    role_counts: dict[str, int] = {}
    for flow in flows:
        role_counts[flow.trade_role] = role_counts.get(flow.trade_role, 0) + 1
    for role in (
        "DEPOSIT",
        "CASH_FEE",
        "INCOME_SETTLEMENT",
        "TRADE_SETTLEMENT",
        "CASH_CONVERSION",
        "CASH_TAX",
        "CASH_TRANSFER",
        "CASH_ADJUSTMENT",
    ):
        assert role_counts.get(role, 0) > 0
    assert all(flow.currency != "GLD" for flow in flows)


@pytest.mark.skipif(not HAS_REPORTS, reason="real broker reports are not available")
def test_vtb_real_report_2025_reports_cash_balance_discrepancy() -> None:
    result = vtb.parse_report(REPORTS_DIR / "2025.xlsx")
    flows = result[6]
    balances = result[7]
    assert balances.closing["RUB"] == Decimal("36522.88")
    total = sum((flow.amount for flow in flows if flow.currency == "RUB"), Decimal("0"))
    assert balances.opening["RUB"] + total == Decimal("36517.34")


@pytest.mark.skipif(not HAS_REPORTS, reason="real broker reports are not available")
def test_alfa_real_report_parser_covers_cash_flows() -> None:
    result = alfa.parse_report(REPORTS_DIR / "alpha-2025.xlsx")
    trades, incomes, promo, mismatches, start, end, closing, flows, balances, unknown = result
    assert start == date(2025, 1, 1)
    assert end == date(2025, 12, 31)
    assert trades
    assert incomes
    assert flows
    assert promo > 0
    assert mismatches == []
    assert unknown == []
    assert balances.closing["RUB"] == Decimal("2553.57")
    assert closing[alfa._cash_key("RUB")] == Decimal("2553.57")
    total = sum((flow.amount for flow in flows if flow.currency == "RUB"), Decimal("0"))
    assert total == Decimal("2553.57")
    roles = {flow.trade_role for flow in flows}
    assert {"DEPOSIT", "TRADE_SETTLEMENT", "CASH_FEE", "INCOME_SETTLEMENT"} <= roles

"""Pure-function tests of the per-position return calculations."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.holdings import CorporateActionRecord
from app.returns import IncomeRecord, PositionReturn, TradeRecord, cost_basis_from_trades

JAN = date(2025, 1, 1)
FEB = date(2025, 2, 1)
MAR = date(2025, 3, 1)
APR = date(2025, 4, 1)


def test_cost_basis_uses_weighted_average_and_proportional_sales() -> None:
    trades = [
        TradeRecord(JAN, "BUY", Decimal(20), Decimal(100), Decimal(100)),
        TradeRecord(FEB, "SELL", Decimal(5), Decimal(210), Decimal(10)),
        TradeRecord(MAR, "BUY", Decimal(10), Decimal(150), Decimal(0)),
    ]

    basis = cost_basis_from_trades(trades)

    assert basis.total_cost == Decimal(3600)
    assert basis.sold_cost == Decimal(525)
    assert basis.sale_proceeds == Decimal(1040)
    assert basis.realized_income == Decimal(0)
    assert basis.remaining_income == Decimal(0)


def test_income_attributed_only_to_units_held_when_paid() -> None:
    trades = [
        TradeRecord(JAN, "BUY", Decimal(20), Decimal(100), Decimal(0)),
        TradeRecord(MAR, "SELL", Decimal(5), Decimal(210), Decimal(0)),
    ]
    incomes = [
        IncomeRecord(FEB, Decimal(100)),
        IncomeRecord(APR, Decimal(100)),
    ]

    basis = cost_basis_from_trades(trades, incomes)

    assert basis.realized_income == Decimal(25)
    assert basis.remaining_income == Decimal(175)


def test_split_adjusts_quantity_without_changing_cost_basis() -> None:
    trades = [
        TradeRecord(JAN, "BUY", Decimal(10), Decimal(100), Decimal(0)),
        TradeRecord(MAR, "SELL", Decimal(20), Decimal(20), Decimal(0)),
    ]
    actions = [
        CorporateActionRecord(FEB, Decimal(1), Decimal(8)),
    ]

    basis = cost_basis_from_trades(trades, corporate_actions=actions)

    # 10 old shares become 80 after the 8:1 split; cost stays 1000, so selling
    # 20 post-split shares removes 20/80 * 1000 = 250 of cost.
    assert basis.total_cost == Decimal(1000)
    assert basis.sold_cost == Decimal(250)
    assert basis.sale_proceeds == Decimal(400)


def test_income_received_after_a_full_sale_is_realized() -> None:
    trades = [
        TradeRecord(JAN, "BUY", Decimal(10), Decimal(100), Decimal(0)),
        TradeRecord(FEB, "SELL", Decimal(10), Decimal(150), Decimal(0)),
    ]
    incomes = [IncomeRecord(MAR, Decimal(50))]

    basis = cost_basis_from_trades(trades, incomes)

    assert basis.sold_cost == Decimal(1000)
    assert basis.realized_income == Decimal(50)
    assert basis.remaining_income == Decimal(0)


def test_income_after_a_partial_sale_does_not_change_realized_return() -> None:
    trades = [
        TradeRecord(JAN, "BUY", Decimal(10), Decimal(100), Decimal(0)),
        TradeRecord(FEB, "SELL", Decimal(5), Decimal(150), Decimal(0)),
    ]
    incomes = [IncomeRecord(MAR, Decimal(100))]

    basis = cost_basis_from_trades(trades, incomes)

    assert basis.realized_income == Decimal(0)
    assert basis.remaining_income == Decimal(100)


def test_no_sales_uses_income_over_total_cost() -> None:
    position = PositionReturn(
        total_cost=Decimal(1000),
        open_value=Decimal(1200),
        sale_proceeds=Decimal(0),
        sold_cost=Decimal(0),
        income=Decimal(100),
        realized_income=Decimal(0),
    )

    assert position.realized_profit == Decimal(100)
    assert position.realized_return == pytest.approx(0.1)
    assert position.full_profit == Decimal(300)
    assert position.full_return == pytest.approx(0.3)


def test_position_return_includes_income_and_open_value() -> None:
    position = PositionReturn(
        total_cost=Decimal(2000),
        open_value=Decimal(3150),
        sale_proceeds=Decimal(1050),
        sold_cost=Decimal(500),
        income=Decimal(100),
        realized_income=Decimal(100),
    )

    assert position.full_profit == Decimal(2300)
    assert position.full_return == pytest.approx(1.15)
    assert position.realized_profit == Decimal(650)
    assert position.realized_return == pytest.approx(1.3)


def test_returns_are_none_without_cost_or_sales() -> None:
    no_open_value = PositionReturn(
        total_cost=Decimal(1000),
        open_value=None,
        sale_proceeds=Decimal(0),
        sold_cost=Decimal(0),
        income=Decimal(0),
        realized_income=Decimal(0),
    )
    assert no_open_value.full_return is None
    assert no_open_value.realized_return is None

    no_cost = PositionReturn(
        total_cost=Decimal(0),
        open_value=Decimal(1000),
        sale_proceeds=Decimal(500),
        sold_cost=Decimal(0),
        income=Decimal(0),
        realized_income=Decimal(0),
    )
    assert no_cost.full_return is None
    assert no_cost.realized_return is None

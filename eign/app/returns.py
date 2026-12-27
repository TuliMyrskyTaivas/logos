from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .holdings import CorporateActionRecord, load_corporate_actions
from .models import IncomePlanFact as IncomeModel
from .models import Trade as TradeModel
from .valuation import (
    GroupedPositionValuation,
    PortfolioValuation,
    convert_to_base,
    latest_rate_map,
)


@dataclass(frozen=True)
class TradeRecord:
    """A trade in the position currency."""

    trade_date: date
    trade_type: str
    quantity: Decimal
    price: Decimal
    fee: Decimal


@dataclass(frozen=True)
class IncomeRecord:
    """An actual income payment in the position currency."""

    income_date: date
    amount: Decimal


@dataclass(frozen=True)
class CostBasis:
    """Cost and income totals accumulated with weighted average accounting."""

    total_cost: Decimal
    sale_proceeds: Decimal
    sold_cost: Decimal
    realized_income: Decimal
    remaining_income: Decimal


@dataclass(frozen=True)
class PositionReturn:
    """Full and realized return of one position in its own currency."""

    total_cost: Decimal
    open_value: Decimal | None
    sale_proceeds: Decimal
    sold_cost: Decimal
    income: Decimal
    realized_income: Decimal

    @property
    def full_profit(self) -> Decimal | None:
        if self.open_value is None or self.total_cost <= 0:
            return None
        return self.open_value + self.sale_proceeds + self.income - self.total_cost

    @property
    def full_return(self) -> float | None:
        profit = self.full_profit
        return float(profit / self.total_cost) if profit is not None else None

    @property
    def realized_profit(self) -> Decimal | None:
        if self.sold_cost > 0:
            return self.sale_proceeds + self.realized_income - self.sold_cost
        if self.total_cost > 0 and self.income > 0:
            return self.income
        return None

    @property
    def realized_return(self) -> float | None:
        profit = self.realized_profit
        if profit is None:
            return None
        denominator = self.sold_cost if self.sold_cost > 0 else self.total_cost
        if denominator <= 0:
            return None
        return float(profit / denominator)


@dataclass(frozen=True)
class PositionReturnSummary:
    """Returns of a position converted for the API response."""

    full_return: float | None
    full_return_base: Decimal | None
    realized_return: float | None
    realized_return_base: Decimal | None


def cost_basis_from_trades(
    trades: Sequence[TradeRecord],
    incomes: Sequence[IncomeRecord] = (),
    corporate_actions: Sequence[CorporateActionRecord] = (),
) -> CostBasis:
    """Replay trades, income and corporate actions with weighted average accounting.

    A sale removes a proportional part of the cost and of the income
    accumulated while the units were held, and adds the net proceeds (price
    minus fee). A split or consolidation changes the quantity without changing
    the accumulated cost, so the average price per unit is adjusted instead.
    This keeps the realized return limited to income attributable to the sold
    units instead of the whole position history.
    """
    events: list[
        tuple[date, int, int, TradeRecord | IncomeRecord | CorporateActionRecord]
    ] = []
    for index, action in enumerate(corporate_actions):
        events.append((action.effective_date, 0, index, action))
    for index, income in enumerate(incomes):
        events.append((income.income_date, 1, index, income))
    for index, trade in enumerate(trades):
        events.append((trade.trade_date, 2, index, trade))
    events.sort(key=lambda item: (item[0], item[1], item[2]))

    quantity = Decimal(0)
    cost = Decimal(0)
    income_pool = Decimal(0)
    total_cost = Decimal(0)
    sale_proceeds = Decimal(0)
    sold_cost = Decimal(0)
    realized_income = Decimal(0)

    for _, _, _, event in events:
        if isinstance(event, CorporateActionRecord):
            quantity *= event.factor
            continue
        if isinstance(event, IncomeRecord):
            if quantity > 0:
                income_pool += event.amount
            else:
                realized_income += event.amount
            continue

        if event.trade_type == "BUY":
            amount = event.quantity * event.price + event.fee
            quantity += event.quantity
            cost += amount
            total_cost += amount
            continue

        if quantity <= 0:
            continue
        sold = min(event.quantity, quantity)
        basis = cost * sold / quantity
        income_share = income_pool * sold / quantity
        cost -= basis
        income_pool -= income_share
        quantity -= sold
        if quantity == 0:
            cost = Decimal(0)
        sold_cost += basis
        realized_income += income_share
        sale_proceeds += event.quantity * event.price - event.fee

    return CostBasis(
        total_cost=total_cost,
        sale_proceeds=sale_proceeds,
        sold_cost=sold_cost,
        realized_income=realized_income,
        remaining_income=income_pool,
    )


def load_position_returns(
    session: Session,
    owner_id: int,
    valuation: PortfolioValuation,
    groups: Sequence[GroupedPositionValuation],
    *,
    base_currency: str,
    as_of: date,
) -> dict[tuple[int, ...], PositionReturnSummary]:
    """Compute full and realized returns for every grouped position.

    Returns are calculated in the position currency over the whole trade and
    income history; absolute profit is converted to the base currency at the
    current rate.
    """
    asset_to_group: dict[int, tuple[int, ...]] = {}
    group_currency: dict[tuple[int, ...], str] = {}
    for group in groups:
        key = tuple(asset.id for asset in group.assets)
        for asset in group.assets:
            asset_to_group[asset.id] = key
        group_currency[key] = group.assets[0].currency.strip().upper()
    if not asset_to_group:
        return {}

    trades_by_asset: dict[int, list[TradeRecord]] = {}
    trades = session.execute(
        select(TradeModel)
        .where(
            TradeModel.owner_id == owner_id,
            TradeModel.asset_id.in_(asset_to_group.keys()),
            TradeModel.affects_quantity.is_(True),
        )
        .order_by(TradeModel.asset_id, TradeModel.trade_date, TradeModel.id)
    ).scalars().all()
    actions_by_asset = load_corporate_actions(session, asset_to_group.keys())
    for trade in trades:
        trades_by_asset.setdefault(trade.asset_id, []).append(
            TradeRecord(
                trade_date=trade.trade_date,
                trade_type=trade.trade_type,
                quantity=trade.quantity,
                price=trade.price,
                fee=trade.fee,
            )
        )

    income_rows = session.execute(
        select(IncomeModel)
        .where(
            IncomeModel.owner_id == owner_id,
            IncomeModel.asset_id.in_(asset_to_group.keys()),
            IncomeModel.actual_amount.is_not(None),
        )
        .order_by(IncomeModel.asset_id, IncomeModel.month, IncomeModel.id)
    ).scalars().all()

    position_by_asset = {item.asset.id: item for item in valuation.positions}
    codes = {base_currency, *group_currency.values()}
    for item in valuation.positions:
        if item.price is not None:
            codes.add(item.price.currency.strip().upper())
    codes.update(
        row.currency.strip().upper()
        for row in income_rows
        if row.actual_amount is not None
    )
    rates = latest_rate_map(session, codes - {"RUB"}, as_of=as_of)

    income_by_group: dict[tuple[int, ...], Decimal] = {
        key: Decimal(0) for key in group_currency
    }
    incomes_by_asset: dict[int, list[IncomeRecord]] = {}
    for row in income_rows:
        if row.actual_amount is None or row.asset_id is None:
            continue
        key = asset_to_group.get(row.asset_id)
        if key is None:
            continue
        converted = convert_to_base(
            row.actual_amount,
            row.currency.strip().upper(),
            group_currency[key],
            rates,
        )
        if converted is None:
            continue
        income_by_group[key] += converted
        incomes_by_asset.setdefault(row.asset_id, []).append(
            IncomeRecord(income_date=row.month, amount=converted)
        )

    results: dict[tuple[int, ...], PositionReturnSummary] = {}
    for group in groups:
        key = tuple(asset.id for asset in group.assets)
        currency = group_currency[key]
        total_cost = Decimal(0)
        sale_proceeds = Decimal(0)
        sold_cost = Decimal(0)
        realized_income = Decimal(0)
        open_value = Decimal(0)
        open_value_known = True

        for asset in group.assets:
            asset_trades = trades_by_asset.get(asset.id, [])
            if asset_trades:
                basis = cost_basis_from_trades(
                    asset_trades,
                    incomes_by_asset.get(asset.id, []),
                    actions_by_asset.get(asset.id, []),
                )
                total_cost += basis.total_cost
                sale_proceeds += basis.sale_proceeds
                sold_cost += basis.sold_cost
                realized_income += basis.realized_income
            elif asset.avg_purchase_price is not None and asset.quantity > 0:
                total_cost += asset.quantity * asset.avg_purchase_price

            item = position_by_asset.get(asset.id)
            if item is None or item.value is None or item.price is None:
                open_value_known = False
                continue
            converted = convert_to_base(
                item.value,
                item.price.currency.strip().upper(),
                currency,
                rates,
            )
            if converted is None:
                open_value_known = False
                continue
            open_value += converted

        position_return = PositionReturn(
            total_cost=total_cost,
            open_value=open_value if open_value_known else None,
            sale_proceeds=sale_proceeds,
            sold_cost=sold_cost,
            income=income_by_group.get(key, Decimal(0)),
            realized_income=realized_income,
        )
        full_profit = position_return.full_profit
        realized_profit = position_return.realized_profit
        results[key] = PositionReturnSummary(
            full_return=position_return.full_return,
            full_return_base=(
                convert_to_base(full_profit, currency, base_currency, rates)
                if full_profit is not None
                else None
            ),
            realized_return=position_return.realized_return,
            realized_return_base=(
                convert_to_base(realized_profit, currency, base_currency, rates)
                if realized_profit is not None
                else None
            ),
        )
    return results

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, joinedload

from .models import Asset as AssetModel
from .models import Price as PriceModel
from .models import Trade as TradeModel
from .models import Valuation as ValuationModel
from .models import ValuationItem as ValuationItemModel

CASH_CLASS_CODE = "CASH"
METAL_CLASS_CODE = "METAL"
METAL_FORM_BULLION = "BULLION"
METAL_FORM_COIN = "COIN"
METAL_FORM_PAPER = "PAPER"

# When several sources have a quote for the same day, a manual correction wins.
SOURCE_PRIORITY = {"manual": 0, "moex": 1, "guldvegt": 2, "cbr": 3}


@dataclass(frozen=True)
class Instrument:
    """Identifies something that has a price in the `prices` cache."""

    identifier: str
    instrument_type: str


@dataclass(frozen=True)
class ResolvedPrice:
    """The price used to value a position, with its provenance."""

    price: Decimal
    currency: str
    source: str
    price_date: date | None


def _weight_key(weight: Decimal) -> str:
    return format(weight.normalize(), "f")


def bullion_instrument(metal_code: str, weight: Decimal) -> Instrument:
    """Price-cache key of one bullion weight, stored as a price per gram."""
    return Instrument(
        f"{metal_code.strip().upper()}:BULLION:{_weight_key(weight)}", "metal"
    )


def coin_instrument(metal_code: str, weight: Decimal) -> Instrument:
    """Price-cache key of one coin weight, stored as a price per coin."""
    return Instrument(
        f"{metal_code.strip().upper()}:COIN:{_weight_key(weight)}", "metal"
    )


def _is_bullion(asset: AssetModel) -> bool:
    return (
        asset.asset_class.code == METAL_CLASS_CODE
        and (asset.metal_form or METAL_FORM_BULLION).strip().upper()
        == METAL_FORM_BULLION
        and bool((asset.metal_code or "").strip())
    )


def instrument_of(asset: AssetModel) -> Instrument | None:
    """Return the single price-cache key of a position, if it has one.

    Bullion is priced by bar weight and therefore has several cache keys per
    position; its quotes are resolved from the trade history separately.
    """
    class_code = asset.asset_class.code
    if class_code == CASH_CLASS_CODE:
        return None
    if class_code == METAL_CLASS_CODE:
        metal_form = (asset.metal_form or METAL_FORM_BULLION).strip().upper()
        metal_code = (asset.metal_code or "").strip().upper()
        if metal_form == METAL_FORM_PAPER:
            if asset.ticker:
                return Instrument(asset.ticker.strip().upper(), "ticker")
            return None
        if (
            metal_form == METAL_FORM_COIN
            and metal_code
            and asset.coin_weight is not None
        ):
            return coin_instrument(metal_code, asset.coin_weight)
        return None
    if asset.ticker:
        return Instrument(asset.ticker.strip().upper(), "ticker")
    if asset.isin:
        return Instrument(asset.isin.strip().upper(), "isin")
    return None


def load_bullion_holdings(
    session: Session, assets: Sequence[AssetModel]
) -> dict[int, dict[Decimal, Decimal]]:
    """Return grams held per bar weight for bullion positions.

    For a bullion trade the quantity is the weight of one concrete bar in
    grams, so trades with the same quantity form a weight bucket. Buys add the
    bar weight to the bucket, sells subtract it.
    """
    bullion_ids = {asset.id for asset in assets if _is_bullion(asset)}
    if not bullion_ids:
        return {}

    trades = session.execute(
        select(TradeModel)
        .where(
            TradeModel.asset_id.in_(bullion_ids),
            TradeModel.affects_quantity.is_(True),
        )
        .order_by(TradeModel.asset_id, TradeModel.trade_date, TradeModel.id)
    ).scalars().all()

    holdings: dict[int, dict[Decimal, Decimal]] = {}
    for trade in trades:
        weight = trade.quantity
        if weight <= 0:
            continue
        buckets = holdings.setdefault(trade.asset_id, {})
        delta = weight if trade.trade_type == "BUY" else -weight
        remaining = buckets.get(weight, Decimal(0)) + delta
        if remaining > 0:
            buckets[weight] = remaining
        else:
            buckets.pop(weight, None)
    return {asset_id: buckets for asset_id, buckets in holdings.items() if buckets}


def resolve_bullion_price(
    asset: AssetModel,
    prices: dict[str, PriceModel],
    holdings: dict[Decimal, Decimal],
) -> tuple[ResolvedPrice, Decimal] | None:
    """Value the open bullion bars of a position by their bar weights.

    Each weight bucket contributes `grams * max buy price per gram`; the
    returned ResolvedPrice carries the weighted average price per gram so the
    position can be shown and converted like any other priced position.
    """
    metal_code = (asset.metal_code or "").strip().upper()
    if not metal_code or not holdings:
        return None

    total_value = Decimal(0)
    total_grams = Decimal(0)
    currencies: set[str] = set()
    sources: set[str] = set()
    dates: set[date] = set()
    for weight, grams in holdings.items():
        if grams <= 0:
            continue
        instrument = bullion_instrument(metal_code, weight)
        row = prices.get(instrument.identifier)
        if row is None:
            return None
        total_grams += grams
        total_value += grams * row.price
        currencies.add(row.currency.strip().upper())
        sources.add(row.source)
        dates.add(row.price_date)
    if total_grams <= 0 or len(currencies) != 1:
        return None
    resolved = ResolvedPrice(
        price=total_value / total_grams,
        currency=next(iter(currencies)),
        source=next(iter(sources)) if len(sources) == 1 else "mixed",
        price_date=max(dates) if dates else None,
    )
    return resolved, total_value


def _is_better(candidate: PriceModel, current: PriceModel | None) -> bool:
    if current is None:
        return True
    if candidate.price_date != current.price_date:
        return candidate.price_date > current.price_date
    return SOURCE_PRIORITY.get(candidate.source, 9) < SOURCE_PRIORITY.get(
        current.source, 9
    )


def latest_market_prices(
    session: Session, identifiers: set[str], *, as_of: date
) -> dict[str, PriceModel]:
    """Return the newest quote per instrument, ignoring future dates."""
    if not identifiers:
        return {}
    rows = session.execute(
        select(PriceModel).where(
            PriceModel.instrument.in_(identifiers),
            PriceModel.instrument_type != "currency",
            PriceModel.price_date <= as_of,
        )
    ).scalars().all()

    latest: dict[str, PriceModel] = {}
    for row in rows:
        if _is_better(row, latest.get(row.instrument)):
            latest[row.instrument] = row
    return latest


def resolve_price(
    asset: AssetModel,
    prices: dict[str, PriceModel],
) -> ResolvedPrice | None:
    """Pick the price for a position: market cache first, then manual asset price."""
    if asset.asset_class.code == CASH_CLASS_CODE:
        return ResolvedPrice(Decimal(1), asset.currency, "cash", None)

    instrument = instrument_of(asset)
    if instrument is not None:
        row = prices.get(instrument.identifier)
        if row is not None:
            return ResolvedPrice(row.price, row.currency, row.source, row.price_date)

    if asset.current_price is not None:
        return ResolvedPrice(asset.current_price, asset.currency, "manual", None)
    return None


def convert_to_base(
    value: Decimal, currency: str, base_currency: str, rates: dict[str, Decimal]
) -> Decimal | None:
    """Convert an amount into the portfolio base currency using CBR rates."""
    if currency == base_currency:
        return value
    rate = rates.get(currency)
    base_rate = rates.get(base_currency)
    if rate is None or base_rate is None or base_rate == 0:
        return None
    return value * rate / base_rate


def latest_rate_map(
    session: Session, codes: set[str], *, as_of: date
) -> dict[str, Decimal]:
    """Roubles per unit for fiat codes and per gram for metals.

    Metals are priced per gram by the market data layer, so a goal expressed
    in XAU means grams of gold.
    """
    rates: dict[str, Decimal] = {"RUB": Decimal(1)}
    if not codes:
        return rates

    rows = session.execute(
        select(PriceModel).where(
            PriceModel.instrument.in_(codes),
            PriceModel.instrument_type.in_(("currency", "metal")),
            PriceModel.price_date <= as_of,
        )
    ).scalars().all()

    latest: dict[str, PriceModel] = {}
    for row in rows:
        if _is_better(row, latest.get(row.instrument)):
            latest[row.instrument] = row

    for code, row in latest.items():
        if row.instrument_type == "currency":
            rates[code] = row.price
        elif row.currency == "RUB":
            rates[code] = row.price
        else:
            fiat_rate = rates.get(row.currency)
            if fiat_rate is not None:
                rates[code] = row.price * fiat_rate
    return rates


@dataclass(frozen=True)
class PositionValuation:
    """One position with the price and values used to assess it."""

    asset: AssetModel
    price: ResolvedPrice | None
    value: Decimal | None
    value_base: Decimal | None
    unpriced_reason: str | None

    @property
    def priced(self) -> bool:
        return self.value_base is not None


@dataclass(frozen=True)
class GroupedPositionValuation:
    """Identical positions (e.g. one asset at several brokers) valued together."""

    assets: tuple[AssetModel, ...]
    price: ResolvedPrice | None
    quantity: Decimal
    avg_purchase_price: Decimal | None
    value: Decimal | None
    value_base: Decimal | None
    unpriced_reason: str | None

    @property
    def priced(self) -> bool:
        return self.value_base is not None and self.unpriced_reason is None


@dataclass(frozen=True)
class PortfolioValuation:
    """A whole portfolio valued at a date."""

    base_currency: str
    as_of: date
    total: Decimal
    by_class: dict[int, tuple[str, Decimal]]
    positions: list[PositionValuation]
    unpriced_count: int


def _position_group_key(asset: AssetModel) -> tuple[str, ...]:
    """Identity used to merge identical positions in the portfolio summary."""
    currency = asset.currency.strip().upper()
    unit = asset.unit.strip().lower()
    common = (str(asset.asset_class_id), currency, unit)
    if asset.asset_class.code == CASH_CLASS_CODE:
        return ("cash", *common)

    name = " ".join(asset.name.split()).casefold()
    if asset.asset_class.code == METAL_CLASS_CODE:
        metal_code = (asset.metal_code or "").strip().upper()
        metal_form = (asset.metal_form or METAL_FORM_BULLION).strip().upper()
        coin_weight = (
            str(asset.coin_weight.normalize()) if asset.coin_weight is not None else ""
        )
        if metal_form == METAL_FORM_COIN:
            return ("coin", name, metal_code, coin_weight, *common)

    instrument = instrument_of(asset)
    if instrument is not None:
        return ("instrument", instrument.instrument_type, instrument.identifier, *common)

    if asset.asset_class.code == METAL_CLASS_CODE:
        metal_code = (asset.metal_code or "").strip().upper()
        metal_form = (asset.metal_form or METAL_FORM_BULLION).strip().upper()
        coin_weight = (
            str(asset.coin_weight.normalize()) if asset.coin_weight is not None else ""
        )
        return ("metal", name, metal_code, metal_form, coin_weight, *common)
    return ("name", name, *common)


def _weighted_avg_purchase_price(assets: tuple[AssetModel, ...]) -> Decimal | None:
    total_quantity = sum((asset.quantity for asset in assets), Decimal(0))
    if total_quantity <= 0:
        return None

    cost = Decimal(0)
    for asset in assets:
        if asset.quantity <= 0:
            continue
        if asset.avg_purchase_price is None:
            return None
        cost += asset.avg_purchase_price * asset.quantity
    return cost / total_quantity


def _combined_price(items: list[PositionValuation]) -> ResolvedPrice | None:
    priced_items: list[tuple[Decimal, ResolvedPrice]] = []
    for item in items:
        if item.price is not None:
            priced_items.append((item.asset.quantity, item.price))

    if not priced_items:
        return None

    first = priced_items[0][1]
    if all(
        price.price == first.price
        and price.currency.strip().upper() == first.currency.strip().upper()
        and price.source == first.source
        and price.price_date == first.price_date
        for _, price in priced_items
    ):
        return first

    currencies = {price.currency.strip().upper() for _, price in priced_items}
    if len(currencies) != 1:
        return None

    total_quantity = sum((quantity for quantity, _ in priced_items), Decimal(0))
    if total_quantity <= 0:
        prices = {price.price for _, price in priced_items}
        if len(prices) != 1:
            return None
        combined = next(iter(prices))
    else:
        combined = (
            sum(
                (quantity * price.price for quantity, price in priced_items),
                Decimal(0),
            )
            / total_quantity
        )

    sources = {price.source for _, price in priced_items}
    dates = {price.price_date for _, price in priced_items}
    return ResolvedPrice(
        price=combined,
        currency=next(iter(currencies)),
        source=next(iter(sources)) if len(sources) == 1 else "mixed",
        price_date=next(iter(dates)) if len(dates) == 1 else None,
    )


def aggregate_positions(
    positions: list[PositionValuation],
) -> list[GroupedPositionValuation]:
    """Merge identical positions while keeping the order of first appearance."""
    buckets: dict[tuple[str, ...], list[PositionValuation]] = {}
    for item in positions:
        buckets.setdefault(_position_group_key(item.asset), []).append(item)

    grouped: list[GroupedPositionValuation] = []
    for items in buckets.values():
        assets = tuple(item.asset for item in items)
        values = [item.value for item in items if item.value is not None]
        base_values = [item.value_base for item in items if item.value_base is not None]
        unpriced_reason = next(
            (item.unpriced_reason for item in items if item.unpriced_reason is not None),
            None,
        )
        grouped.append(
            GroupedPositionValuation(
                assets=assets,
                price=_combined_price(items),
                quantity=sum((asset.quantity for asset in assets), Decimal(0)),
                avg_purchase_price=_weighted_avg_purchase_price(assets),
                value=sum(values, Decimal(0)) if values else None,
                value_base=sum(base_values, Decimal(0)) if base_values else None,
                unpriced_reason=unpriced_reason,
            )
        )
    return grouped


def store_valuation_snapshot(
    session: Session,
    *,
    owner_id: int,
    valuation_date: date,
    total_value: Decimal,
    currency: str,
    created_by: str,
    by_class: dict[int, tuple[str, Decimal]],
) -> tuple[ValuationModel, bool, int]:
    """Store one monthly snapshot and ensure at most one snapshot per month.

    The snapshot for `valuation_date` is created or updated, its class
    breakdown is replaced, and older snapshots in the same calendar month
    (for example, snapshots made on the 1st before the job switched to the
    last trading day) are removed. Returns the snapshot, whether it was newly
    created, and the number of removed same-month snapshots.
    """
    existing = session.execute(
        select(ValuationModel).where(
            ValuationModel.owner_id == owner_id,
            ValuationModel.valuation_date == valuation_date,
        )
    ).scalar_one_or_none()
    created = existing is None
    if existing is None:
        snapshot = ValuationModel(
            owner_id=owner_id,
            valuation_date=valuation_date,
            total_value=total_value,
            currency=currency,
            created_by=created_by,
        )
        session.add(snapshot)
        session.flush()
    else:
        snapshot = existing
        snapshot.total_value = total_value
        snapshot.currency = currency
        snapshot.created_by = created_by

    month_start = valuation_date.replace(day=1)
    next_month = (
        date(valuation_date.year + 1, 1, 1)
        if valuation_date.month == 12
        else date(valuation_date.year, valuation_date.month + 1, 1)
    )
    other_ids = list(
        session.execute(
            select(ValuationModel.id).where(
                ValuationModel.owner_id == owner_id,
                ValuationModel.valuation_date >= month_start,
                ValuationModel.valuation_date < next_month,
                ValuationModel.id != snapshot.id,
            )
        ).scalars()
    )
    if other_ids:
        session.execute(
            delete(ValuationItemModel).where(
                ValuationItemModel.valuation_id.in_(other_ids)
            )
        )
        session.execute(
            delete(ValuationModel).where(ValuationModel.id.in_(other_ids))
        )

    session.execute(
        delete(ValuationItemModel).where(
            ValuationItemModel.valuation_id == snapshot.id
        )
    )
    for class_id, (_class_code, value) in sorted(by_class.items()):
        session.add(
            ValuationItemModel(
                valuation_id=snapshot.id,
                asset_class_id=class_id,
                value=value.quantize(Decimal("0.00000001")),
            )
        )
    session.flush()
    return snapshot, created, len(other_ids)


def value_portfolio(
    session: Session,
    owner_id: int,
    base_currency: str,
    as_of: date,
) -> PortfolioValuation:
    """Value all positions of a user at the latest prices available by `as_of`.

    Shared by the summary endpoint and the monthly snapshot job so both use
    exactly the same rules.
    """
    base = (base_currency or "RUB").strip().upper()
    assets = session.execute(
        select(AssetModel)
        .options(joinedload(AssetModel.asset_class))
        .where(AssetModel.owner_id == owner_id)
        .order_by(AssetModel.id)
    ).scalars().all()

    bullion_holdings = load_bullion_holdings(session, assets)
    identifiers: set[str] = set()
    for asset in assets:
        instrument = instrument_of(asset)
        if instrument is not None:
            identifiers.add(instrument.identifier)
        holdings = bullion_holdings.get(asset.id)
        if holdings and _is_bullion(asset):
            metal_code = (asset.metal_code or "").strip().upper()
            for weight in holdings:
                identifiers.add(bullion_instrument(metal_code, weight).identifier)
    prices = latest_market_prices(session, identifiers, as_of=as_of)

    currencies = {asset.currency.strip().upper() for asset in assets}
    currencies.add(base)
    # `latest_rate_map` knows both CBR fiat rates and metal gram prices, so a
    # metal base currency (XAU) and metal-denominated positions both convert.
    rates = latest_rate_map(session, currencies - {"RUB"}, as_of=as_of)

    positions: list[PositionValuation] = []
    by_class: dict[int, tuple[str, Decimal]] = {}
    total = Decimal(0)
    unpriced_count = 0

    for asset in assets:
        holdings = bullion_holdings.get(asset.id)
        resolved: ResolvedPrice | None = None
        value_override: Decimal | None = None
        if holdings and _is_bullion(asset):
            priced_bullion = resolve_bullion_price(asset, prices, holdings)
            if priced_bullion is not None:
                resolved, value_override = priced_bullion
        if resolved is None:
            resolved = resolve_price(asset, prices)
        value: Decimal | None = None
        value_base: Decimal | None = None
        reason: str | None = None

        if resolved is None:
            if holdings and _is_bullion(asset):
                reason = "no_price"
            else:
                reason = "no_instrument" if instrument_of(asset) is None else "no_price"
        else:
            value = (
                value_override
                if value_override is not None
                else asset.quantity * resolved.price
            )
            value_base = convert_to_base(
                value, resolved.currency.strip().upper(), base, rates
            )
            if value_base is None:
                reason = "no_rate"

        if value_base is None:
            unpriced_count += 1
        else:
            total += value_base
            class_code, class_total = by_class.get(
                asset.asset_class_id, (asset.asset_class.code, Decimal(0))
            )
            by_class[asset.asset_class_id] = (class_code, class_total + value_base)

        positions.append(
            PositionValuation(
                asset=asset,
                price=resolved,
                value=value,
                value_base=value_base,
                unpriced_reason=reason,
            )
        )

    return PortfolioValuation(
        base_currency=base,
        as_of=as_of,
        total=total,
        by_class=by_class,
        positions=positions,
        unpriced_count=unpriced_count,
    )

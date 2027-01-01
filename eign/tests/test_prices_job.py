"""Background price refresh tests with stubbed providers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.jobs.prices import RefreshResult, refresh_prices
from app.marketdata.base import PriceQuote
from app.marketdata.cbr import CbrRates
from app.marketdata.guldvegt import BullionQuote, CoinQuote
from app.models import Price

TRADE_DATE = date(2026, 11, 21)


def _stub_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def moex_quote(identifier: str, **_: Any) -> PriceQuote | None:
        if identifier == "SBER":
            return PriceQuote(Decimal("286.24"), "RUB", "moex")
        return None

    def bullion_quotes(*, base_url: str, fetcher: Any) -> list[BullionQuote]:
        return [
            BullionQuote("gold", Decimal("10"), Decimal("70000"), "RUB"),
            BullionQuote("gold", Decimal("10"), Decimal("71000"), "RUB"),
            BullionQuote("gold", Decimal("20"), Decimal("150000"), "RUB"),
            BullionQuote("silver", Decimal("10"), Decimal("9000"), "RUB"),
        ]

    def coin_quotes(*, base_url: str, fetcher: Any) -> list[CoinQuote]:
        return [
            CoinQuote(
                "Георгий Победоносец", "Sberbank", Decimal("15.55"), Decimal("190000"), "RUB"
            ),
            CoinQuote(
                "Георгий Победоносец", "ВТБ", Decimal("15.55"), Decimal("195000"), "RUB"
            ),
        ]

    def cbr_rates(**_: Any) -> CbrRates:
        return CbrRates(
            date=TRADE_DATE, rates={"RUB": Decimal(1), "USD": Decimal("80")}
        )

    monkeypatch.setattr("app.jobs.prices.moex.fetch_quote", moex_quote)
    monkeypatch.setattr(
        "app.jobs.prices.guldvegt.fetch_bullion_quotes", bullion_quotes
    )
    monkeypatch.setattr("app.jobs.prices.guldvegt.fetch_coin_quotes", coin_quotes)
    monkeypatch.setattr("app.jobs.prices.cbr.fetch_rates", cbr_rates)


def _refresh(**_: Any) -> RefreshResult:
    return refresh_prices(today=TRADE_DATE, fetcher=lambda _url: "")


def _trade(
    client: TestClient,
    headers: dict[str, str],
    asset_id: int,
    quantity: float,
    *,
    trade_type: str = "BUY",
    price: float = 6500,
) -> None:
    response = client.post(
        "/trades",
        headers=headers,
        json={
            "assetId": asset_id,
            "tradeType": trade_type,
            "tradeDate": "2026-01-15",
            "quantity": quantity,
            "price": price,
            "createCashSettlement": False,
        },
    )
    assert response.status_code == 201, response.text


def test_refresh_stores_quotes_and_rates(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    backend_scope: Any,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="SBER", ticker="SBER")
    bullion = asset_factory(
        name="Gold", assetClassId=5, unit="g", metalCode="XAU", metalForm="BULLION"
    )
    _trade(client, admin, bullion["id"], 10)
    _trade(client, admin, bullion["id"], 20)
    asset_factory(
        name="Gold coin",
        assetClassId=5,
        unit="coin",
        metalCode="XAU",
        metalForm="COIN",
        coinWeight=15.55,
        quantity=1,
    )
    asset_factory(name="USD account", assetClassId=4, unit="RUB", currency="USD")
    _stub_providers(monkeypatch)

    result = _refresh()
    assert result.instruments == 5
    assert result.stored == 5
    assert result.rates == 1
    assert result.failed == 0

    rows = {
        (row.instrument, row.source): row
        for row in db_session.execute(select(Price)).scalars().all()
    }
    assert rows[("SBER", "moex")].price == Decimal("286.24000000")
    assert rows[("XAU", "guldvegt")].price == Decimal("7500.00000000")
    assert rows[("XAU:BULLION:10", "guldvegt")].price == Decimal("7100.00000000")
    assert rows[("XAU:BULLION:20", "guldvegt")].price == Decimal("7500.00000000")
    assert rows[("XAU:COIN:15.55", "guldvegt")].price == Decimal("195000.00000000")
    assert rows[("XAU:BULLION:10", "guldvegt")].instrument_type == "metal"
    assert rows[("USD", "cbr")].instrument_type == "currency"
    assert rows[("USD", "cbr")].currency == "RUB"
    assert rows[("USD", "cbr")].price == Decimal("80.00000000")


def test_refresh_is_idempotent_within_a_day(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    backend_scope: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="SBER", ticker="SBER")
    _stub_providers(monkeypatch)

    assert _refresh().stored == 1
    second = _refresh()
    assert second.stored == 0
    assert second.rates == 0


def test_manual_quote_is_not_overwritten(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    backend_scope: Any,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="SBER", ticker="SBER")
    _stub_providers(monkeypatch)

    client.post(
        "/prices",
        headers=admin,
        json={
            "instrument": "SBER",
            "instrumentType": "ticker",
            "price": 999,
            "priceDate": TRADE_DATE.isoformat(),
        },
    )

    result = _refresh()
    assert result.stored == 0
    assert result.skipped_manual == 1

    price = db_session.execute(
        select(Price).where(Price.instrument == "SBER")
    ).scalar_one()
    assert price.source == "manual"
    assert price.price == Decimal("999.00000000")


def test_provider_failure_does_not_abort_the_run(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    backend_scope: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="BROKEN", ticker="BROKEN")
    asset_factory(name="SBER", ticker="SBER")

    def failing_moex(identifier: str, **_: Any) -> PriceQuote | None:
        if identifier == "BROKEN":
            raise TimeoutError("upstream is down")
        return PriceQuote(Decimal("286.24"), "RUB", "moex")

    monkeypatch.setattr("app.jobs.prices.moex.fetch_quote", failing_moex)
    def rates_stub(**_: Any) -> CbrRates:
        return CbrRates(date=TRADE_DATE, rates={"RUB": Decimal(1)})

    monkeypatch.setattr("app.jobs.prices.cbr.fetch_rates", rates_stub)

    result = _refresh()
    assert result.stored == 1
    assert result.failed == 1


def test_refresh_routes_metal_forms_to_their_price_sources(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    backend_scope: Any,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(
        name="Paper gold",
        assetClassId=5,
        unit="g",
        metalCode="XAU",
        metalForm="PAPER",
        ticker="GLDRUB_TOM",
    )
    asset_factory(
        name="Gold coin",
        assetClassId=5,
        unit="coin",
        metalCode="XAU",
        metalForm="COIN",
        coinWeight=15.55,
    )

    def moex_quote(identifier: str, **_: Any) -> PriceQuote | None:
        if identifier == "GLDRUB_TOM":
            return PriceQuote(Decimal("7100"), "RUB", "moex")
        return None

    def unexpected_bullion(*_: Any, **__: Any) -> list[BullionQuote]:
        raise AssertionError("coins must not be priced through bullion quotes")

    def coin_quotes(*, base_url: str, fetcher: Any) -> list[CoinQuote]:
        return [
            CoinQuote(
                "Георгий Победоносец", "ВТБ", Decimal("15.55"), Decimal("195000"), "RUB"
            )
        ]

    def rates_stub(**_: Any) -> CbrRates:
        return CbrRates(date=TRADE_DATE, rates={"RUB": Decimal(1)})

    monkeypatch.setattr("app.jobs.prices.moex.fetch_quote", moex_quote)
    monkeypatch.setattr(
        "app.jobs.prices.guldvegt.fetch_bullion_quotes", unexpected_bullion
    )
    monkeypatch.setattr("app.jobs.prices.guldvegt.fetch_coin_quotes", coin_quotes)
    monkeypatch.setattr("app.jobs.prices.cbr.fetch_rates", rates_stub)

    result = _refresh()
    assert result.instruments == 2
    assert result.stored == 2
    assert result.failed == 0

    rows = db_session.execute(select(Price).order_by(Price.instrument)).scalars().all()
    assert [(row.instrument, row.instrument_type, row.source) for row in rows] == [
        ("GLDRUB_TOM", "ticker", "moex"),
        ("XAU:COIN:15.55", "metal", "guldvegt"),
    ]

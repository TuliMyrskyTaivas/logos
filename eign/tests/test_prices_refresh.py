"""On-demand MOEX quote refresh tests."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.marketdata.base import PriceQuote
from app.marketdata.guldvegt import BullionQuote, CoinQuote
from app.models import Price


def _refresh(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    response = client.post("/prices/refresh", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_refresh_updates_only_open_assets_with_ticker_or_isin(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="SBER", ticker="SBER", quantity=10)
    asset_factory(name="ROSN", isin="RU000A0J2Q06", quantity=5)
    asset_factory(name="No identifier", quantity=10)
    asset_factory(
        name="Paper gold",
        assetClassId=5,
        unit="g",
        metalCode="XAU",
        metalForm="PAPER",
        ticker="GLDRUB_TOM",
        quantity=1,
    )
    asset_factory(name="Closed", isin="RU0009029540", quantity=0)

    calls: list[str] = []

    def moex_quote(identifier: str, **_: Any) -> PriceQuote:
        calls.append(identifier)
        return PriceQuote(Decimal("100"), "RUB", "moex")

    monkeypatch.setattr("app.jobs.prices.moex.fetch_quote", moex_quote)

    result = _refresh(client, admin)

    assert result["asOf"] == date.today().isoformat()
    assert result["instruments"] == 3
    assert result["stored"] == 3
    assert result["skippedManual"] == 0
    assert result["failed"] == 0
    assert sorted(calls) == ["GLDRUB_TOM", "RU000A0J2Q06", "SBER"]

    prices = db_session.execute(select(Price).order_by(Price.instrument)).scalars().all()
    assert [(row.instrument, row.instrument_type, row.source) for row in prices] == [
        ("GLDRUB_TOM", "ticker", "moex"),
        ("RU000A0J2Q06", "isin", "moex"),
        ("SBER", "ticker", "moex"),
    ]
    assert all(row.price_date == date.today() for row in prices)


def test_refresh_fetches_moex_quotes_in_parallel(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="SBER", ticker="SBER", quantity=10)
    asset_factory(name="GAZP", ticker="GAZP", quantity=10)
    barrier = threading.Barrier(2)

    def moex_quote(identifier: str, **_: Any) -> PriceQuote:
        barrier.wait(timeout=5)
        return PriceQuote(Decimal("100"), "RUB", "moex")

    monkeypatch.setattr("app.jobs.prices.moex.fetch_quote", moex_quote)

    result = _refresh(client, admin)

    assert result["stored"] == 2
    assert result["failed"] == 0


def test_refresh_keeps_same_day_manual_quote(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="SBER", ticker="SBER", quantity=10)
    manual = client.post(
        "/prices",
        headers=admin,
        json={"instrument": "SBER", "instrumentType": "ticker", "price": 999},
    )
    assert manual.status_code == 201, manual.text

    monkeypatch.setattr(
        "app.jobs.prices.moex.fetch_quote",
        lambda identifier, **_: PriceQuote(Decimal("286"), "RUB", "moex"),
    )

    result = _refresh(client, admin)

    assert result["stored"] == 0
    assert result["skippedManual"] == 1
    prices = db_session.execute(select(Price)).scalars().all()
    assert len(prices) == 1
    assert prices[0].source == "manual"
    assert prices[0].price == Decimal("999")


def test_refresh_updates_repeated_click_same_day(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="SBER", ticker="SBER", quantity=10)
    current = Decimal("100")

    def moex_quote(identifier: str, **_: Any) -> PriceQuote:
        return PriceQuote(current, "RUB", "moex")

    monkeypatch.setattr("app.jobs.prices.moex.fetch_quote", moex_quote)

    assert _refresh(client, admin)["stored"] == 1
    current = Decimal("105")
    assert _refresh(client, admin)["stored"] == 1

    prices = db_session.execute(select(Price)).scalars().all()
    assert len(prices) == 1
    assert prices[0].price == Decimal("105")


def test_refresh_provider_failure_does_not_abort_others(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset_factory(name="SBER", ticker="SBER", quantity=10)
    asset_factory(name="BROKEN", ticker="BROKEN", quantity=10)

    def moex_quote(identifier: str, **_: Any) -> PriceQuote | None:
        if identifier == "BROKEN":
            raise TimeoutError("upstream is down")
        return PriceQuote(Decimal("286"), "RUB", "moex")

    monkeypatch.setattr("app.jobs.prices.moex.fetch_quote", moex_quote)

    result = _refresh(client, admin)

    assert result["stored"] == 1
    assert result["failed"] == 1


def test_refresh_fetches_bullion_and_coin_quotes_from_guldvegt(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bullion = asset_factory(
        name="Золотые слитки",
        assetClassId=5,
        unit="g",
        metalCode="XAU",
        metalForm="BULLION",
    )
    for weight in (10, 20):
        trade = client.post(
            "/trades",
            headers=admin,
            json={
                "assetId": bullion["id"],
                "tradeType": "BUY",
                "tradeDate": "2026-01-15",
                "quantity": weight,
                "price": 6500,
                "createCashSettlement": False,
            },
        )
        assert trade.status_code == 201, trade.text
    asset_factory(
        name="Золотые монеты 1/2 oz",
        assetClassId=5,
        unit="coin",
        metalCode="XAU",
        metalForm="COIN",
        coinWeight=15.55,
        quantity=2,
    )

    def bullion_quotes(*, base_url: str, fetcher: Any) -> list[BullionQuote]:
        return [
            BullionQuote("gold", Decimal("10"), Decimal("70000"), "RUB"),
            BullionQuote("gold", Decimal("10"), Decimal("71000"), "RUB"),
            BullionQuote("gold", Decimal("20"), Decimal("150000"), "RUB"),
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

    monkeypatch.setenv("EIGN_GULDVEGT_SECRET", "test-secret")
    monkeypatch.setattr(
        "app.jobs.prices.guldvegt.fetch_bullion_quotes", bullion_quotes
    )
    monkeypatch.setattr("app.jobs.prices.guldvegt.fetch_coin_quotes", coin_quotes)

    result = _refresh(client, admin)

    assert result["instruments"] == 4
    assert result["stored"] == 4
    assert result["failed"] == 0

    prices = db_session.execute(select(Price).order_by(Price.instrument)).scalars().all()
    assert [(row.instrument, row.price) for row in prices] == [
        ("XAU", Decimal("7500.00000000")),
        ("XAU:BULLION:10", Decimal("7100.00000000")),
        ("XAU:BULLION:20", Decimal("7500.00000000")),
        ("XAU:COIN:15.55", Decimal("195000.00000000")),
    ]
    assert all(row.source == "guldvegt" for row in prices)

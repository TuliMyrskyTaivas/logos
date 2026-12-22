"""On-demand MOEX quote refresh tests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.marketdata.base import PriceQuote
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
        name="Gold",
        assetClassId=5,
        unit="g",
        metalCode="XAU",
        metalForm="BULLION",
        quantity=1,
    )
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

    monkeypatch.setattr("app.routers.prices.moex.fetch_quote", moex_quote)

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
        "app.routers.prices.moex.fetch_quote",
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

    monkeypatch.setattr("app.routers.prices.moex.fetch_quote", moex_quote)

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

    monkeypatch.setattr("app.routers.prices.moex.fetch_quote", moex_quote)

    result = _refresh(client, admin)

    assert result["stored"] == 1
    assert result["failed"] == 1

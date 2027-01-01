"""API tests of the retrospective valuation backfill."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CorporateAction, Price, Trade, User, Valuation, ValuationItem


class BackfillFetcher:
    """Routes MOEX/CBR requests to small recorded payloads."""

    def __init__(
        self,
        *,
        isin: str,
        secid: str,
        history: list[dict[str, Any]],
        currency: str = "RUB",
        cbr_xml: str | None = None,
    ) -> None:
        self.isin = isin
        self.secid = secid
        self.history = history
        self.currency = currency
        self.cbr_xml = cbr_xml
        self.calls: list[str] = []

    def __call__(self, url: str) -> str:
        self.calls.append(url)
        if "iss/securities.json?q=" in url:
            if f"q={self.isin}" in url or "q=SBER" in url:
                return json.dumps(
                    {
                        "securities": {
                            "columns": ["secid", "isin", "is_traded"],
                            "data": [[self.secid, self.isin, 1]],
                        }
                    }
                )
            return json.dumps(
                {"securities": {"columns": ["secid", "isin", "is_traded"], "data": []}}
            )
        if f"/iss/securities/{self.secid}.json" in url:
            return json.dumps(
                {
                    "boards": {
                        "columns": [
                            "secid",
                            "boardid",
                            "market",
                            "engine",
                            "is_traded",
                            "is_primary",
                            "currencyid",
                            "unit",
                        ],
                        "data": [
                            [
                                self.secid,
                                "TQBR",
                                "shares",
                                "stock",
                                1,
                                1,
                                self.currency,
                                "M",
                            ]
                        ],
                    },
                    "description": {
                        "columns": ["name", "title", "value"],
                        "data": [],
                    },
                }
            )
        if "only=history" in url:
            return json.dumps(
                {
                    "history": {
                        "columns": ["TRADEDATE", "CLOSE", "LEGALCLOSEPRICE"],
                        "data": [
                            [row["date"], row["close"], row["close"]]
                            for row in self.history
                        ],
                    }
                }
            )
        if "XML_daily" in url:
            if self.cbr_xml is None:
                raise AssertionError("CBR should not be requested for a RUB portfolio")
            return self.cbr_xml
        raise AssertionError(f"unexpected URL: {url}")


def _add_snapshot(
    db_session: Session, login: str, day: date, total: str, created_by: str = "backend"
) -> None:
    user = db_session.execute(
        select(User).where(User.login == login)
    ).scalar_one()
    db_session.add(
        Valuation(
            owner_id=user.id,
            valuation_date=day,
            total_value=Decimal(total),
            currency="RUB",
            created_by=created_by,
        )
    )
    db_session.flush()


def _add_trade(
    client: TestClient,
    headers: dict[str, str],
    asset_id: int,
    *,
    trade_type: str,
    trade_date: str,
    quantity: float,
    price: float,
) -> None:
    response = client.post(
        "/trades",
        headers=headers,
        json={
            "assetId": asset_id,
            "tradeType": trade_type,
            "tradeDate": trade_date,
            "quantity": quantity,
            "price": price,
            "createCashSettlement": False,
        },
    )
    assert response.status_code == 201, response.text


def test_backfill_stores_monthly_snapshots_on_last_trading_day(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: Any,
) -> None:
    isin = "RU0009029540"
    sber = asset_factory(name="SBER", isin=isin)
    no_isin = asset_factory(name="NOISIN", ticker="NOISIN")
    _add_trade(
        client, admin, sber["id"], trade_type="BUY", trade_date="2021-06-01",
        quantity=2, price=150,
    )
    _add_trade(
        client, admin, sber["id"], trade_type="BUY", trade_date="2022-01-10",
        quantity=10, price=200,
    )
    _add_trade(
        client, admin, no_isin["id"], trade_type="BUY", trade_date="2022-01-10",
        quantity=5, price=100,
    )
    client.get("/auth/me", headers=admin)
    _add_snapshot(db_session, "alice", date(2022, 1, 1), "999")

    fetcher = BackfillFetcher(
        isin=isin,
        secid="SBER",
        history=[
            {"date": "2022-01-14", "close": 250},
            {"date": "2022-01-31", "close": 260},
            {"date": "2022-02-15", "close": 265},
            {"date": "2022-02-28", "close": 270},
        ],
    )
    monkeypatch.setattr("app.backfill.make_fetcher", lambda timeout: fetcher)

    response = client.post(
        "/valuations/backfill",
        headers=admin,
        json={
            "dateFrom": "2022-01-01",
            "dateTo": "2022-02-28",
            "positions": [{"assetId": sber["id"], "closingQuantity": 12}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["valuationDate"] for item in body["snapshots"]] == [
        "2022-01-31",
        "2022-02-28",
    ]
    assert [item["totalValue"] for item in body["snapshots"]] == [3120.0, 3240.0]
    assert body["created"] == 2
    assert body["updated"] == 0
    assert body["replaced"] == 1
    assert body["pricesStored"] == 2
    assert body["ratesStored"] == 0
    assert body["skippedAssets"] == [
        {
            "assetId": no_isin["id"],
            "name": "NOISIN",
            "isin": None,
            "reason": "no_isin",
        }
    ]

    snapshots = db_session.execute(
        select(Valuation).order_by(Valuation.valuation_date)
    ).scalars().all()
    assert [item.valuation_date for item in snapshots] == [
        date(2022, 1, 31),
        date(2022, 2, 28),
    ]
    assert [item.total_value for item in snapshots] == [
        Decimal("3120"),
        Decimal("3240"),
    ]
    assert all(item.created_by == "backfill" for item in snapshots)
    assert len(db_session.execute(select(ValuationItem)).scalars().all()) == 2

    prices = db_session.execute(
        select(Price).where(Price.source == "moex").order_by(Price.price_date)
    ).scalars().all()
    assert [(item.instrument, item.price_date, item.price) for item in prices] == [
        (isin, date(2022, 1, 31), Decimal("260")),
        (isin, date(2022, 2, 28), Decimal("270")),
    ]


def test_backfill_stops_at_the_last_month_with_a_positive_quantity(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    monkeypatch: Any,
) -> None:
    isin = "RU0009029540"
    asset = asset_factory(name="SBER", isin=isin)
    _add_trade(
        client, admin, asset["id"], trade_type="BUY", trade_date="2022-01-10",
        quantity=10, price=100,
    )
    _add_trade(
        client, admin, asset["id"], trade_type="SELL", trade_date="2022-02-10",
        quantity=10, price=120,
    )
    client.get("/auth/me", headers=admin)

    fetcher = BackfillFetcher(
        isin=isin,
        secid="SBER",
        history=[
            {"date": "2022-01-31", "close": 100},
            {"date": "2022-02-28", "close": 110},
            {"date": "2022-03-31", "close": 120},
        ],
    )
    monkeypatch.setattr("app.backfill.make_fetcher", lambda timeout: fetcher)

    response = client.post(
        "/valuations/backfill",
        headers=admin,
        json={
            "dateFrom": "2022-01-01",
            "dateTo": "2022-03-31",
            "positions": [{"assetId": asset["id"], "closingQuantity": 0}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["valuationDate"] for item in body["snapshots"]] == ["2022-01-31"]
    assert body["snapshots"][0]["totalValue"] == 1000.0


def test_backfill_converts_foreign_prices_with_historical_cbr_rates(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: Any,
) -> None:
    isin = "US0000000001"
    asset = asset_factory(name="FOREIGN", isin=isin, currency="USD")
    _add_trade(
        client, admin, asset["id"], trade_type="BUY", trade_date="2022-01-10",
        quantity=2, price=10,
    )
    client.get("/auth/me", headers=admin)

    cbr_xml = """<?xml version="1.0" encoding="windows-1251"?>
    <ValCurs Date="31.01.2022" name="Foreign Currency Market">
      <Valute ID="R01235">
        <NumCode>840</NumCode>
        <CharCode>USD</CharCode>
        <Nominal>1</Nominal>
        <Name>Доллар США</Name>
        <Value>77,7730</Value>
      </Valute>
    </ValCurs>"""
    fetcher = BackfillFetcher(
        isin=isin,
        secid="FOREIGN",
        currency="USD",
        cbr_xml=cbr_xml,
        history=[{"date": "2022-01-31", "close": 10}],
    )
    monkeypatch.setattr("app.backfill.make_fetcher", lambda timeout: fetcher)

    response = client.post(
        "/valuations/backfill",
        headers=admin,
        json={
            "dateFrom": "2022-01-01",
            "dateTo": "2022-01-31",
            "positions": [{"assetId": asset["id"], "closingQuantity": 2}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["snapshots"][0]["totalValue"] == 1555.46
    assert body["pricesStored"] == 1
    assert body["ratesStored"] == 1
    assert any("date_req=31/01/2022" in url for url in fetcher.calls)

    rate = db_session.execute(
        select(Price).where(Price.instrument == "USD", Price.source == "cbr")
    ).scalar_one()
    assert rate.instrument_type == "currency"
    assert rate.price_date == date(2022, 1, 31)
    assert rate.price == Decimal("77.773")


def test_backfill_applies_split_and_skips_split_credit(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: Any,
) -> None:
    isin = "RU000A0HL5M1"
    asset = asset_factory(name="NOVABEV", isin=isin)
    _add_trade(
        client, admin, asset["id"], trade_type="BUY", trade_date="2022-01-10",
        quantity=10, price=1000,
    )
    client.get("/auth/me", headers=admin)
    user = db_session.execute(select(User).where(User.login == "alice")).scalar_one()
    action = CorporateAction(
        asset_id=asset["id"],
        action_type="SPLIT",
        effective_date=date(2022, 2, 15),
        ratio_from=Decimal(1),
        ratio_to=Decimal(8),
    )
    db_session.add(action)
    db_session.flush()
    db_session.add(
        Trade(
            owner_id=user.id,
            asset_id=asset["id"],
            trade_type="BUY",
            trade_date=date(2022, 3, 1),
            quantity=Decimal(70),
            price=Decimal(10),
            fee=Decimal(0),
            currency="RUB",
            trade_role="SPLIT_CREDIT",
            affects_quantity=False,
            affects_cash_flow=False,
            corporate_action_id=action.id,
            note="split credit",
        )
    )
    db_session.flush()

    fetcher = BackfillFetcher(
        isin=isin,
        secid="NOVABEV",
        history=[
            {"date": "2022-01-31", "close": 1000},
            {"date": "2022-02-28", "close": 125},
        ],
    )
    monkeypatch.setattr("app.backfill.make_fetcher", lambda timeout: fetcher)

    response = client.post(
        "/valuations/backfill",
        headers=admin,
        json={
            "dateFrom": "2022-01-01",
            "dateTo": "2022-02-28",
            "positions": [{"assetId": asset["id"], "closingQuantity": 80}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["totalValue"] for item in body["snapshots"]] == [10000.0, 10000.0]


def test_backfill_validates_the_position_owner(
    client: TestClient,
    admin: dict[str, str],
) -> None:
    response = client.post(
        "/valuations/backfill",
        headers=admin,
        json={
            "dateFrom": "2022-01-01",
            "dateTo": "2022-12-31",
            "positions": [{"assetId": 999999, "closingQuantity": 1}],
        },
    )
    assert response.status_code == 404


def _add_cash_trade(
    client: TestClient,
    headers: dict[str, str],
    asset_id: int,
    *,
    trade_type: str = "BUY",
    trade_date: str,
    amount: float,
) -> None:
    response = client.post(
        "/trades",
        headers=headers,
        json={
            "assetId": asset_id,
            "tradeType": trade_type,
            "tradeDate": trade_date,
            "amount": amount,
        },
    )
    assert response.status_code == 201, response.text


def test_backfill_includes_cash_position_without_isin(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: Any,
) -> None:
    isin = "RU0009029540"
    sber = asset_factory(name="SBER", isin=isin)
    cash = cash_factory(name="Cash RUB")
    _add_trade(
        client, admin, sber["id"], trade_type="BUY", trade_date="2022-01-10",
        quantity=10, price=200,
    )
    _add_cash_trade(
        client, admin, cash["id"], trade_date="2022-01-10", amount=5000
    )
    client.get("/auth/me", headers=admin)

    fetcher = BackfillFetcher(
        isin=isin,
        secid="SBER",
        history=[{"date": "2022-01-31", "close": 250}],
    )
    monkeypatch.setattr("app.backfill.make_fetcher", lambda timeout: fetcher)

    response = client.post(
        "/valuations/backfill",
        headers=admin,
        json={
            "dateFrom": "2022-01-01",
            "dateTo": "2022-01-31",
            "positions": [
                {"assetId": sber["id"], "closingQuantity": 10},
                {"assetId": cash["id"], "closingQuantity": 5000},
            ],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["totalValue"] for item in body["snapshots"]] == [7500.0]
    assert body["skippedAssets"] == []
    assert body["pricesStored"] == 1

    snapshot = db_session.execute(
        select(Valuation).order_by(Valuation.valuation_date)
    ).scalar_one()
    items = {
        item.asset_class_id: item.value
        for item in db_session.execute(
            select(ValuationItem).where(
                ValuationItem.valuation_id == snapshot.id
            )
        ).scalars()
    }
    assert items[1] == Decimal("2500")
    assert items[4] == Decimal("5000")


def test_backfill_keeps_months_with_only_cash(
    client: TestClient,
    admin: dict[str, str],
    cash_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: Any,
) -> None:
    cash = cash_factory(name="Cash RUB")
    _add_cash_trade(
        client, admin, cash["id"], trade_date="2022-01-10", amount=5000
    )
    _add_cash_trade(
        client,
        admin,
        cash["id"],
        trade_type="SELL",
        trade_date="2022-02-10",
        amount=1000,
    )
    client.get("/auth/me", headers=admin)

    fetcher = BackfillFetcher(
        isin="RU0009029540",
        secid="SBER",
        history=[
            {"date": "2022-01-31", "close": 100},
            {"date": "2022-02-28", "close": 100},
            {"date": "2022-03-31", "close": 100},
        ],
    )
    monkeypatch.setattr("app.backfill.make_fetcher", lambda timeout: fetcher)

    response = client.post(
        "/valuations/backfill",
        headers=admin,
        json={
            "dateFrom": "2022-01-01",
            "dateTo": "2022-03-31",
            "positions": [{"assetId": cash["id"], "closingQuantity": 4000}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["valuationDate"] for item in body["snapshots"]] == [
        "2022-01-31",
        "2022-02-28",
        "2022-03-31",
    ]
    assert [item["totalValue"] for item in body["snapshots"]] == [
        5000.0,
        4000.0,
        4000.0,
    ]
    assert body["skippedAssets"] == []
    assert body["pricesStored"] == 0
    assert body["ratesStored"] == 0

    items = db_session.execute(select(ValuationItem)).scalars().all()
    assert len(items) == 3
    assert all(item.asset_class_id == 4 for item in items)
    assert [item.value for item in items] == [
        Decimal("5000"),
        Decimal("4000"),
        Decimal("4000"),
    ]


def test_backfill_converts_foreign_cash_with_cbr_rates(
    client: TestClient,
    admin: dict[str, str],
    cash_factory: Callable[..., dict[str, Any]],
    db_session: Session,
    monkeypatch: Any,
) -> None:
    cash = cash_factory(name="Cash USD", currency="USD", unit="RUB")
    _add_cash_trade(
        client, admin, cash["id"], trade_date="2022-01-10", amount=100
    )
    client.get("/auth/me", headers=admin)

    cbr_xml = """<?xml version="1.0" encoding="windows-1251"?>
    <ValCurs Date="31.01.2022" name="Foreign Currency Market">
      <Valute ID="R01235">
        <NumCode>840</NumCode>
        <CharCode>USD</CharCode>
        <Nominal>1</Nominal>
        <Name>Доллар США</Name>
        <Value>77,7730</Value>
      </Valute>
    </ValCurs>"""
    fetcher = BackfillFetcher(
        isin="RU0009029540",
        secid="SBER",
        history=[{"date": "2022-01-31", "close": 100}],
        cbr_xml=cbr_xml,
    )
    monkeypatch.setattr("app.backfill.make_fetcher", lambda timeout: fetcher)

    response = client.post(
        "/valuations/backfill",
        headers=admin,
        json={
            "dateFrom": "2022-01-01",
            "dateTo": "2022-01-31",
            "positions": [{"assetId": cash["id"], "closingQuantity": 100}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["snapshots"][0]["totalValue"] == 7777.3
    assert body["pricesStored"] == 0
    assert body["ratesStored"] == 1
    rate = db_session.execute(
        select(Price).where(Price.instrument == "USD", Price.source == "cbr")
    ).scalar_one()
    assert rate.price_date == date(2022, 1, 31)
    assert rate.price == Decimal("77.773")

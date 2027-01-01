"""Portfolio valuation tests: prices, currencies and aggregation."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient


def _summary(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    response = client.get("/portfolio/summary", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _trade(
    client: TestClient,
    headers: dict[str, str],
    asset_id: int,
    *,
    trade_type: str = "BUY",
    quantity: float = 10,
    price: float = 100,
    fee: float = 0,
    trade_date: str = "2025-01-15",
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
            "fee": fee,
            "createCashSettlement": False,
        },
    )
    assert response.status_code == 201, response.text


def test_summary_uses_the_manual_position_price(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(name="SBER", quantity=10, currentPrice=250)

    summary = _summary(client, admin)
    assert summary["baseCurrency"] == "RUB"
    assert summary["totalValue"] == 2500.0
    assert summary["unpricedCount"] == 0

    position = summary["positions"][0]
    assert position["priced"] is True
    assert position["price"] == 250
    assert position["priceSource"] == "manual"
    assert position["valueBase"] == 2500.0

    assert summary["byClass"] == [
        {
            "assetClassId": 1,
            "assetClassCode": "EQUITY",
            "value": 2500.0,
            "weight": 1.0,
        }
    ]


def test_manual_quote_overrides_the_position_price(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(name="SBER", ticker="SBER", quantity=10, currentPrice=250)

    created = client.post(
        "/prices",
        headers=admin,
        json={"instrument": "sber", "instrumentType": "ticker", "price": 300},
    )
    assert created.status_code == 201
    assert created.json()["instrument"] == "SBER"
    assert created.json()["source"] == "manual"

    position = _summary(client, admin)["positions"][0]
    assert position["price"] == 300
    assert position["priceSource"] == "manual"
    assert position["valueBase"] == 3000.0


def test_future_manual_price_is_rejected(
    client: TestClient, admin: dict[str, str]
) -> None:
    response = client.post(
        "/prices",
        headers=admin,
        json={
            "instrument": "SBER",
            "instrumentType": "ticker",
            "price": 300,
            "priceDate": "2999-01-01",
        },
    )
    assert response.status_code == 422


def test_cash_is_valued_at_face_value(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(name="RUB account", assetClassId=4, unit="RUB", quantity=5000)

    summary = _summary(client, admin)
    assert summary["totalValue"] == 5000.0
    assert summary["positions"][0]["priceSource"] == "cash"


def test_unpriced_position_is_reported(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(name="SBER", ticker="SBER")

    summary = _summary(client, admin)
    assert summary["totalValue"] == 0.0
    assert summary["unpricedCount"] == 1
    assert summary["byClass"] == []

    position = summary["positions"][0]
    assert position["priced"] is False
    assert position["unpricedReason"] == "no_price"
    assert position["valueBase"] is None


def test_position_without_instrument_is_reported_separately(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(name="Something")

    position = _summary(client, admin)["positions"][0]
    assert position["unpricedReason"] == "no_instrument"


def test_foreign_currency_requires_a_rate(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(
        name="AAPL", quantity=10, currency="USD", currentPrice=10
    )

    without_rate = _summary(client, admin)
    assert without_rate["unpricedCount"] == 1
    assert without_rate["positions"][0]["unpricedReason"] == "no_rate"
    assert without_rate["positions"][0]["value"] == 100.0

    rate = client.post(
        "/prices",
        headers=admin,
        json={"instrument": "USD", "instrumentType": "currency", "price": 80},
    )
    assert rate.status_code == 201

    with_rate = _summary(client, admin)
    assert with_rate["unpricedCount"] == 0
    assert with_rate["totalValue"] == 8000.0


def test_class_weights_and_aggregation(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(name="SBER", quantity=10, currentPrice=300)
    asset_factory(name="RUB account", assetClassId=4, unit="RUB", quantity=1000)

    summary = _summary(client, admin)
    assert summary["totalValue"] == 4000.0
    by_class = {item["assetClassCode"]: item for item in summary["byClass"]}
    assert by_class["EQUITY"]["value"] == 3000.0
    assert by_class["EQUITY"]["weight"] == 0.75
    assert by_class["CASH"]["value"] == 1000.0
    assert by_class["CASH"]["weight"] == 0.25


def test_metal_base_currency_converts_the_portfolio(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    """A base currency in grams of gold must use the metal quote, not only CBR."""
    asset_factory(name="SBER", quantity=100, currentPrice=400)
    rate = client.post(
        "/prices",
        headers=admin,
        json={"instrument": "XAU", "instrumentType": "metal", "price": 8000},
    )
    assert rate.status_code == 201

    updated = client.patch("/auth/me", headers=admin, json={"baseCurrency": "XAU"})
    assert updated.status_code == 200
    assert updated.json()["baseCurrency"] == "XAU"

    summary = _summary(client, admin)
    assert summary["baseCurrency"] == "XAU"
    assert summary["unpricedCount"] == 0
    assert summary["totalValue"] == 5.0
    assert summary["positions"][0]["valueBase"] == 5.0


def test_position_full_and_realized_returns(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    cash_factory()
    _trade(client, admin, asset["id"], quantity=20, price=100, fee=100)
    _trade(
        client,
        admin,
        asset["id"],
        trade_type="SELL",
        quantity=5,
        price=210,
        fee=10,
        trade_date="2025-02-15",
    )
    income = client.post(
        "/income",
        headers=admin,
        json={
            "assetId": asset["id"],
            "month": "2025-03-10",
            "incomeType": "dividend",
            "actualAmount": 100,
        },
    )
    assert income.status_code == 201, income.text

    position = _summary(client, admin)["positions"][0]
    assert position["fullReturnBase"] == 2190.0
    assert position["fullReturn"] == round(2190 / 2100, 6)
    assert position["realizedReturnBase"] == 515.0
    assert position["realizedReturn"] == round(515 / 525, 6)


def test_returns_merge_across_custodians_and_exclude_unpriced_open_value(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    first = asset_factory(name="ROSN", ticker="ROSN", custodian="Broker A")
    second = asset_factory(name="ROSN", ticker="ROSN", custodian="Broker B")
    cash_factory(name="Cash A", custodian="Broker A")
    cash_factory(name="Cash B", custodian="Broker B")
    _trade(client, admin, first["id"], quantity=10, price=100)
    _trade(client, admin, second["id"], quantity=30, price=300)
    for asset in (first, second):
        updated = client.patch(
            f"/assets/{asset['id']}", headers=admin, json={"currentPrice": 200}
        )
        assert updated.status_code == 200, updated.text
    for asset, amount in ((first, 50), (second, 25)):
        income = client.post(
            "/income",
            headers=admin,
            json={
                "assetId": asset["id"],
                "month": "2025-03-10",
                "incomeType": "dividend",
                "actualAmount": amount,
            },
        )
        assert income.status_code == 201, income.text

    position = _summary(client, admin)["positions"][0]
    assert position["fullReturnBase"] == -1925.0
    assert position["fullReturn"] == round(-1925 / 10000, 6)
    assert position["realizedReturnBase"] == 75.0
    assert position["realizedReturn"] == round(75 / 10000, 6)

    cleared = client.patch(
        f"/assets/{first['id']}", headers=admin, json={"currentPrice": None}
    )
    assert cleared.status_code == 200
    no_price = _summary(client, admin)["positions"][0]
    assert no_price["fullReturn"] is None
    assert no_price["fullReturnBase"] is None
    assert no_price["realizedReturnBase"] == 75.0


def test_income_without_sales_shows_income_based_realized_return(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    cash_factory()
    _trade(client, admin, asset["id"], quantity=10, price=100)
    updated = client.patch(
        f"/assets/{asset['id']}", headers=admin, json={"currentPrice": 150}
    )
    assert updated.status_code == 200
    income = client.post(
        "/income",
        headers=admin,
        json={
            "assetId": asset["id"],
            "month": "2025-03-10",
            "incomeType": "dividend",
            "actualAmount": 100,
        },
    )
    assert income.status_code == 201, income.text

    position = _summary(client, admin)["positions"][0]
    assert position["fullReturnBase"] == 600.0
    assert position["fullReturn"] == 0.6
    assert position["realizedReturnBase"] == 100.0
    assert position["realizedReturn"] == 0.1


def test_returns_use_manual_average_price_and_convert_profit_to_base(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(
        name="AAPL",
        currency="USD",
        quantity=10,
        avgPurchasePrice=10,
        currentPrice=12,
    )

    without_rate = _summary(client, admin)["positions"][0]
    assert without_rate["fullReturn"] == 0.2
    assert without_rate["fullReturnBase"] is None

    rate = client.post(
        "/prices",
        headers=admin,
        json={"instrument": "USD", "instrumentType": "currency", "price": 80},
    )
    assert rate.status_code == 201
    with_rate = _summary(client, admin)["positions"][0]
    assert with_rate["fullReturnBase"] == 1600.0
    assert with_rate["realizedReturn"] is None


def test_identical_positions_at_different_custodians_merge_in_summary(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    first = asset_factory(
        name="ROSN",
        ticker="ROSN",
        custodian="Broker A",
        quantity=10,
        avgPurchasePrice=100,
        currentPrice=200,
    )
    second = asset_factory(
        name="ROSN",
        ticker="ROSN",
        custodian="Broker B",
        quantity=30,
        avgPurchasePrice=300,
        currentPrice=200,
    )

    summary = _summary(client, admin)
    assert summary["totalValue"] == 8000.0
    assert summary["unpricedCount"] == 0
    assert len(summary["positions"]) == 1

    position = summary["positions"][0]
    assert position["quantity"] == 40
    assert position["valueBase"] == 8000.0
    assert position["avgPurchasePrice"] == 250.0
    assert position["custodians"] == ["Broker A", "Broker B"]
    assert sorted(position["assetIds"]) == sorted([first["id"], second["id"]])


def test_coins_of_different_weights_stay_separate_in_summary(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(
        name="Георгий Победоносец",
        assetClassId=5,
        unit="coin",
        metalCode="XAU",
        metalForm="COIN",
        coinWeight=7.78,
        custodian="Broker A",
        quantity=1,
        currentPrice=50000,
    )
    asset_factory(
        name="Георгий Победоносец",
        assetClassId=5,
        unit="coin",
        metalCode="XAU",
        metalForm="COIN",
        coinWeight=15.55,
        custodian="Broker B",
        quantity=1,
        currentPrice=100000,
    )

    summary = _summary(client, admin)
    assert summary["totalValue"] == 150000.0
    assert len(summary["positions"]) == 2


def test_coin_is_valued_by_its_weight_quote(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(
        name="Золотые монеты 1/2 oz",
        assetClassId=5,
        unit="coin",
        metalCode="XAU",
        metalForm="COIN",
        coinWeight=15.55,
        quantity=2,
    )
    quote = client.post(
        "/prices",
        headers=admin,
        json={
            "instrument": "XAU:COIN:15.55",
            "instrumentType": "metal",
            "price": 195000,
        },
    )
    assert quote.status_code == 201, quote.text

    summary = _summary(client, admin)
    assert summary["totalValue"] == 390000.0
    assert summary["positions"][0]["valueBase"] == 390000.0


def test_bullion_is_valued_by_open_bar_weights(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(
        name="Золотые слитки",
        assetClassId=5,
        unit="g",
        metalCode="XAU",
        metalForm="BULLION",
    )
    _trade(client, admin, asset["id"], quantity=10, price=6500)
    _trade(client, admin, asset["id"], quantity=20, price=6500)
    for instrument, price in (
        ("XAU:BULLION:10", 7000),
        ("XAU:BULLION:20", 7500),
    ):
        quote = client.post(
            "/prices",
            headers=admin,
            json={
                "instrument": instrument,
                "instrumentType": "metal",
                "price": price,
            },
        )
        assert quote.status_code == 201, quote.text

    summary = _summary(client, admin)
    assert summary["totalValue"] == 10 * 7000 + 20 * 7500
    position = summary["positions"][0]
    assert position["quantity"] == 30
    assert position["valueBase"] == 220000.0

    _trade(client, admin, asset["id"], quantity=10, price=8000, trade_type="SELL")
    after_sale = _summary(client, admin)
    assert after_sale["totalValue"] == 20 * 7500
    assert after_sale["positions"][0]["quantity"] == 20


def test_positions_page_keeps_different_custodians_separate(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(
        name="ROSN",
        ticker="ROSN",
        custodian="Broker A",
        quantity=10,
        avgPurchasePrice=100,
    )
    asset_factory(
        name="ROSN",
        ticker="ROSN",
        custodian="Broker B",
        quantity=30,
        avgPurchasePrice=300,
    )

    listed = client.get("/assets", headers=admin).json()
    assert len(listed) == 2
    assert [
        (asset["custodian"], asset["quantity"], asset["avgPurchasePrice"])
        for asset in listed
    ] == [
        ("Broker A", 10.0, 100.0),
        ("Broker B", 30.0, 300.0),
    ]


def test_cash_accounts_of_the_same_currency_merge_in_summary(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(
        name="RUB at Alfa",
        assetClassId=4,
        unit="RUB",
        currency="RUB",
        custodian="Alfa",
        quantity=1000,
    )
    asset_factory(
        name="RUB at Tinkoff",
        assetClassId=4,
        unit="RUB",
        currency="RUB",
        custodian="Tinkoff",
        quantity=2000,
    )

    summary = _summary(client, admin)
    assert summary["totalValue"] == 3000.0
    assert len(summary["positions"]) == 1

    position = summary["positions"][0]
    assert position["quantity"] == 3000.0
    assert position["custodians"] == ["Alfa", "Tinkoff"]
    assert position["priced"] is True


def test_foreign_cash_is_converted_to_base_currency(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
) -> None:
    asset_factory(
        name="USD account",
        assetClassId=4,
        unit="RUB",
        currency="USD",
        quantity=100,
    )
    without_rate = _summary(client, admin)
    assert without_rate["positions"][0]["priced"] is False
    assert without_rate["positions"][0]["unpricedReason"] == "no_rate"

    rate = client.post(
        "/prices",
        headers=admin,
        json={"instrument": "USD", "instrumentType": "currency", "price": 80},
    )
    assert rate.status_code == 201, rate.text
    summary = _summary(client, admin)
    assert summary["positions"][0]["priceSource"] == "cash"
    assert summary["positions"][0]["valueBase"] == 8000.0
    assert summary["totalValue"] == 8000.0
    assert summary["byClass"][0]["assetClassCode"] == "CASH"

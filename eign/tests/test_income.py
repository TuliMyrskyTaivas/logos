"""Income plan/fact tests: CRUD, monthly summary and its effect on analytics."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import User, Valuation


def _income(
    client: TestClient, headers: dict[str, str], **payload: Any
) -> Any:
    body: dict[str, Any] = {"month": "2026-01-15", "incomeType": "dividend"}
    body.update(payload)
    return client.post("/income", headers=headers, json=body)


def _summary(
    client: TestClient, headers: dict[str, str], year: int = 2026
) -> dict[str, Any]:
    response = client.get("/income/summary", headers=headers, params={"year": year})
    assert response.status_code == 200, response.text
    return response.json()


def test_create_list_update_delete(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="REIT A", assetClassId=3, unit="unit")
    cash_factory()

    created = _income(
        client,
        admin,
        assetId=asset["id"],
        incomeType="dividend",
        plannedAmount=1000,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["month"] == "2026-01-01"
    assert body["currency"] == "RUB"
    assert body["plannedAmount"] == 1000
    assert body["plannedAmountNet"] == 870
    assert body["actualAmount"] is None

    listed = client.get("/income", headers=admin).json()
    assert [row["id"] for row in listed] == [body["id"]]

    updated = client.patch(
        f"/income/{body['id']}", headers=admin, json={"actualAmount": 900, "note": "paid"}
    )
    assert updated.status_code == 200
    assert updated.json()["actualAmount"] == 900
    assert updated.json()["note"] == "paid"

    assert client.delete(f"/income/{body['id']}", headers=admin).status_code == 204
    assert client.get("/income", headers=admin).json() == []


def test_currency_defaults_to_position_currency(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="AAPL", currency="USD")
    created = _income(client, admin, assetId=asset["id"], plannedAmount=10)
    assert created.json()["currency"] == "USD"

    other = _income(client, admin, plannedAmount=5, incomeType="other")
    assert other.json()["currency"] == "RUB"


def test_income_requires_an_amount(client: TestClient, admin: dict[str, str]) -> None:
    response = _income(client, admin, incomeType="other")
    assert response.status_code == 422


def test_duplicate_income_is_rejected(
    client: TestClient, admin: dict[str, str]
) -> None:
    assert _income(client, admin, plannedAmount=100, incomeType="other").status_code == 201
    duplicate = _income(client, admin, plannedAmount=200, incomeType="other")
    assert duplicate.status_code == 409


def test_unknown_asset_is_rejected(
    client: TestClient, admin: dict[str, str]
) -> None:
    assert _income(client, admin, assetId=999, plannedAmount=100).status_code == 404


def test_income_is_isolated_between_users(
    client: TestClient,
    admin: dict[str, str],
    auth: Callable[..., dict[str, str]],
    asset_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    row = _income(client, admin, assetId=asset["id"], plannedAmount=100).json()
    client.post("/users", headers=admin, json={"login": "bob"})
    bob = auth("bob")

    assert client.get("/income", headers=bob).json() == []
    assert client.patch(
        f"/income/{row['id']}", headers=bob, json={"plannedAmount": 1}
    ).status_code == 404
    assert client.delete(f"/income/{row['id']}", headers=bob).status_code == 404
    assert _income(client, bob, assetId=asset["id"], plannedAmount=1).status_code == 404


def test_income_years_lists_distinct_years_newest_first(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    cash_factory()
    _income(client, admin, assetId=asset["id"], month="2023-05-10", actualAmount=100)
    _income(client, admin, assetId=asset["id"], month="2025-01-10", plannedAmount=200)
    _income(client, admin, assetId=asset["id"], month="2024-03-10", actualAmount=50)

    response = client.get("/income/years", headers=admin)
    assert response.status_code == 200, response.text
    assert response.json() == [2025, 2024, 2023]


def test_summary_groups_months_and_converts_currency(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    rub_asset = asset_factory(name="SBER")
    usd_asset = asset_factory(name="AAPL", currency="USD")
    cash_factory()

    _income(client, admin, assetId=rub_asset["id"], month="2026-01-10", plannedAmount=1000, actualAmount=900)
    _income(client, admin, assetId=rub_asset["id"], month="2026-02-10", incomeType="coupon", plannedAmount=500)
    _income(client, admin, assetId=usd_asset["id"], month="2026-02-20", plannedAmount=10)

    without_rate = _summary(client, admin)
    assert without_rate["unconvertedCount"] == 1
    assert without_rate["plannedYearToDate"] == 1305.0
    assert without_rate["actualYearToDate"] == 900.0

    rate = client.post(
        "/prices",
        headers=admin,
        json={"instrument": "USD", "instrumentType": "currency", "price": 80},
    )
    assert rate.status_code == 201

    with_rate = _summary(client, admin)
    assert with_rate["unconvertedCount"] == 0
    assert with_rate["plannedYearToDate"] == 2001.0
    months = {item["month"]: item for item in with_rate["months"]}
    assert months["2026-01-01"]["actualBase"] == 900.0
    assert months["2026-02-01"]["plannedBase"] == 1131.0
    assert months["2026-02-01"]["planCount"] == 2

    client.patch("/auth/me", headers=admin, json={"incomeTaxRate": 0.0})
    gross = _summary(client, admin)
    assert gross["plannedYearToDate"] == 2300.0
    months = {item["month"]: item for item in gross["months"]}
    assert months["2026-02-01"]["plannedBase"] == 1300.0


def test_dashboard_shows_year_to_date_income(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER", quantity=10, currentPrice=100)
    cash_factory()
    _income(
        client,
        admin,
        assetId=asset["id"],
        month=f"{date.today().year}-01-10",
        plannedAmount=1000,
        actualAmount=800,
    )

    summary = client.get("/portfolio/summary", headers=admin).json()
    assert summary["incomeYearToDate"] == 800.0
    assert summary["incomePlanYearToDate"] == 870.0


def test_income_is_included_in_performance(
    client: TestClient,
    admin: dict[str, str],
    cash_factory: Callable[..., dict[str, Any]],
    db_session: Session,
) -> None:
    client.get("/auth/me", headers=admin)
    cash_factory()
    user = db_session.query(User).filter(User.login == "alice").one()
    for day, total in (("2026-01-01", "1000"), ("2026-02-01", "1050")):
        db_session.add(
            Valuation(
                owner_id=user.id,
                valuation_date=date.fromisoformat(day),
                total_value=Decimal(total),
                currency="RUB",
                created_by="backend",
            )
        )
    db_session.flush()

    created = _income(
        client, admin, month="2026-01-05", actualAmount=50, incomeType="other"
    )
    assert created.status_code == 201, created.text

    body = client.get("/portfolio/performance", headers=admin).json()
    assert body["income"] == 50.0
    assert body["contributions"] == 0.0
    assert body["twr"] == 0.05
    assert body["simpleReturn"] == 0.05

def test_income_can_be_paged_filtered_and_sorted(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    _income(
        client,
        admin,
        assetId=asset["id"],
        month="2026-01-10",
        incomeType="dividend",
        plannedAmount=100,
        note="alpha",
    )
    _income(
        client,
        admin,
        assetId=asset["id"],
        month="2026-02-10",
        incomeType="coupon",
        plannedAmount=200,
        note="beta",
    )
    _income(
        client,
        admin,
        month="2026-03-10",
        incomeType="other",
        plannedAmount=300,
        note="portfolio",
    )

    page = client.get(
        "/income",
        headers=admin,
        params={"limit": 2, "offset": 1, "sortBy": "month", "sortDir": "asc"},
    )
    assert page.status_code == 200
    body = page.json()
    assert body["total"] == 3
    assert body["limit"] == 2
    assert body["offset"] == 1
    assert [row["month"] for row in body["items"]] == ["2026-02-01", "2026-03-01"]

    no_asset = client.get(
        "/income", headers=admin, params={"limit": 10, "offset": 0, "noAsset": "true"}
    ).json()
    assert no_asset["total"] == 1
    assert no_asset["items"][0]["assetId"] is None

    searched = client.get(
        "/income", headers=admin, params={"limit": 10, "offset": 0, "search": "beta"}
    ).json()
    assert searched["total"] == 1
    assert searched["items"][0]["note"] == "beta"


def test_actual_income_credits_linked_cash_account(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    cash = cash_factory(name="Cash RUB")

    created = _income(
        client,
        admin,
        assetId=asset["id"],
        month="2026-01-15",
        actualAmount=1000,
    )
    assert created.status_code == 201, created.text
    income_id = created.json()["id"]

    trades = client.get(
        "/trades", headers=admin, params={"assetId": cash["id"], "includeTechnical": "true"}
    ).json()
    assert len(trades) == 1
    credit = trades[0]
    assert credit["tradeRole"] == "INCOME_SETTLEMENT"
    assert credit["tradeType"] == "BUY"
    assert credit["quantity"] == 1000
    assert credit["price"] == 1
    assert credit["affectsCashFlow"] is False
    assert credit["linkedIncomeId"] == income_id
    assert credit["tradeDate"] == "2026-01-01"
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 1000

    updated = client.patch(
        f"/income/{income_id}",
        headers=admin,
        json={"actualAmount": 1200, "month": "2026-02-10"},
    )
    assert updated.status_code == 200, updated.text
    trades = client.get(
        "/trades", headers=admin, params={"assetId": cash["id"], "includeTechnical": "true"}
    ).json()
    assert len(trades) == 1
    assert trades[0]["quantity"] == 1200
    assert trades[0]["tradeDate"] == "2026-02-01"
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 1200

    cleared = client.patch(
        f"/income/{income_id}",
        headers=admin,
        json={"actualAmount": None, "plannedAmount": 500},
    )
    assert cleared.status_code == 200, cleared.text
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 0
    assert client.get(
        "/trades", headers=admin, params={"assetId": cash["id"], "includeTechnical": "true"}
    ).json() == []

    deleted = client.delete(f"/income/{income_id}", headers=admin)
    assert deleted.status_code == 204
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 0


def test_actual_income_requires_cash_account(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    response = _income(
        client, admin, assetId=asset["id"], actualAmount=100
    )
    assert response.status_code == 422
    assert "CASH" in response.json()["detail"]


def test_income_can_remove_actual_amount_from_cash(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    cash = cash_factory(name="Cash RUB")
    created = _income(
        client,
        admin,
        assetId=asset["id"],
        month="2026-01-15",
        plannedAmount=1000,
        actualAmount=500,
    )
    assert created.status_code == 201, created.text
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 500
    # Updating planned amount only keeps the existing cash credit.
    updated = client.patch(
        f"/income/{created.json()['id']}", headers=admin, json={"plannedAmount": 900}
    )
    assert updated.status_code == 200, updated.text
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 500
    # Removing the actual amount also removes the linked cash credit.
    removed = client.patch(
        f"/income/{created.json()['id']}", headers=admin, json={"actualAmount": None}
    )
    assert removed.status_code == 200, removed.text
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 0


def test_income_can_skip_automatic_cash_credit(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    cash = cash_factory(name="Cash RUB")
    created = _income(
        client,
        admin,
        assetId=asset["id"],
        month="2026-01-15",
        actualAmount=1000,
        creditCash=False,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["creditCash"] is False
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 0
    assert client.get(
        "/trades", headers=admin, params={"assetId": cash["id"], "includeTechnical": "true"}
    ).json() == []

    # Editing an imported/manual no-cash income must not create a cash credit.
    updated = client.patch(
        f"/income/{body['id']}",
        headers=admin,
        json={"note": "edited", "actualAmount": 1200},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["actualAmount"] == 1200
    assert updated.json()["creditCash"] is False
    assert client.get(f"/assets/{cash['id']}", headers=admin).json()["quantity"] == 0
    assert client.get(
        "/trades", headers=admin, params={"assetId": cash["id"], "includeTechnical": "true"}
    ).json() == []

    cash_asset_forbidden = client.patch(
        f"/income/{body['id']}",
        headers=admin,
        json={"cashAssetId": cash["id"]},
    )
    assert cash_asset_forbidden.status_code == 422

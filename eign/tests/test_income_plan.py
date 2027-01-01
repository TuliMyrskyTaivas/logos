"""Income plan tests: planning income and progress from actual income rows."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient


def _plan(
    client: TestClient,
    headers: dict[str, str],
    asset_id: int,
    **overrides: Any,
) -> Any:
    payload: dict[str, Any] = {
        "month": "2025-01-15",
        "incomeType": "dividend",
        "assetId": asset_id,
        "amountPerUnit": 10,
    }
    payload.update(overrides)
    return client.post("/income-plan", headers=headers, json=payload)


def _income(
    client: TestClient,
    headers: dict[str, str],
    asset_id: int,
    **overrides: Any,
) -> Any:
    payload: dict[str, Any] = {
        "month": "2025-01-15",
        "incomeType": "dividend",
        "assetId": asset_id,
        "actualAmount": 400,
    }
    payload.update(overrides)
    return client.post("/income", headers=headers, json=payload)


def _plans(client: TestClient, headers: dict[str, str], **params: Any) -> list[dict[str, Any]]:
    response = client.get("/income-plan", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_create_and_list_income_plans(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="ЗПИФ A", assetClassId=3, unit="unit", quantity=100)

    created = _plan(client, admin, asset["id"], month="2025-01-20")
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["month"] == "2025-01-01"
    assert body["assetId"] == asset["id"]
    assert body["incomeType"] == "dividend"
    assert body["currency"] == "RUB"
    assert body["amountPerUnit"] == 10
    assert body["taxRate"] == 0.13
    assert body["quantity"] == 100
    assert body["plannedGross"] == 1000
    assert body["plannedNet"] == 870
    assert body["filled"] == 0
    assert body["status"] == "planned"

    _plan(client, admin, asset["id"], month="2025-02-01", incomeType="coupon")
    assert [plan["month"] for plan in _plans(client, admin)] == [
        "2025-01-01",
        "2025-02-01",
    ]
    assert len(_plans(client, admin, month="2025-02-28")) == 1
    assert len(_plans(client, admin, assetId=asset["id"])) == 2
    assert len(_plans(client, admin, incomeType="coupon")) == 1

    changed_quantity = client.patch(
        f"/assets/{asset['id']}", headers=admin, json={"quantity": 200}
    )
    assert changed_quantity.status_code == 200
    updated_plan = _plans(client, admin)[0]
    assert updated_plan["quantity"] == 200
    assert updated_plan["plannedGross"] == 2000
    assert updated_plan["plannedNet"] == 1740


def test_income_plan_validation_and_uniqueness(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="ЗПИФ A", assetClassId=3, unit="unit", quantity=100)

    assert _plan(client, admin, asset["id"], amountPerUnit=0).status_code == 422
    assert _plan(client, admin, asset["id"], taxRate=1.1).status_code == 422
    assert _plan(client, admin, asset["id"], incomeType="rent").status_code == 422
    assert _plan(client, admin, 999).status_code == 404
    assert _plan(client, admin, asset["id"]).status_code == 201
    assert _plan(client, admin, asset["id"]).status_code == 409
    assert _plan(client, admin, asset["id"], incomeType="other").status_code == 201


def test_user_tax_rate_defaults_and_plan_override(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="ЗПИФ A", assetClassId=3, unit="unit", quantity=100)
    first = _plan(client, admin, asset["id"]).json()
    assert first["taxRate"] == 0.13

    changed = client.patch("/auth/me", headers=admin, json={"incomeTaxRate": 0.2})
    assert changed.status_code == 200
    assert changed.json()["incomeTaxRate"] == 0.2

    second = _plan(
        client, admin, asset["id"], month="2025-02-01", incomeType="coupon"
    ).json()
    assert second["taxRate"] == 0.2
    assert second["plannedNet"] == 800

    # A plan keeps its own rate after the user setting changes.
    assert _plans(client, admin)[0]["taxRate"] == 0.13

    overridden = client.patch(
        f"/income-plan/{second['id']}", headers=admin, json={"taxRate": 0.1}
    )
    assert overridden.status_code == 200
    assert overridden.json()["taxRate"] == 0.1
    assert overridden.json()["plannedNet"] == 900


def test_progress_uses_actual_income_with_same_currency(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(
        name="ЗПИФ A", assetClassId=3, unit="unit", currency="RUB", quantity=100
    )
    cash_factory()
    plan = _plan(client, admin, asset["id"], amountPerUnit=10).json()
    assert plan["plannedNet"] == 870

    created = _income(client, admin, asset["id"], actualAmount=400)
    assert created.status_code == 201
    partial = _plans(client, admin)[0]
    assert partial["filled"] == 400
    assert partial["status"] == "planned"

    assert (
        _income(
            client,
            admin,
            asset["id"],
            month="2025-02-01",
            actualAmount=1200,
        ).status_code
        == 201
    )
    assert _plans(client, admin)[0]["filled"] == 400

    updated = client.patch(
        f"/income/{created.json()['id']}", headers=admin, json={"actualAmount": 900}
    )
    assert updated.status_code == 200
    finished = _plans(client, admin)[0]
    assert finished["id"] == plan["id"]
    assert finished["filled"] == 900
    assert finished["status"] == "executed"

    usd_plan = _plan(
        client,
        admin,
        asset["id"],
        incomeType="coupon",
        amountPerUnit=10,
        currency="USD",
    ).json()
    assert _income(
        client,
        admin,
        asset["id"],
        incomeType="coupon",
        actualAmount=1200,
        currency="RUB",
    ).status_code == 201
    coupon = next(row for row in _plans(client, admin) if row["id"] == usd_plan["id"])
    assert coupon["filled"] == 0
    assert coupon["status"] == "planned"


def test_cancelled_income_plan_is_never_executed(
    client: TestClient,
    admin: dict[str, str],
    asset_factory: Callable[..., dict[str, Any]],
    cash_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="ЗПИФ A", assetClassId=3, unit="unit", quantity=100)
    cash_factory()
    plan = _plan(client, admin, asset["id"], amountPerUnit=10).json()
    _income(client, admin, asset["id"], actualAmount=1500)
    assert _plans(client, admin)[0]["status"] == "executed"

    cancelled = client.patch(
        f"/income-plan/{plan['id']}", headers=admin, json={"status": "cancelled"}
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["filled"] == 1500

    filtered = _plans(client, admin, status="cancelled")
    assert [row["id"] for row in filtered] == [plan["id"]]


def test_update_and_delete_income_plan(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="ЗПИФ A", assetClassId=3, unit="unit", quantity=100)
    other = asset_factory(
        name="ЗПИФ B", assetClassId=3, unit="unit", currency="USD", quantity=100
    )
    plan = _plan(client, admin, asset["id"], amountPerUnit=10).json()

    updated = client.patch(
        f"/income-plan/{plan['id']}",
        headers=admin,
        json={
            "month": "2025-02-10",
            "incomeType": "other",
            "assetId": other["id"],
            "amountPerUnit": 25,
            "taxRate": 0.2,
            "note": "fund model",
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["month"] == "2025-02-01"
    assert body["incomeType"] == "other"
    assert body["assetId"] == other["id"]
    assert body["amountPerUnit"] == 25
    assert body["taxRate"] == 0.2
    assert body["quantity"] == 100
    assert body["plannedGross"] == 2500
    assert body["plannedNet"] == 2000
    assert body["currency"] == "USD"
    assert body["note"] == "fund model"

    duplicate = _plan(client, admin, asset["id"], month="2025-03-01", incomeType="other")
    assert duplicate.status_code == 201
    conflict = client.patch(
        f"/income-plan/{duplicate.json()['id']}",
        headers=admin,
        json={"assetId": other["id"], "month": "2025-02-01", "incomeType": "other"},
    )
    assert conflict.status_code == 409

    assert client.delete(f"/income-plan/{plan['id']}", headers=admin).status_code == 204
    assert [row["id"] for row in _plans(client, admin)] == [duplicate.json()["id"]]
    assert client.delete(
        f"/income-plan/{duplicate.json()['id']}", headers=admin
    ).status_code == 204
    assert _plans(client, admin) == []
    assert client.delete(f"/income-plan/{plan['id']}", headers=admin).status_code == 404


def test_income_plan_is_included_in_income_summary(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="ЗПИФ A", assetClassId=3, unit="unit", quantity=100)
    plan = _plan(client, admin, asset["id"], amountPerUnit=10).json()

    summary = client.get(
        "/income/summary", headers=admin, params={"year": 2025}
    ).json()
    assert summary["plannedYearToDate"] == 870
    months = {item["month"]: item for item in summary["months"]}
    assert months["2025-01-01"]["plannedBase"] == 870

    # Manual plannedAmount for the same position/month/type is not double counted.
    assert (
        _income(
            client,
            admin,
            asset["id"],
            plannedAmount=500,
            actualAmount=None,
        ).status_code
        == 201
    )
    summary_with_fact_plan = client.get(
        "/income/summary", headers=admin, params={"year": 2025}
    ).json()
    assert summary_with_fact_plan["plannedYearToDate"] == 870

    assert (
        client.patch(
            f"/income-plan/{plan['id']}",
            headers=admin,
            json={"status": "cancelled"},
        ).status_code
        == 200
    )
    summary_after_cancel = client.get(
        "/income/summary", headers=admin, params={"year": 2025}
    ).json()
    assert summary_after_cancel["plannedYearToDate"] == 435


def test_income_plans_are_isolated_and_deleted_with_asset(
    client: TestClient,
    admin: dict[str, str],
    auth: Callable[..., dict[str, str]],
    asset_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="ЗПИФ A", assetClassId=3, unit="unit", quantity=100)
    plan = _plan(client, admin, asset["id"]).json()
    client.post("/users", headers=admin, json={"login": "bob"})
    bob = auth("bob")

    assert _plans(client, bob) == []
    assert client.patch(
        f"/income-plan/{plan['id']}", headers=bob, json={"amountPerUnit": 1}
    ).status_code == 404
    assert client.delete(f"/income-plan/{plan['id']}", headers=bob).status_code == 404

    assert client.delete(f"/assets/{asset['id']}", headers=admin).status_code == 204
    assert _plans(client, admin) == []

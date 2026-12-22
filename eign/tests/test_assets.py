"""Portfolio position (asset) CRUD tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from .conftest import METAL_CLASS_ID


def test_create_and_list_positions(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    sber = asset_factory(name="SBER", ticker="SBER")
    asset_factory(name="ОФЗ 26238", assetClassId=2, unit="bond", isin="RU000A1038V6")

    assert sber["quantity"] == 0
    assert sber["assetClassCode"] == "EQUITY"
    assert sber["currency"] == "RUB"

    listed = client.get("/assets", headers=admin)
    assert listed.status_code == 200
    assert [asset["name"] for asset in listed.json()] == ["SBER", "ОФЗ 26238"]
    assert listed.json()[1]["assetClassCode"] == "BOND"

    filtered = client.get("/assets", headers=admin, params={"assetClassId": 2})
    assert [asset["name"] for asset in filtered.json()] == ["ОФЗ 26238"]


def test_get_single_position(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="SBER")
    response = client.get(f"/assets/{asset['id']}", headers=admin)
    assert response.status_code == 200
    assert response.json()["name"] == "SBER"


def test_unknown_asset_class_is_rejected(
    client: TestClient, admin: dict[str, str]
) -> None:
    response = client.post(
        "/assets",
        headers=admin,
        json={"assetClassId": 999, "name": "SBER", "unit": "share"},
    )
    assert response.status_code == 409


def test_duplicate_name_is_rejected(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(name="SBER")
    response = client.post(
        "/assets",
        headers=admin,
        json={"assetClassId": 1, "name": "SBER", "unit": "share"},
    )
    assert response.status_code == 409


def test_same_name_at_different_custodians_is_allowed(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    first = asset_factory(name="SBER", custodian="Брокер А")
    second = asset_factory(name="SBER", custodian="Брокер Б")
    assert first["id"] != second["id"]

    duplicate = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": 1,
            "name": "SBER",
            "unit": "share",
            "custodian": "Брокер А",
        },
    )
    assert duplicate.status_code == 409


def test_update_custodian_conflict_is_rejected(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    first = asset_factory(name="SBER", custodian="Брокер А")
    asset_factory(name="SBER", custodian="Брокер Б")

    response = client.patch(
        f"/assets/{first['id']}",
        headers=admin,
        json={"custodian": "Брокер Б"},
    )
    assert response.status_code == 409
    assert client.get(f"/assets/{first['id']}", headers=admin).json()["custodian"] == "Брокер А"


def test_metal_positions_require_code_form_and_matching_fields(
    client: TestClient, admin: dict[str, str]
) -> None:
    missing_code = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Золото",
            "unit": "g",
            "metalForm": "BULLION",
        },
    )
    assert missing_code.status_code == 422

    missing_form = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Золото",
            "unit": "g",
            "metalCode": "XAU",
        },
    )
    assert missing_form.status_code == 422

    wrong_class = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": 1,
            "name": "SBER",
            "unit": "share",
            "metalCode": "XAU",
            "metalForm": "BULLION",
        },
    )
    assert wrong_class.status_code == 422

    paper_without_ticker = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Бумажное золото",
            "unit": "g",
            "metalCode": "XAU",
            "metalForm": "PAPER",
        },
    )
    assert paper_without_ticker.status_code == 422

    coin_in_grams = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Георгий Победоносец",
            "unit": "g",
            "metalCode": "XAU",
            "metalForm": "COIN",
        },
    )
    assert coin_in_grams.status_code == 422

    coin_without_weight = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Георгий Победоносец",
            "unit": "coin",
            "metalCode": "XAU",
            "metalForm": "COIN",
        },
    )
    assert coin_without_weight.status_code == 422

    weight_on_bullion = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Золото",
            "unit": "g",
            "metalCode": "XAU",
            "metalForm": "BULLION",
            "coinWeight": 7.78,
        },
    )
    assert weight_on_bullion.status_code == 422

    gold = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Золото",
            "unit": "g",
            "metalCode": "XAU",
            "metalForm": "BULLION",
        },
    )
    assert gold.status_code == 201
    assert gold.json()["metalCode"] == "XAU"
    assert gold.json()["metalForm"] == "BULLION"
    assert gold.json()["assetClassCode"] == "METAL"

    coin = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Георгий Победоносец",
            "unit": "coin",
            "metalCode": "XAU",
            "metalForm": "COIN",
            "coinWeight": 7.78,
        },
    )
    assert coin.status_code == 201
    assert coin.json()["metalForm"] == "COIN"
    assert coin.json()["unit"] == "coin"
    assert coin.json()["coinWeight"] == 7.78

    paper = client.post(
        "/assets",
        headers=admin,
        json={
            "assetClassId": METAL_CLASS_ID,
            "name": "Бумажное золото",
            "unit": "g",
            "metalCode": "XAU",
            "metalForm": "PAPER",
            "ticker": "GLDRUB_TOM",
        },
    )
    assert paper.status_code == 201
    assert paper.json()["metalForm"] == "PAPER"
    assert paper.json()["ticker"] == "GLDRUB_TOM"


def test_update_position_clears_metal_fields_when_class_changes(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(
        name="Золото", assetClassId=METAL_CLASS_ID, unit="g",
        metalCode="XAU", metalForm="BULLION",
    )

    response = client.patch(
        f"/assets/{asset['id']}",
        headers=admin,
        json={
            "assetClassId": 1,
            "name": "SBER",
            "unit": "share",
            "ticker": "SBER",
            "metalCode": None,
            "metalForm": None,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["assetClassCode"] == "EQUITY"
    assert body["metalCode"] is None
    assert body["metalForm"] is None
    assert body["coinWeight"] is None


def test_update_coin_to_bullion_clears_coin_weight(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(
        name="Георгий Победоносец",
        assetClassId=METAL_CLASS_ID,
        unit="coin",
        metalCode="XAU",
        metalForm="COIN",
        coinWeight=7.78,
    )

    response = client.patch(
        f"/assets/{asset['id']}",
        headers=admin,
        json={"metalForm": "BULLION", "unit": "g"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["metalForm"] == "BULLION"
    assert body["coinWeight"] is None

    back_to_coin = client.patch(
        f"/assets/{asset['id']}",
        headers=admin,
        json={"metalForm": "COIN", "unit": "coin"},
    )
    assert back_to_coin.status_code == 422


def test_update_position(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="SBER", quantity=10, avgPurchasePrice=100)

    response = client.patch(
        f"/assets/{asset['id']}",
        headers=admin,
        json={"name": "Сбербанк", "custodian": "Брокер", "currentPrice": 250.5},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Сбербанк"
    assert body["custodian"] == "Брокер"
    assert body["currentPrice"] == 250.5
    assert body["quantity"] == 10


def test_null_in_required_fields_is_ignored_and_nullable_fields_are_cleared(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="SBER", ticker="SBER", custodian="Брокер")

    response = client.patch(
        f"/assets/{asset['id']}",
        headers=admin,
        json={"name": None, "unit": None, "ticker": None},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "SBER"
    assert body["unit"] == "share"
    assert body["ticker"] is None
    assert body["custodian"] == "Брокер"


def test_delete_position(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset = asset_factory(name="SBER")
    assert client.delete(f"/assets/{asset['id']}", headers=admin).status_code == 204
    assert client.get(f"/assets/{asset['id']}", headers=admin).status_code == 404


def test_positions_are_isolated_between_users(
    client: TestClient,
    admin: dict[str, str],
    auth: Callable[..., dict[str, str]],
    asset_factory: Callable[..., dict[str, Any]],
) -> None:
    asset = asset_factory(name="SBER")
    client.post("/users", headers=admin, json={"login": "bob"})
    bob = auth("bob")

    assert client.get("/assets", headers=bob).json() == []
    assert client.get(f"/assets/{asset['id']}", headers=bob).status_code == 404
    assert client.delete(f"/assets/{asset['id']}", headers=bob).status_code == 404
    assert (
        client.patch(
            f"/assets/{asset['id']}", headers=bob, json={"name": "HACK"}
        ).status_code
        == 404
    )

def test_positions_can_be_paged_filtered_and_sorted(
    client: TestClient, admin: dict[str, str], asset_factory: Callable[..., dict[str, Any]]
) -> None:
    asset_factory(name="Beta", quantity=5)
    asset_factory(name="Alpha", quantity=20)
    asset_factory(name="Zero", quantity=0)
    asset_factory(name="Bond", assetClassId=2, unit="bond", quantity=10)

    page = client.get(
        "/assets",
        headers=admin,
        params={
            "limit": 2,
            "offset": 1,
            "sortBy": "name",
            "sortDir": "asc",
            "excludeZero": "true",
        },
    )
    assert page.status_code == 200
    body = page.json()
    assert body["total"] == 3
    assert body["limit"] == 2
    assert body["offset"] == 1
    assert [asset["name"] for asset in body["items"]] == ["Beta", "Bond"]

    by_quantity = client.get(
        "/assets",
        headers=admin,
        params={
            "limit": 10,
            "offset": 0,
            "sortBy": "quantity",
            "sortDir": "desc",
            "excludeZero": "true",
        },
    ).json()
    assert [asset["name"] for asset in by_quantity["items"]] == ["Alpha", "Bond", "Beta"]

    by_class = client.get(
        "/assets",
        headers=admin,
        params={
            "limit": 10,
            "offset": 0,
            "sortBy": "assetClassCode",
            "sortDir": "asc",
            "excludeZero": "true",
        },
    ).json()
    assert [asset["assetClassCode"] for asset in by_class["items"]] == [
        "BOND",
        "EQUITY",
        "EQUITY",
    ]

    searched = client.get(
        "/assets", headers=admin, params={"limit": 10, "offset": 0, "search": "alpha"}
    ).json()
    assert searched["total"] == 1
    assert searched["items"][0]["name"] == "Alpha"

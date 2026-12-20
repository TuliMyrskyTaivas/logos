"""Authentication and first-user provisioning tests."""

from __future__ import annotations

from collections.abc import Callable

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session


def test_health_is_public(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_me_requires_verified_certificate(
    client: TestClient, auth: Callable[..., dict[str, str]]
) -> None:
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me", headers={"X-Client-CN": "alice"}).status_code == 401
    assert (
        client.get("/auth/me", headers=auth("alice", verify="FAILED")).status_code
        == 401
    )
    assert (
        client.get("/auth/me", headers=auth("alice", verify="NONE")).status_code
        == 401
    )


def test_first_user_becomes_admin(
    client: TestClient, auth: Callable[..., dict[str, str]]
) -> None:
    response = client.get("/auth/me", headers=auth("alice"))
    assert response.status_code == 200
    body = response.json()
    assert body["login"] == "alice"
    assert body["role"] == "admin"
    assert body["isActive"] is True
    assert body["baseCurrency"] == "RUB"
    assert body["lastLoginAt"] is not None


def test_unknown_login_is_rejected_once_users_exist(
    client: TestClient, auth: Callable[..., dict[str, str]]
) -> None:
    assert client.get("/auth/me", headers=auth("alice")).status_code == 200

    response = client.get("/auth/me", headers=auth("carol"))
    assert response.status_code == 403


def test_provisioning_returns_the_user_created_by_a_concurrent_request(
    db_session: Session,
) -> None:
    """Three parallel first requests: the losers must sign in, not get a 403."""
    from app.auth import _provision_first_user

    winner = _provision_first_user("alice", db_session)
    assert winner is not None
    db_session.commit()

    loser = _provision_first_user("alice", db_session)
    assert loser is not None
    assert loser.id == winner.id

    assert _provision_first_user("carol", db_session) is None


def test_deactivated_user_is_rejected(
    client: TestClient, auth: Callable[..., dict[str, str]]
) -> None:
    client.get("/auth/me", headers=auth("alice"))
    created = client.post("/users", headers=auth("alice"), json={"login": "bob"})
    bob_id = created.json()["id"]

    assert client.get("/auth/me", headers=auth("bob")).status_code == 200
    assert client.delete(f"/users/{bob_id}", headers=auth("alice")).status_code == 204
    assert client.get("/auth/me", headers=auth("bob")).status_code == 403


def test_last_login_is_refreshed_at_most_once_a_day(
    client: TestClient, auth: Callable[..., dict[str, str]]
) -> None:
    first = client.get("/auth/me", headers=auth("alice")).json()
    second = client.get("/auth/me", headers=auth("alice")).json()
    assert first["lastLoginAt"] == second["lastLoginAt"]


def test_user_can_change_own_settings(
    client: TestClient, admin: dict[str, str]
) -> None:
    updated = client.patch(
        "/auth/me",
        headers=admin,
        json={"baseCurrency": "usd", "riskFreeRate": 0.16, "incomeTaxRate": 0.15},
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["baseCurrency"] == "USD"
    assert body["riskFreeRate"] == 0.16
    assert body["incomeTaxRate"] == 0.15

    persisted = client.get("/auth/me", headers=admin).json()
    assert persisted["baseCurrency"] == "USD"
    assert persisted["riskFreeRate"] == 0.16
    assert persisted["incomeTaxRate"] == 0.15

    cleared = client.patch(
        "/auth/me", headers=admin, json={"riskFreeRate": None, "incomeTaxRate": None}
    )
    assert cleared.json()["riskFreeRate"] is None
    assert cleared.json()["incomeTaxRate"] == 0.13
    assert cleared.json()["baseCurrency"] == "USD"


def test_settings_reject_invalid_values(
    client: TestClient, admin: dict[str, str]
) -> None:
    assert (
        client.patch("/auth/me", headers=admin, json={"baseCurrency": "US"}).status_code
        == 422
    )
    assert (
        client.patch("/auth/me", headers=admin, json={"riskFreeRate": 11}).status_code
        == 422
    )
    assert (
        client.patch("/auth/me", headers=admin, json={"incomeTaxRate": 1.5}).status_code
        == 422
    )
    assert (
        client.patch("/auth/me", headers=admin, json={"incomeTaxRate": -0.1}).status_code
        == 422
    )


def test_settings_require_identity(client: TestClient) -> None:
    assert client.patch("/auth/me", json={"baseCurrency": "USD"}).status_code == 401

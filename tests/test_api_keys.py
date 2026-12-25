"""Personal API keys: shown once, hashed, scoped, revocable, never for the account."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from invoice_api.config import settings
from invoice_api.models import ApiKey
from invoice_api.models.api_key import API_KEY_NAME_MAX_LENGTH
from invoice_api.services.request_limiter import limiter
from tests.conftest import PASSWORD

URL = "/api/api-keys"


async def make_key(client, headers, **body):
    body.setdefault("name", "script")
    response = await client.post(URL, json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def bearer(key):
    return {"Authorization": f"Bearer {key['key']}"}


async def test_the_key_is_shown_once_and_stored_hashed(client, db, headers_a):
    created = await make_key(client, headers_a, name="backup", scope="full")

    assert created["key"].startswith("inv_") and len(created["key"]) > 40
    assert created["prefix"] == created["key"][:16]
    listed = (await client.get(URL, headers=headers_a)).json()
    assert [k["id"] for k in listed] == [created["id"]]
    assert "key" not in listed[0] and "key_hash" not in listed[0]
    row = (await db.scalars(select(ApiKey))).one()
    assert row.key_hash != created["key"] and created["key"] not in row.key_hash


async def test_a_full_key_does_what_the_data_endpoints_allow(client, headers_a):
    key = await make_key(client, headers_a, scope="full")

    created = await client.post("/api/suppliers", json={"name": "Acme"}, headers=bearer(key))
    listed = await client.get("/api/suppliers", headers=bearer(key))

    assert created.status_code == 201
    assert [s["name"] for s in listed.json()] == ["Acme"]
    assert (await client.get("/api/invoices", headers=bearer(key))).status_code == 200


async def test_a_read_key_only_reads(client, headers_a, make_supplier):
    supplier = await make_supplier(headers_a, "Acme")
    key = await make_key(client, headers_a)  # read is the default

    assert (await client.get("/api/suppliers", headers=bearer(key))).status_code == 200
    for method, path in [
        ("POST", "/api/suppliers"),
        ("PUT", f"/api/suppliers/{supplier['id']}"),
        ("DELETE", f"/api/suppliers/{supplier['id']}"),
        ("POST", "/api/invoices/extract"),
    ]:
        response = await client.request(method, path, json={"name": "x"}, headers=bearer(key))
        assert response.status_code == 403, (method, path)
        assert response.json()["detail"] == "This API key is read-only"
    assert len((await client.get("/api/suppliers", headers=headers_a)).json()) == 1


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/users/me"),
        ("GET", "/users/me/export"),
        ("DELETE", "/users/me"),
        ("POST", "/auth/logout"),
        ("POST", "/auth/refresh"),
        ("POST", "/auth/change-password"),
        ("POST", "/auth/resend-verification"),
        ("GET", "/api-keys"),
        ("POST", "/api-keys"),
        ("DELETE", "/api-keys/1"),
    ],
)
async def test_a_key_never_reaches_the_account_or_the_keys(client, headers_a, method, path):
    key = await make_key(client, headers_a, scope="full")

    response = await client.request(
        method, f"/api{path}", json={"name": "x", "password": PASSWORD}, headers=bearer(key)
    )

    assert response.status_code == 401, response.text


async def test_a_revoked_key_stops_working_and_stays_listed(client, headers_a):
    key = await make_key(client, headers_a)
    assert (await client.get("/api/suppliers", headers=bearer(key))).status_code == 200

    revoked = await client.delete(f"{URL}/{key['id']}", headers=headers_a)
    again = await client.delete(f"{URL}/{key['id']}", headers=headers_a)

    assert revoked.status_code == 204 and again.status_code == 204
    assert (await client.get("/api/suppliers", headers=bearer(key))).status_code == 401
    (listed,) = (await client.get(URL, headers=headers_a)).json()
    assert listed["revoked_at"] is not None


async def test_an_expired_key_stops_working(client, db, headers_a):
    key = await make_key(client, headers_a, expires_in_days=30)
    assert (await client.get("/api/suppliers", headers=bearer(key))).status_code == 200

    await db.execute(update(ApiKey).values(expires_at=datetime.now(UTC) - timedelta(days=1)))
    await db.commit()

    assert (await client.get("/api/suppliers", headers=bearer(key))).status_code == 401


async def test_the_last_use_is_recorded(client, db, headers_a):
    key = await make_key(client, headers_a)
    assert (await client.get(URL, headers=headers_a)).json()[0]["last_used_at"] is None

    await client.get("/api/suppliers", headers=bearer(key))

    assert (await client.get(URL, headers=headers_a)).json()[0]["last_used_at"] is not None


@pytest.mark.parametrize("token", ["inv_nonsense", "inv_", "inv_" + "a" * 43, "Inv_x"])
async def test_a_wrong_key_is_401(client, token):
    response = await client.get("/api/suppliers", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_keys_are_private(client, headers_a, headers_b):
    key_a = await make_key(client, headers_a, scope="full")
    await client.post("/api/suppliers", json={"name": "Mine"}, headers=bearer(key_a))

    assert (await client.get("/api/suppliers", headers=headers_b)).json() == []
    assert (await client.get(URL, headers=headers_b)).json() == []
    assert (await client.delete(f"{URL}/{key_a['id']}", headers=headers_b)).status_code == 404
    assert (await client.get("/api/suppliers", headers=bearer(key_a))).status_code == 200


async def test_the_number_of_active_keys_is_limited(client, headers_a, monkeypatch):
    monkeypatch.setattr(settings, "MAX_API_KEYS_PER_USER", 2)
    first = await make_key(client, headers_a)
    await make_key(client, headers_a)

    blocked = await client.post(URL, json={"name": "third"}, headers=headers_a)
    await client.delete(f"{URL}/{first['id']}", headers=headers_a)
    allowed = await client.post(URL, json={"name": "third"}, headers=headers_a)

    assert blocked.status_code == 409
    assert allowed.status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": ""},
        {"name": "x" * (API_KEY_NAME_MAX_LENGTH + 1)},
        {"name": "ok", "scope": "admin"},
        {"name": "ok", "expires_in_days": 0},
        {"name": "ok", "expires_in_days": 366},
        {"name": "ok", "extra": 1},
    ],
)
async def test_invalid_key_requests_are_422(client, headers_a, body):
    assert (await client.post(URL, json=body, headers=headers_a)).status_code == 422


async def test_the_keys_need_a_session(client):
    assert (await client.get(URL)).status_code == 401
    assert (await client.post(URL, json={"name": "x"})).status_code == 401


async def test_deleting_the_account_removes_the_keys(client, db, headers_a):
    await make_key(client, headers_a)

    response = await client.request(
        "DELETE", "/api/users/me", json={"password": PASSWORD}, headers=headers_a
    )

    assert response.status_code == 204
    assert (await db.scalars(select(ApiKey))).all() == []


async def test_logging_out_does_not_revoke_a_key(client, headers_a):
    key = await make_key(client, headers_a, scope="full")

    await client.post("/api/auth/logout", headers=headers_a)

    assert (await client.get("/api/suppliers", headers=bearer(key))).status_code == 200


async def test_resetting_the_password_revokes_the_keys(client, db, headers_a):
    from invoice_api.models import TokenPurpose
    from invoice_api.services import one_time_tokens
    from tests.conftest import user_id_of

    key = await make_key(client, headers_a, scope="full")
    user_id = await user_id_of(client, headers_a)
    secret = await one_time_tokens.issue(
        db, user_id, TokenPurpose.RESET_PASSWORD, timedelta(minutes=30)
    )
    await db.commit()

    reset = await client.post(
        "/api/auth/reset-password", json={"token": secret, "new_password": "a-brand-new-one-9"}
    )

    assert reset.status_code == 204
    assert (await client.get("/api/suppliers", headers=bearer(key))).status_code == 401


async def test_a_key_cannot_use_up_the_requests_of_the_session(client, headers_a, monkeypatch):
    """Whoever holds a leaked key could otherwise stop its owner from revoking it."""
    key = await make_key(client, headers_a)
    monkeypatch.setattr(settings, "REQUESTS_PER_MINUTE_PER_USER", 3)
    limiter.reset()
    with_key = [
        (await client.get("/api/suppliers", headers=bearer(key))).status_code for _ in range(4)
    ]

    keys = await client.get(URL, headers=headers_a)
    revoked = await client.delete(f"{URL}/{keys.json()[0]['id']}", headers=headers_a)

    assert with_key == [200, 200, 200, 429]
    assert revoked.status_code == 204


async def test_the_active_keys_are_listed_when_there_are_too_many(
    client, headers_a, monkeypatch
):
    from invoice_api.routers import api_keys

    monkeypatch.setattr(api_keys, "LIST_MAX_ROWS", 2)
    await make_key(client, headers_a, name="old and active")
    for i in range(3):
        await make_key(client, headers_a, name=f"revoked {i}")
        newest = (await client.get(URL, headers=headers_a)).json()[0]
        await client.delete(f"{URL}/{newest['id']}", headers=headers_a)

    listed = (await client.get(URL, headers=headers_a)).json()

    assert [k["name"] for k in listed] == ["revoked 2", "old and active"]

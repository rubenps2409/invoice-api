"""The audit trail of an account: what is recorded, for whom, and what is not."""

import pytest
from sqlalchemy import select

from invoice_api.main import app
from invoice_api.models import AuditEvent
from invoice_api.services import audit, totp
from invoice_api.services.email import get_mailer
from tests.conftest import PASSWORD, create_user, make_client
from tests.test_two_factor import enable

URL = "/api/users/me/audit"


async def events(client, headers):
    response = await client.get(URL, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def names(items):
    return [item["event"] for item in items]


async def test_a_new_account_has_an_empty_trail(client, headers_a):
    assert await events(client, headers_a) == []


async def test_changing_the_password_is_recorded(client, headers_a):
    response = await client.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "a-brand-new-one-9"},
        headers=headers_a,
    )
    token = response.json()["access_token"]

    trail = await events(client, {"Authorization": f"Bearer {token}"})

    assert names(trail) == ["password_changed"]
    assert trail[0]["detail"] is None and trail[0]["created_at"]


async def test_logging_out_everywhere_is_recorded(client, db, headers_a):
    await client.post("/api/auth/logout", headers=headers_a)

    rows = (await db.scalars(select(AuditEvent))).all()

    assert [r.event for r in rows] == ["sessions_ended"]


async def test_keys_and_webhooks_are_recorded_by_name_never_by_secret(
    client, headers_a, monkeypatch
):
    from invoice_api.services.webhooks import get_sender
    from tests.test_webhooks import FakeSender

    app.dependency_overrides[get_sender] = lambda: FakeSender()
    key = (
        await client.post(
            "/api/api-keys",
            json={"password": PASSWORD, "name": "backup script"},
            headers=headers_a,
        )
    ).json()
    hook = (
        await client.post(
            "/api/webhooks",
            json={
                "password": PASSWORD,
                "url": "https://hooks.example.com/a",
                "events": ["invoice.created"],
            },
            headers=headers_a,
        )
    ).json()
    await client.delete(f"/api/api-keys/{key['id']}", headers=headers_a)
    await client.delete(f"/api/webhooks/{hook['id']}", headers=headers_a)

    trail = await events(client, headers_a)

    assert names(trail) == [
        "webhook_deleted",
        "api_key_revoked",
        "webhook_created",
        "api_key_created",
    ]  # newest first
    assert trail[3]["detail"] == "backup script"
    assert trail[2]["detail"] == "hooks.example.com"
    text = str(trail)
    assert key["key"] not in text and hook["secret"] not in text


async def test_revoking_twice_records_once(client, headers_a):
    key = (
        await client.post(
            "/api/api-keys", json={"password": PASSWORD, "name": "k"}, headers=headers_a
        )
    ).json()

    await client.delete(f"/api/api-keys/{key['id']}", headers=headers_a)
    await client.delete(f"/api/api-keys/{key['id']}", headers=headers_a)

    assert names(await events(client, headers_a)).count("api_key_revoked") == 1


async def test_two_factor_changes_are_recorded(client, headers_a):
    secret, codes, step = await enable(client, headers_a)
    await client.post(
        "/api/auth/2fa/recovery-codes",
        json={"password": PASSWORD, "code": codes[0]},
        headers=headers_a,
    )
    await client.post(
        "/api/auth/2fa/disable",
        json={"password": PASSWORD, "code": totp.code_at(secret, step + 1)},
        headers=headers_a,
    )

    assert names(await events(client, headers_a)) == [
        "two_factor_disabled",
        "recovery_codes_renewed",
        "two_factor_enabled",
    ]


async def test_a_sign_in_from_a_new_place_is_recorded(client):
    class Mailer:
        async def send(self, email):
            pass

    app.dependency_overrides[get_mailer] = lambda: Mailer()
    await create_user(client, "audit@example.com")
    tokens = []
    for ip in ("203.0.113.1", "198.51.100.7"):
        async with make_client((ip, 5000)) as other:
            response = await other.post(
                "/api/auth/login", data={"username": "audit@example.com", "password": PASSWORD}
            )
            tokens.append(response.json()["access_token"])

    trail = await events(client, {"Authorization": f"Bearer {tokens[-1]}"})

    assert names(trail) == ["sign_in_new_place"]


async def test_the_trail_is_private_and_needs_a_session(client, headers_a, headers_b):
    await client.post("/api/auth/logout", headers=headers_a)
    # logging out ended headers_a's session; b has its own events only
    await client.post(
        "/api/api-keys", json={"password": PASSWORD, "name": "mine"}, headers=headers_b
    )

    assert names(await events(client, headers_b)) == ["api_key_created"]
    assert (await client.get(URL)).status_code == 401


async def test_an_api_key_cannot_read_the_trail(client, headers_a):
    key = (
        await client.post(
            "/api/api-keys",
            json={"password": PASSWORD, "name": "k", "scope": "full"},
            headers=headers_a,
        )
    ).json()["key"]

    response = await client.get(URL, headers={"Authorization": f"Bearer {key}"})

    assert response.status_code == 401


async def test_only_the_latest_events_are_kept(client, db, headers_a, monkeypatch):
    monkeypatch.setattr(audit, "KEPT_EVENTS", 3)
    for i in range(5):
        await client.post(
            "/api/api-keys", json={"password": PASSWORD, "name": f"k{i}"}, headers=headers_a
        )

    trail = await events(client, headers_a)

    assert [item["detail"] for item in trail] == ["k4", "k3", "k2"]


async def test_deleting_the_account_removes_the_trail(client, db, headers_a):
    await client.post(
        "/api/api-keys", json={"password": PASSWORD, "name": "k"}, headers=headers_a
    )

    await client.request(
        "DELETE", "/api/users/me", json={"password": PASSWORD}, headers=headers_a
    )

    assert (await db.scalars(select(AuditEvent))).all() == []


@pytest.mark.parametrize(
    "event", list(__import__("invoice_api.models", fromlist=["x"]).AuditEventType)
)
def test_every_event_fits_its_column(event):
    from invoice_api.models.audit_event import AUDIT_EVENT_TYPE_MAX_LENGTH

    assert len(event.value) <= AUDIT_EVENT_TYPE_MAX_LENGTH


async def test_many_events_of_one_kind_do_not_push_out_the_others(
    client, headers_a, monkeypatch
):
    monkeypatch.setattr(audit, "KEPT_EVENTS", 2)
    key = (
        await client.post(
            "/api/api-keys", json={"password": PASSWORD, "name": "k"}, headers=headers_a
        )
    ).json()
    for _ in range(4):
        other = await client.post(
            "/api/api-keys", json={"password": PASSWORD, "name": "x"}, headers=headers_a
        )
        await client.delete(f"/api/api-keys/{other.json()['id']}", headers=headers_a)
    await client.delete(f"/api/api-keys/{key['id']}", headers=headers_a)

    trail = names(await events(client, headers_a))

    assert trail.count("api_key_created") == 2 and trail.count("api_key_revoked") == 2

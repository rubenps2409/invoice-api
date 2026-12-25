"""A sign-in from a network the account had not been used from warns its owner."""

import hashlib
import hmac

import pytest
from sqlalchemy import func, select

from invoice_api.config import settings
from invoice_api.main import app
from invoice_api.models import AuditEvent, AuditEventType, LoginDevice
from invoice_api.services.devices import client_place, fingerprint
from invoice_api.services.email import get_mailer
from tests.conftest import PASSWORD, create_user, make_client

EMAIL = "ana@example.com"


class FakeMailer:
    def __init__(self):
        self.sent = []

    async def send(self, email):
        self.sent.append(email)

    def subjects(self):
        return [m.subject for m in self.sent]


@pytest.fixture
def mailer(client):
    fake = FakeMailer()
    app.dependency_overrides[get_mailer] = lambda: fake
    return fake


async def login_from(ip):
    async with make_client((ip, 5000)) as other:
        return await other.post(
            "/api/auth/login", data={"username": EMAIL, "password": PASSWORD}
        )


@pytest.fixture
async def account(client, mailer):
    await create_user(client, EMAIL)
    mailer.sent.clear()


async def test_the_first_sign_in_is_not_news(account, mailer):
    await login_from("203.0.113.1")

    assert mailer.sent == []


async def test_the_same_network_again_is_not_news(account, mailer):
    await login_from("203.0.113.1")
    await login_from("203.0.113.1")

    assert mailer.sent == []


async def test_a_new_network_warns_the_owner_once(account, mailer):
    await login_from("203.0.113.1")

    await login_from("198.51.100.7")
    await login_from("198.51.100.7")

    assert mailer.subjects() == ["New sign-in to your account"]
    assert mailer.sent[0].to == EMAIL
    assert "198.51.100.7" not in mailer.sent[0].body  # never the address itself


async def test_a_failed_login_is_not_a_sign_in(client, db, account, mailer):
    await login_from("203.0.113.1")

    async with make_client(("198.51.100.7", 5000)) as other:
        await other.post(
            "/api/auth/login", data={"username": EMAIL, "password": "wrong-one-1"}
        )

    assert mailer.sent == []
    assert len((await db.scalars(select(LoginDevice))).all()) == 1


async def test_it_can_be_switched_off(account, mailer, monkeypatch):
    monkeypatch.setattr(settings, "NEW_SIGN_IN_EMAIL", False)
    await login_from("203.0.113.1")
    await login_from("198.51.100.7")

    assert mailer.sent == []


async def test_only_a_keyed_hash_is_stored(client, db, account):
    await login_from("203.0.113.1")

    (device,) = (await db.scalars(select(LoginDevice))).all()

    assert "203.0.113.1" not in device.fingerprint
    assert len(device.fingerprint) == 64


def test_an_ipv6_network_counts_as_one_place():
    a = fingerprint(1, "2001:db8:1:2::1")
    b = fingerprint(1, "2001:db8:1:2:ffff::9")
    c = fingerprint(1, "2001:db8:1:3::1")
    assert a == b and a != c


def test_the_fingerprint_depends_on_the_user():
    assert fingerprint(1, "203.0.113.1") != fingerprint(2, "203.0.113.1")
    assert fingerprint(1, "not an ip") == fingerprint(1, "not an ip")


async def test_only_the_latest_places_are_remembered(client, db, account, mailer):
    for i in range(1, 26):
        await login_from(f"203.0.113.{i}")

    assert len((await db.scalars(select(LoginDevice))).all()) == 20


def test_each_ipv4_address_is_a_place_also_when_written_as_ipv6():
    """A server that listens on both writes 203.0.113.1 as ::ffff:203.0.113.1."""
    assert client_place("::ffff:203.0.113.1") == client_place("203.0.113.1") == "203.0.113.1"
    assert fingerprint(1, "::ffff:203.0.113.1") != fingerprint(1, "::ffff:198.51.100.7")


def test_the_places_stored_before_are_still_known():
    material = b"device:1:203.0.113.1/32"
    stored = hmac.new(settings.SECRET_KEY.encode(), material, hashlib.sha256).hexdigest()

    assert fingerprint(1, "203.0.113.1") == stored


async def test_the_notices_of_one_day_are_limited_but_all_are_in_the_trail(
    client, db, account, mailer
):
    """A flood of them would bury the one that matters."""
    for i in range(1, 8):
        await login_from(f"203.0.113.{i}")

    assert len(mailer.sent) == 3
    recorded = select(func.count()).where(
        AuditEvent.event == AuditEventType.SIGN_IN_NEW_PLACE.value
    )
    assert await db.scalar(recorded) == 6


async def test_after_a_password_reset_every_place_is_new(client, account, mailer):
    """The intruder's own network was a known place: coming back from it must be told."""
    await login_from("203.0.113.1")
    await client.post("/api/auth/forgot-password", json={"email": EMAIL})
    secret = mailer.sent[-1].body.split("token=")[1].split()[0]
    new = "a-password-for-the-tests-7"
    reset = await client.post(
        "/api/auth/reset-password", json={"token": secret, "new_password": new}
    )
    assert reset.status_code == 204
    mailer.sent.clear()

    async with make_client(("203.0.113.1", 5000)) as back:
        signed_in = await back.post(
            "/api/auth/login", data={"username": EMAIL, "password": new}
        )

    assert signed_in.status_code == 200
    assert mailer.subjects() == ["New sign-in to your account"]

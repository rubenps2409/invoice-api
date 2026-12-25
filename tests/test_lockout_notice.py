"""The owner is told when failed sign-ins lock somebody out of the account."""

import pytest

from invoice_api.config import settings
from invoice_api.main import app
from invoice_api.services.email import get_mailer
from tests.conftest import PASSWORD, create_user, login_headers, make_client
from tests.test_new_sign_in import FakeMailer
from tests.test_two_factor import enable

EMAIL = "ana@example.com"
SUBJECT = "Several failed sign-ins to your account"


@pytest.fixture
def mailer(client, monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP_AND_EMAIL", 3)
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 50)
    fake = FakeMailer()
    app.dependency_overrides[get_mailer] = lambda: fake
    return fake


@pytest.fixture
async def account(client, mailer):
    await create_user(client, EMAIL)
    mailer.sent.clear()


async def fail(times, email=EMAIL, ip="203.0.113.9", **extra):
    async with make_client((ip, 5000)) as other:
        form = {"username": email, "password": "wrong-password", **extra}
        return [
            (await other.post("/api/auth/login", data=form)).status_code for _ in range(times)
        ]


async def test_the_failure_that_locks_out_sends_one_email(account, mailer):
    await fail(2)
    assert mailer.sent == []

    assert await fail(3) == [401, 429, 429]

    assert mailer.subjects() == [SUBJECT]
    assert mailer.sent[0].to == EMAIL
    assert "not guessed" in mailer.sent[0].body
    assert "203.0.113.9" not in mailer.sent[0].body


async def test_other_addresses_cannot_flood_the_mailbox(account, mailer):
    for last in range(1, 5):
        await fail(3, ip=f"198.51.100.{last}")

    assert mailer.subjects() == [SUBJECT]


async def test_nobody_is_written_to_for_an_address_without_an_account(client, mailer):
    assert await fail(4, email="nobody@example.com") == [401, 401, 401, 429]

    assert mailer.sent == []


async def test_a_known_password_with_a_wrong_code_says_so(client, account, mailer):
    await enable(client, await login_headers(client, EMAIL))

    await fail(3, password=PASSWORD, otp="abcdef")

    assert mailer.subjects() == [SUBJECT]
    assert "knows your password" in mailer.sent[0].body


async def test_the_notice_can_be_turned_off(account, mailer, monkeypatch):
    monkeypatch.setattr(settings, "LOCKOUT_EMAIL", False)

    await fail(4)

    assert mailer.sent == []

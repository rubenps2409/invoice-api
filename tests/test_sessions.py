"""One session: ended alone, renewed without lasting forever, and what ends all of them."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from invoice_api.config import settings
from invoice_api.models import EndedSession, Webhook
from invoice_api.security import SessionInfo, create_access_token, decode_access_token
from tests.conftest import PASSWORD, create_user, login_headers, user_id_of
from tests.test_api_keys import make_key
from tests.test_two_factor import enable
from tests.test_webhooks import hook
from tests.test_webhooks import sender as sender  # the fixture

EMAIL = "ana@example.com"
ME = "/api/users/me"


@pytest.fixture
async def account(client):
    await create_user(client, EMAIL)


def token_of(headers):
    return headers["Authorization"].removeprefix("Bearer ")


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def refresh(client, headers):
    return await client.post("/api/auth/refresh", headers=headers)


def opened(hours_ago: float) -> SessionInfo:
    at = datetime.now(UTC) - timedelta(hours=hours_ago)
    return SessionInfo("a" * 32, int(at.timestamp()))


# --- signing out -------------------------------------------------------------------------


async def test_signing_out_ends_this_session_and_no_other(client, account):
    this = await login_headers(client, EMAIL)
    other = await login_headers(client, EMAIL)

    response = await client.post("/api/auth/sign-out", headers=this)

    assert response.status_code == 204
    assert (await client.get(ME, headers=this)).status_code == 401
    assert (await refresh(client, this)).status_code == 401
    assert (await client.get(ME, headers=other)).status_code == 200


async def test_signing_out_reaches_every_token_of_the_session(client, account):
    """The copy somebody took before the last renewal, and the one that came from it."""
    first = await login_headers(client, EMAIL)
    renewed = bearer((await refresh(client, first)).json()["access_token"])

    await client.post("/api/auth/sign-out", headers=first)

    assert (await client.get(ME, headers=renewed)).status_code == 401


async def test_signing_out_twice_is_refused_and_signing_in_again_works(client, account):
    this = await login_headers(client, EMAIL)
    await client.post("/api/auth/sign-out", headers=this)

    assert (await client.post("/api/auth/sign-out", headers=this)).status_code == 401
    again = await login_headers(client, EMAIL)
    assert (await client.get(ME, headers=again)).status_code == 200


async def test_signing_out_needs_a_session_and_a_key_is_not_one(client, account):
    headers = await login_headers(client, EMAIL)
    key = await make_key(client, headers, scope="full")

    assert (await client.post("/api/auth/sign-out")).status_code == 401
    assert (
        await client.post("/api/auth/sign-out", headers=bearer(key["key"]))
    ).status_code == 401


async def test_ended_sessions_are_forgotten_once_their_tokens_have_expired(
    client, db, account
):
    old = EndedSession(
        session_id="b" * 32, expires_at=datetime.now(UTC) - timedelta(minutes=1)
    )
    db.add(old)
    await db.commit()

    await client.post("/api/auth/sign-out", headers=await login_headers(client, EMAIL))

    assert await db.scalar(select(func.count()).select_from(EndedSession)) == 1
    kept = await db.scalar(select(EndedSession.expires_at))
    # Longer than any token of that session can last, a renewal under way included.
    longest = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    assert kept is not None and kept > datetime.now(UTC) + longest


# --- how long it lasts -------------------------------------------------------------------


async def test_a_renewed_token_belongs_to_the_same_session(client, account):
    headers = await login_headers(client, EMAIL)

    renewed = (await refresh(client, headers)).json()["access_token"]

    before, after = decode_access_token(token_of(headers)), decode_access_token(renewed)
    assert before is not None and after is not None
    assert after.session == before.session


async def test_a_session_near_its_end_gets_a_shorter_token(client, account):
    user_id = await user_id_of(client, await login_headers(client, EMAIL))
    almost = opened(settings.SESSION_MAX_AGE_HOURS - 1 / 60)

    body = (
        await refresh(client, bearer(create_access_token(user_id, 0, almost).value))
    ).json()

    assert 0 < body["expires_in"] <= 60


async def test_a_session_cannot_be_renewed_past_its_longest_age(client, account):
    user_id = await user_id_of(client, await login_headers(client, EMAIL))
    too_old = create_access_token(user_id, 0, opened(settings.SESSION_MAX_AGE_HOURS + 0.01))

    assert too_old.expires_in == 0
    assert (await refresh(client, bearer(too_old.value))).status_code == 401


async def test_changing_the_password_does_not_make_the_session_younger(client, account):
    headers = await login_headers(client, EMAIL)

    response = await client.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "a-brand-new-password-9"},
        headers=headers,
    )

    before = decode_access_token(token_of(headers))
    after = decode_access_token(response.json()["access_token"])
    assert before is not None and after is not None
    assert after.session == before.session


# --- what ends them all ------------------------------------------------------------------


async def test_signing_out_everywhere_switches_the_webhooks_off(client, db, account, sender):
    headers = await login_headers(client, EMAIL)
    await hook(client, headers)

    await client.post("/api/auth/logout", headers=headers)

    assert await db.scalar(select(Webhook.disabled_at)) is not None


async def test_signing_out_of_one_session_leaves_the_webhooks_alone(
    client, db, account, sender
):
    headers = await login_headers(client, EMAIL)
    await hook(client, headers)

    await client.post("/api/auth/sign-out", headers=headers)

    assert await db.scalar(select(Webhook.disabled_at)) is None


async def test_turning_two_factor_on_ends_the_other_sessions_but_not_this_one(client, account):
    """Whoever got in with the password alone must not stay in."""
    other = await login_headers(client, EMAIL)
    this = await login_headers(client, EMAIL)
    old = dict(this)

    await enable(client, this)  # leaves the new token in `this`

    assert (await client.get(ME, headers=other)).status_code == 401
    assert (await client.get(ME, headers=old)).status_code == 401
    assert (await client.get(ME, headers=this)).status_code == 200

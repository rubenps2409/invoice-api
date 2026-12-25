"""Sessions, password change and reset, email verification, export and deletion."""

import asyncio
import re
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import func, select, update

from invoice_api import dependencies
from invoice_api.config import settings
from invoice_api.constants import TOKEN_AUDIENCE, TOKEN_ISSUER
from invoice_api.main import app
from invoice_api.models import (
    ApiKey,
    Invoice,
    LlmCall,
    OneTimeToken,
    RateLimitEvent,
    Supplier,
    TokenPurpose,
    User,
    Webhook,
)
from invoice_api.routers import api_keys, auth, users
from invoice_api.services import passwords
from invoice_api.services.email import get_mailer
from invoice_api.services.rate_limit import RateLimitAction
from tests.conftest import (
    PASSWORD,
    add_llm_call,
    create_user,
    login_headers,
    make_client,
    user_id_of,
)

EMAIL = "ana@example.com"
NEW_PASSWORD = "a-brand-new-password-9"


class FakeMailer:
    def __init__(self):
        self.sent = []

    async def send(self, email):
        self.sent.append(email)

    def last_secret(self) -> str:
        found = re.search(r"token=([\w-]+)", self.sent[-1].body)
        assert found is not None
        return found[1]


@pytest.fixture
def mailer(client):
    fake = FakeMailer()
    app.dependency_overrides[get_mailer] = lambda: fake
    return fake


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def login(client, email=EMAIL, password=PASSWORD):
    return await client.post("/api/auth/login", data={"username": email, "password": password})


# --- the token ------------------------------------------------------------------------


async def test_login_says_when_the_token_expires(client):
    await create_user(client, EMAIL)

    body = (await login(client)).json()

    assert body["expires_in"] == settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60


@pytest.mark.parametrize(
    "missing", ["iss", "aud", "iat", "ver", "exp", "sub", "sid", "auth_time"]
)
async def test_a_token_without_a_required_claim_is_refused(client, missing):
    user = await create_user(client, EMAIL)
    now = datetime.now(UTC)
    claims = {
        "sub": str(user["id"]),
        "ver": 0,
        "sid": "0" * 32,
        "auth_time": int(now.timestamp()),
        "iss": TOKEN_ISSUER,
        "aud": TOKEN_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    del claims[missing]
    token = jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

    response = await client.get("/api/users/me", headers=bearer(token))

    assert response.status_code == 401


@pytest.mark.parametrize(
    "overrides",
    [
        {"iss": "someone-else"},
        {"aud": "another-service"},
        {"ver": "0"},
        {"ver": -1},
        {"sid": 5},
        {"sid": "not hexadecimal"},
        {"auth_time": "0"},
        {"auth_time": True},
    ],
)
async def test_a_token_with_a_wrong_claim_is_refused(client, overrides):
    user = await create_user(client, EMAIL)
    now = datetime.now(UTC)
    claims = {
        "sub": str(user["id"]),
        "ver": 0,
        "sid": "0" * 32,
        "auth_time": int(now.timestamp()),
        "iss": TOKEN_ISSUER,
        "aud": TOKEN_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(minutes=5),
    } | overrides
    token = jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

    assert (await client.get("/api/users/me", headers=bearer(token))).status_code == 401


async def test_a_token_signed_with_no_algorithm_is_refused(client):
    user = await create_user(client, EMAIL)
    forged = jwt.encode({"sub": str(user["id"])}, key=None, algorithm="none")

    assert (await client.get("/api/users/me", headers=bearer(forged))).status_code == 401


async def test_refresh_gives_a_new_working_token(client):
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)

    response = await client.post("/api/auth/refresh", headers=headers)

    assert response.status_code == 200
    renewed = bearer(response.json()["access_token"])
    assert (await client.get("/api/users/me", headers=renewed)).status_code == 200


async def test_refresh_needs_a_token(client):
    assert (await client.post("/api/auth/refresh")).status_code == 401


async def test_logout_ends_every_session_of_the_account(client):
    await create_user(client, EMAIL)
    first = await login_headers(client, EMAIL)
    second = await login_headers(client, EMAIL)

    response = await client.post("/api/auth/logout", headers=first)

    assert response.status_code == 204
    assert (await client.get("/api/users/me", headers=first)).status_code == 401
    assert (await client.get("/api/users/me", headers=second)).status_code == 401
    # The account itself is fine: a new login works.
    fresh = await login_headers(client, EMAIL)
    assert (await client.get("/api/users/me", headers=fresh)).status_code == 200


async def test_logout_of_one_user_leaves_the_other_alone(client, headers_a, headers_b):
    await client.post("/api/auth/logout", headers=headers_a)

    assert (await client.get("/api/users/me", headers=headers_b)).status_code == 200


# --- change password -------------------------------------------------------------------


async def change(client, headers, current=PASSWORD, new=NEW_PASSWORD):
    return await client.post(
        "/api/auth/change-password",
        json={"current_password": current, "new_password": new},
        headers=headers,
    )


async def test_changing_the_password_ends_the_other_sessions_but_not_this_one(client):
    await create_user(client, EMAIL)
    this = await login_headers(client, EMAIL)
    other = await login_headers(client, EMAIL)

    response = await change(client, this)

    assert response.status_code == 200
    assert (await client.get("/api/users/me", headers=this)).status_code == 401
    assert (await client.get("/api/users/me", headers=other)).status_code == 401
    kept = bearer(response.json()["access_token"])
    assert (await client.get("/api/users/me", headers=kept)).status_code == 200


async def test_after_a_change_only_the_new_password_logs_in(client):
    await create_user(client, EMAIL)
    await change(client, await login_headers(client, EMAIL))

    assert (await login(client, password=PASSWORD)).status_code == 401
    assert (await login(client, password=NEW_PASSWORD)).status_code == 200


async def test_a_wrong_current_password_is_refused_and_changes_nothing(client):
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)

    response = await change(client, headers, current="not-my-password")

    assert response.status_code == 422
    assert (await login(client, password=PASSWORD)).status_code == 200


async def test_guessing_the_current_password_is_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "PASSWORD_CHECK_MAX_FAILURES", 3)
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)

    statuses = [
        (await change(client, headers, current=f"guess-{i}")).status_code for i in range(4)
    ]

    assert statuses == [422, 422, 422, 429]


async def test_the_limit_on_password_checks_does_not_lock_anybody_else(
    client, headers_a, headers_b, monkeypatch
):
    monkeypatch.setattr(settings, "PASSWORD_CHECK_MAX_FAILURES", 1)
    await change(client, headers_a, current="wrong")
    await change(client, headers_a, current="wrong")

    assert (await change(client, headers_b, current="wrong")).status_code == 422


async def test_a_correct_password_does_not_use_up_the_attempts(client, monkeypatch):
    monkeypatch.setattr(settings, "PASSWORD_CHECK_MAX_FAILURES", 2)
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)
    password = PASSWORD
    for new in ("first-new-password-1", "second-new-password-2", "third-new-password-3"):
        response = await change(client, headers, current=password, new=new)
        assert response.status_code == 200
        headers, password = bearer(response.json()["access_token"]), new


async def test_the_new_password_has_the_same_rules_as_a_registration(client):
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)

    assert (await change(client, headers, new="short")).status_code == 422
    assert (await change(client, headers, new="x" * 129)).status_code == 422


async def test_changing_the_password_needs_a_session(client):
    assert (await change(client, {})).status_code == 401


# --- leaked passwords ------------------------------------------------------------------


@pytest.fixture
def breach_check(monkeypatch):
    monkeypatch.setattr(settings, "BREACHED_PASSWORD_CHECK", True)
    calls = []

    def _install(answer):
        async def fake(prefix):
            calls.append(prefix)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(passwords, "_fetch_range", fake)
        return calls

    return _install


def suffix_of(password: str) -> str:
    import hashlib

    return hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()[5:]


async def test_a_leaked_password_is_refused_at_registration(client, breach_check):
    calls = breach_check(f"{suffix_of(PASSWORD)}:1234\r\nAAAAA:2")

    response = await client.post(
        "/api/auth/register", json={"email": EMAIL, "password": PASSWORD}
    )

    assert response.status_code == 422
    assert "breach" in response.json()["detail"]
    assert len(calls[0]) == 5  # only the prefix of the hash was sent


async def test_a_password_that_is_not_in_the_list_is_accepted(client, breach_check):
    breach_check("00000AAAA:5\r\n11111BBBB:9")

    response = await client.post(
        "/api/auth/register", json={"email": EMAIL, "password": PASSWORD}
    )

    assert response.status_code == 201


async def test_padding_entries_are_not_matches(breach_check):
    breach_check(f"{suffix_of('hunter2-hunter2')}:0")

    assert await passwords.is_breached("hunter2-hunter2") is False


async def test_an_unreachable_service_never_blocks_a_sign_up(client, breach_check):
    breach_check(TimeoutError())

    response = await client.post(
        "/api/auth/register", json={"email": EMAIL, "password": PASSWORD}
    )

    assert response.status_code == 201


async def test_the_check_is_off_by_default(monkeypatch):
    async def boom(prefix):
        raise AssertionError("must not be called")

    monkeypatch.setattr(passwords, "_fetch_range", boom)

    assert await passwords.is_breached("anything") is False


async def test_a_password_equal_to_the_email_is_refused(client):
    response = await client.post(
        "/api/auth/register",
        json={"email": "someone@example.com", "password": "someone@example.com"},
    )

    assert response.status_code == 422


# --- forgot and reset ------------------------------------------------------------------


async def forgot(client, email):
    return await client.post("/api/auth/forgot-password", json={"email": email})


async def reset(client, token, password=NEW_PASSWORD):
    return await client.post(
        "/api/auth/reset-password", json={"token": token, "new_password": password}
    )


async def test_forgot_password_answers_the_same_for_known_and_unknown_addresses(
    client, mailer
):
    await create_user(client, EMAIL)

    known = await forgot(client, EMAIL)
    unknown = await forgot(client, "nobody@example.com")

    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert known.status_code == 202
    assert [m.to for m in mailer.sent if "Reset" in m.subject] == [EMAIL]


async def test_the_reset_email_links_to_the_page_with_a_token(client, mailer):
    await create_user(client, EMAIL)

    await forgot(client, EMAIL)

    assert f"{settings.PUBLIC_BASE_URL}/#/reset-password?token=" in mailer.sent[-1].body


async def test_the_token_is_stored_only_as_a_hash(client, mailer, db):
    await create_user(client, EMAIL)
    await forgot(client, EMAIL)

    secret = mailer.last_secret()
    stored = await db.scalars(select(OneTimeToken.token_hash))

    assert secret not in stored.all()


async def test_a_reset_sets_the_password_and_ends_every_session(client, mailer):
    await create_user(client, EMAIL)
    session = await login_headers(client, EMAIL)
    await forgot(client, EMAIL)

    response = await reset(client, mailer.last_secret())

    assert response.status_code == 204
    assert (await client.get("/api/users/me", headers=session)).status_code == 401
    assert (await login(client, password=PASSWORD)).status_code == 401
    assert (await login(client, password=NEW_PASSWORD)).status_code == 200


async def test_a_reset_link_works_only_once(client, mailer):
    await create_user(client, EMAIL)
    await forgot(client, EMAIL)
    secret = mailer.last_secret()
    await reset(client, secret)

    again = await reset(client, secret, "yet-another-password-3")

    assert again.status_code == 422
    assert (await login(client, password=NEW_PASSWORD)).status_code == 200


async def test_a_newer_reset_email_cancels_the_older_link(client, mailer):
    await create_user(client, EMAIL)
    await forgot(client, EMAIL)
    older = mailer.last_secret()
    await forgot(client, EMAIL)

    assert (await reset(client, older)).status_code == 422
    assert (await reset(client, mailer.last_secret())).status_code == 204


async def test_an_expired_reset_link_is_refused(client, mailer, db):
    await create_user(client, EMAIL)
    await forgot(client, EMAIL)
    await db.execute(
        update(OneTimeToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )

    assert (await reset(client, mailer.last_secret())).status_code == 422


@pytest.mark.parametrize("token", ["nope", "x" * 43, "a" * 201])
async def test_a_made_up_reset_token_is_refused(client, token):
    assert (await reset(client, token)).status_code == 422


async def test_the_two_kinds_of_link_are_not_interchangeable(client, mailer):
    await create_user(client, EMAIL)
    await client.post(
        "/api/auth/resend-verification", headers=await login_headers(client, EMAIL)
    )
    verification_secret = mailer.last_secret()

    assert (await reset(client, verification_secret)).status_code == 422


async def test_a_reset_with_a_weak_new_password_keeps_the_link_valid(client, mailer):
    await create_user(client, EMAIL)
    await forgot(client, EMAIL)
    secret = mailer.last_secret()

    assert (await reset(client, secret, "short")).status_code == 422
    assert (await reset(client, secret)).status_code == 204


async def test_a_reset_also_proves_the_address(client, mailer):
    await create_user(client, EMAIL)
    await forgot(client, EMAIL)
    await reset(client, mailer.last_secret())

    headers = await login_headers(client, EMAIL, NEW_PASSWORD)

    assert (await client.get("/api/users/me", headers=headers)).json()[
        "email_verified"
    ] is True


async def test_forgot_password_is_limited_per_ip(client, mailer, monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_MAX_PER_IP", 2)

    statuses = [(await forgot(client, f"u{i}@example.com")).status_code for i in range(3)]

    assert statuses == [202, 202, 429]


# --- verify email ----------------------------------------------------------------------


async def test_registering_sends_a_verification_email(client, mailer):
    await create_user(client, EMAIL)

    (email,) = mailer.sent
    assert email.to == EMAIL
    assert "#/verify-email?token=" in email.body


async def test_a_new_account_is_not_verified(client):
    user = await create_user(client, EMAIL)

    assert user["email_verified"] is False


async def test_the_link_verifies_the_address(client, mailer):
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)

    response = await client.post(
        "/api/auth/verify-email", json={"token": mailer.last_secret()}
    )

    assert response.status_code == 204
    assert (await client.get("/api/users/me", headers=headers)).json()[
        "email_verified"
    ] is True


async def test_a_verification_link_works_once(client, mailer):
    await create_user(client, EMAIL)
    secret = mailer.last_secret()
    await client.post("/api/auth/verify-email", json={"token": secret})

    again = await client.post("/api/auth/verify-email", json={"token": secret})

    assert again.status_code == 422


async def test_a_made_up_verification_token_is_refused(client):
    response = await client.post("/api/auth/verify-email", json={"token": "made-up"})

    assert response.status_code == 422


async def test_resend_sends_a_new_working_link_and_cancels_the_old(client, mailer):
    await create_user(client, EMAIL)
    old = mailer.last_secret()
    headers = await login_headers(client, EMAIL)

    response = await client.post("/api/auth/resend-verification", headers=headers)

    assert response.status_code == 202
    assert len(mailer.sent) == 2
    assert (
        await client.post("/api/auth/verify-email", json={"token": old})
    ).status_code == 422
    new = mailer.last_secret()
    assert (
        await client.post("/api/auth/verify-email", json={"token": new})
    ).status_code == 204


async def test_resend_for_a_verified_address_sends_nothing(client, mailer):
    await create_user(client, EMAIL)
    await client.post("/api/auth/verify-email", json={"token": mailer.last_secret()})
    headers = await login_headers(client, EMAIL)

    await client.post("/api/auth/resend-verification", headers=headers)

    assert len(mailer.sent) == 1


async def test_resend_is_limited(client, mailer, monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_MAX_PER_IP", 2)
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)

    statuses = [
        (await client.post("/api/auth/resend-verification", headers=headers)).status_code
        for _ in range(3)
    ]

    assert statuses == [202, 202, 429]


async def test_resend_needs_a_session(client):
    assert (await client.post("/api/auth/resend-verification")).status_code == 401


async def test_extraction_needs_a_verified_address_when_it_is_required(
    client, mailer, monkeypatch
):
    monkeypatch.setattr(settings, "REQUIRE_EMAIL_VERIFICATION", True)
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)

    refused = await client.post("/api/invoices/extract", json={"text": "x"}, headers=headers)
    await client.post("/api/auth/verify-email", json={"token": mailer.last_secret()})
    allowed = await client.post("/api/invoices/extract", json={"text": "x"}, headers=headers)

    assert refused.status_code == 403
    assert allowed.status_code != 403


async def test_the_rest_of_the_api_does_not_need_verification(client, mailer, monkeypatch):
    monkeypatch.setattr(settings, "REQUIRE_EMAIL_VERIFICATION", True)
    await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)

    assert (await client.get("/api/invoices", headers=headers)).status_code == 200


# --- the tokens table ------------------------------------------------------------------


async def test_old_tokens_are_cleaned_up_when_a_new_one_is_issued(client, mailer, db):
    await create_user(client, EMAIL)
    await db.execute(
        update(OneTimeToken).values(expires_at=datetime.now(UTC) - timedelta(days=3))
    )
    await forgot(client, EMAIL)

    remaining = (await db.scalars(select(OneTimeToken))).all()
    assert [t.purpose for t in remaining] == [TokenPurpose.RESET_PASSWORD]


# --- export ----------------------------------------------------------------------------


async def test_the_export_holds_the_users_own_data_only(
    client, headers_a, headers_b, make_supplier, make_invoice, make_category
):
    supplier = await make_supplier(headers_a, "Acme")
    await make_invoice(headers_a, supplier["id"])
    await make_category(headers_a, "Mine")
    other = await make_supplier(headers_b, "Theirs")
    await make_invoice(headers_b, other["id"], number="B-1")

    body = (await client.get("/api/users/me/export", headers=headers_a)).json()

    assert body["user"]["email"] == "a@example.com"
    assert [s["name"] for s in body["suppliers"]] == ["Acme"]
    assert [i["number"] for i in body["invoices"]] == ["INV-2026-0001"]
    assert [c["name"] for c in body["categories"]] == ["Mine"]
    flat = str(body)
    assert "hashed_password" not in flat and "$argon2" not in flat


async def test_the_export_needs_a_session(client):
    assert (await client.get("/api/users/me/export")).status_code == 401


# --- delete the account ----------------------------------------------------------------


async def delete_account(client, headers, password=PASSWORD):
    return await client.request(
        "DELETE", "/api/users/me", json={"password": password}, headers=headers
    )


async def test_deleting_the_account_removes_the_user_and_all_their_data(
    client, db, headers_a, make_supplier, make_invoice, make_category
):
    supplier = await make_supplier(headers_a)
    await make_invoice(headers_a, supplier["id"])
    await make_category(headers_a)
    user_id = await user_id_of(client, headers_a)

    response = await delete_account(client, headers_a)

    assert response.status_code == 204
    assert (
        await db.scalar(select(func.count()).select_from(User).where(User.id == user_id)) == 0
    )
    for model in (Invoice, Supplier, OneTimeToken):
        count = await db.scalar(
            select(func.count()).select_from(model).where(model.user_id == user_id)
        )
        assert count == 0
    assert (await client.get("/api/users/me", headers=headers_a)).status_code == 401
    assert (await login(client, "a@example.com")).status_code == 401


async def test_deleting_leaves_the_other_users_data_alone(
    client, headers_a, headers_b, make_supplier, make_invoice
):
    other = await make_supplier(headers_b)
    await make_invoice(headers_b, other["id"])

    await delete_account(client, headers_a)

    assert len((await client.get("/api/invoices", headers=headers_b)).json()) == 1


async def test_a_wrong_password_deletes_nothing(client, headers_a):
    response = await delete_account(client, headers_a, password="not-mine")

    assert response.status_code == 422
    assert (await client.get("/api/users/me", headers=headers_a)).status_code == 200


async def test_deleting_needs_the_password_in_the_body(client, headers_a):
    response = await client.request("DELETE", "/api/users/me", headers=headers_a)

    assert response.status_code == 422


async def test_deleting_an_account_does_not_reset_the_spending_of_the_service(
    client, db, headers_a
):
    user_id = await user_id_of(client, headers_a)
    await add_llm_call(db, user_id, "0.25")

    await delete_account(client, headers_a)

    calls = (await db.scalars(select(LlmCall))).all()
    assert [(c.user_id, str(c.cost_usd)) for c in calls] == [(None, "0.25000000")]


async def test_old_model_calls_are_forgotten_after_the_retention_period(client, db, headers_a):
    from invoice_api.services.extraction import Attempt, AttemptOutcome
    from invoice_api.services.llm_usage import record_attempts

    user_id = await user_id_of(client, headers_a)
    await add_llm_call(
        db,
        user_id,
        "0.01",
        created_at=datetime.now(UTC) - timedelta(days=settings.LLM_CALLS_RETENTION_DAYS + 1),
    )
    await add_llm_call(db, user_id, "0.02")

    await record_attempts(
        db,
        user_id,
        [Attempt(AttemptOutcome.OK, input_tokens=1, output_tokens=1, latency_ms=1)],
        model="m",
    )

    assert len((await db.scalars(select(LlmCall))).all()) == 2


# --- login keeps no trace of a success ----------------------------------------------------


async def test_a_successful_login_does_not_count_against_the_limit(client, db):
    await create_user(client, EMAIL)

    for _ in range(3):
        await login(client)

    failures = select(func.count()).where(
        RateLimitEvent.action == RateLimitAction.LOGIN_FAILED
    )
    assert await db.scalar(failures) == 0


async def test_sign_ins_are_limited_per_address_even_with_the_right_password(
    client, monkeypatch
):
    """Each one costs a password hash: an account of one's own is no free way to ask."""
    monkeypatch.setattr(settings, "LOGIN_MAX_PER_IP", 2)
    await create_user(client, EMAIL)

    statuses = [(await login(client)).status_code for _ in range(3)]
    async with make_client(("203.0.113.9", 5000)) as other:
        elsewhere = await login(other)

    assert statuses == [200, 200, 429]
    assert elsewhere.status_code == 200


async def test_a_mailbox_gets_a_few_reset_emails_whoever_asks(client, mailer, monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_MAX_PER_ADDRESS", 2)
    await create_user(client, EMAIL)
    mailer.sent.clear()

    answers = []
    for i in range(4):
        async with make_client((f"203.0.113.{i}", 5000)) as other:
            answers.append(await forgot(other, EMAIL.upper()))

    assert len(mailer.sent) == 2
    # Whoever asks is told the same, and the last link that was sent still works.
    assert {(a.status_code, a.text) for a in answers} == {(202, answers[0].text)}
    assert (await reset(client, mailer.last_secret())).status_code == 204


async def test_registering_and_deleting_in_a_loop_does_not_flood_a_mailbox(
    client, mailer, monkeypatch
):
    monkeypatch.setattr(settings, "EMAIL_MAX_PER_ADDRESS", 2)
    monkeypatch.setattr(settings, "REGISTER_MAX_PER_IP", 100)

    for _ in range(4):
        await create_user(client, EMAIL)
        headers = await login_headers(client, EMAIL)
        gone = await client.request(
            "DELETE", "/api/users/me", json={"password": PASSWORD}, headers=headers
        )
        assert gone.status_code == 204

    assert len(mailer.sent) == 2


# --- getting an account back ---------------------------------------------------------------
# Somebody else has the password or a session. What the owner does must put them out.


async def add_webhook(db, user_id):
    db.add(Webhook(user_id=user_id, url="https://evil.example", events=[], salt="0" * 32))
    await db.commit()


async def active_webhooks(db):
    return await db.scalar(
        select(func.count()).select_from(Webhook).where(Webhook.disabled_at.is_(None))
    )


async def test_a_reset_switches_the_webhooks_off(client, mailer, db):
    user = await create_user(client, EMAIL)
    await add_webhook(db, user["id"])
    await forgot(client, EMAIL)

    await reset(client, mailer.last_secret())

    assert await active_webhooks(db) == 0


async def test_changing_the_password_switches_the_webhooks_off(client, headers_b, db):
    user = await create_user(client, EMAIL)
    await add_webhook(db, user["id"])
    await add_webhook(db, await user_id_of(client, headers_b))

    await change(client, await login_headers(client, EMAIL))

    assert await active_webhooks(db) == 1  # the one of the other user


_INTRUDERS = "a-password-for-the-tests-7"


async def test_a_change_of_password_that_was_running_cannot_undo_a_reset(
    client, mailer, db, monkeypatch
):
    """The intruder knows the old password and keeps asking for a change. The owner's reset
    arrives while one of those requests is hashing."""
    await create_user(client, EMAIL)
    intruder = await login_headers(client, EMAIL)
    await forgot(client, EMAIL)
    real_hash = auth.hash_password_async

    async def reset_meanwhile(password):
        if password == _INTRUDERS:
            monkeypatch.setattr(auth, "hash_password_async", real_hash)
            assert (await reset(client, mailer.last_secret())).status_code == 204
        return await real_hash(password)

    monkeypatch.setattr(auth, "hash_password_async", reset_meanwhile)

    response = await change(client, intruder, new=_INTRUDERS)

    assert response.status_code == 401
    assert (await login(client, password=NEW_PASSWORD)).status_code == 200
    assert (await login(client, password=_INTRUDERS)).status_code == 401


async def test_nothing_is_added_for_a_session_that_has_just_ended(client, db, monkeypatch):
    """A key or a webhook asked for before the reset, and written after it."""
    user = await create_user(client, EMAIL)
    headers = await login_headers(client, EMAIL)
    real_lock = dependencies.lock_account

    async def ended_meanwhile(db, user_id, token_version):
        await db.execute(update(User).values(token_version=User.token_version + 1))
        await real_lock(db, user_id, token_version)

    monkeypatch.setattr(api_keys, "lock_account", ended_meanwhile)

    response = await client.post(
        "/api/api-keys", json={"password": PASSWORD, "name": "k"}, headers=headers
    )

    assert response.status_code == 401
    assert await db.scalar(select(func.count()).select_from(ApiKey)) == 0
    assert user["id"]


async def test_a_change_of_password_cancels_the_reset_links(client, mailer):
    await create_user(client, EMAIL)
    await forgot(client, EMAIL)

    await change(client, await login_headers(client, EMAIL))

    assert (
        await reset(client, mailer.last_secret(), "from-the-old-link-1")
    ).status_code == 422


async def turn_two_factor_on(db):
    await db.execute(update(User).values(totp_enabled_at=func.now(), totp_salt="0" * 32))
    await db.commit()


async def test_whoever_owns_the_mailbox_gets_an_address_that_a_stranger_registered(
    client, mailer, db
):
    """The stranger never verified it, and turned two-factor on to keep it."""
    await create_user(client, EMAIL)
    await turn_two_factor_on(db)
    await forgot(client, EMAIL)

    await reset(client, mailer.last_secret())

    assert (await login(client, password=NEW_PASSWORD)).status_code == 200


async def test_a_reset_keeps_the_second_factor_of_a_verified_account(client, mailer, db):
    """The mailbox alone must not be enough to take it off."""
    await create_user(client, EMAIL)
    await turn_two_factor_on(db)
    await db.execute(update(User).values(email_verified_at=func.now()))
    await db.commit()
    await forgot(client, EMAIL)

    await reset(client, mailer.last_secret())

    refused = await login(client, password=NEW_PASSWORD)
    assert refused.status_code == 401
    assert refused.json()["code"] == "second_factor_required"


async def test_a_made_up_reset_link_costs_no_hash_and_is_limited(client, monkeypatch):
    async def must_not_run(password):
        raise AssertionError("hashed for a link that does not exist")

    monkeypatch.setattr(auth, "hash_password_async", must_not_run)
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 2)

    statuses = [(await reset(client, "x" * 43)).status_code for _ in range(3)]

    assert statuses == [422, 422, 429]


async def test_good_resets_are_not_counted(client, mailer, monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 1)
    await create_user(client, EMAIL)

    for number in range(2):
        await forgot(client, EMAIL)
        done = await reset(client, mailer.last_secret(), f"another-password-{number}")
        assert done.status_code == 204


async def test_the_email_is_refused_as_a_new_password_too(client, mailer):
    await create_user(client, EMAIL)
    await forgot(client, EMAIL)

    changed = await change(client, await login_headers(client, EMAIL), new=EMAIL.upper())
    done = await reset(client, mailer.last_secret(), EMAIL)

    assert changed.status_code == done.status_code == 422
    assert "email address" in changed.json()["detail"]


async def test_only_one_export_at_a_time_each(client, headers_a, headers_b, monkeypatch):
    gate, entered = asyncio.Event(), asyncio.Event()
    real = users.read_in_parts

    async def slow(db, stmt):
        entered.set()
        await gate.wait()
        return await real(db, stmt)

    monkeypatch.setattr(users, "read_in_parts", slow)
    first = asyncio.create_task(client.get("/api/users/me/export", headers=headers_a))
    await entered.wait()

    async with asyncio.timeout(5):  # without the limit it would wait for the gate too
        refused = await client.get("/api/users/me/export", headers=headers_a)
    csv_refused = await client.get("/api/invoices/export.csv", headers=headers_a)
    somebody_else = await client.get("/api/invoices/export.csv", headers=headers_b)
    gate.set()

    assert refused.status_code == csv_refused.status_code == 429
    assert somebody_else.status_code == 200
    assert (await first).status_code == 200
    assert (await client.get("/api/users/me/export", headers=headers_a)).status_code == 200


async def test_the_export_holds_the_trash_the_history_and_the_names_of_the_keys(
    client, headers_a, headers_b, make_supplier, make_invoice
):
    supplier = await make_supplier(headers_a, "Acme")
    kept = await make_invoice(headers_a, supplier["id"], number="KEPT")
    await client.patch(
        f"/api/invoices/{kept['id']}", json={"number": "NEW"}, headers=headers_a
    )
    gone = await make_invoice(headers_a, supplier["id"], number="GONE")
    await client.delete(f"/api/invoices/{gone['id']}", headers=headers_a)
    key = await client.post(
        "/api/api-keys", json={"password": PASSWORD, "name": "script"}, headers=headers_a
    )

    body = (await client.get("/api/users/me/export", headers=headers_a)).json()
    others = (await client.get("/api/users/me/export", headers=headers_b)).json()

    assert [t["invoice"]["number"] for t in body["trash"]] == ["GONE"]
    (change,) = body["invoice_changes"]
    assert (change["invoice_id"], change["old_value"], change["new_value"]) == (
        kept["id"],
        "KEPT",
        "NEW",
    )
    assert [k["name"] for k in body["api_keys"]] == ["script"]
    assert "api_key_created" in {e["event"] for e in body["audit_trail"]}
    assert body["webhooks"] == []
    assert key.json()["key"] not in str(body) and "key_hash" not in str(body)
    assert others["trash"] == others["invoice_changes"] == others["api_keys"] == []

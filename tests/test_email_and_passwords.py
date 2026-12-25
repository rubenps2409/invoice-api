"""The mailers and the breached-password check, without a network."""

import hashlib
import logging
import smtplib
from unittest.mock import MagicMock, patch

import httpx2
import pytest
from pydantic import SecretStr

from invoice_api.config import Environment, settings
from invoice_api.services import email as email_module
from invoice_api.services import passwords
from invoice_api.services.email import (
    DiscardMailer,
    Email,
    LogMailer,
    SmtpMailer,
    get_mailer,
    verification_email,
)

MESSAGE = Email(to="a@example.com", subject="Hello", body="secret-link-123")


@pytest.fixture
def smtp_settings(monkeypatch):
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(settings, "SMTP_FROM", "noreply@example.test")
    monkeypatch.setattr(settings, "SMTP_PORT", 2525)
    monkeypatch.setattr(settings, "SMTP_STARTTLS", True)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "user")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", SecretStr("pw"))


# --- mailers ----------------------------------------------------------------------------


async def test_smtp_mailer_sends_over_starttls_with_login(smtp_settings):
    smtp = MagicMock()
    smtp.__enter__.return_value = smtp
    with patch.object(email_module.smtplib, "SMTP", return_value=smtp) as factory:
        await SmtpMailer().send(MESSAGE)

    factory.assert_called_once_with("smtp.example.test", 2525, timeout=10)
    smtp.starttls.assert_called_once()
    smtp.login.assert_called_once_with("user", "pw")
    sent = smtp.send_message.call_args.args[0]
    assert sent["To"] == "a@example.com"
    assert sent["From"] == "noreply@example.test"
    assert "secret-link-123" in sent.get_content()


async def test_smtp_mailer_skips_tls_and_login_when_not_configured(smtp_settings, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_STARTTLS", False)
    monkeypatch.setattr(settings, "SMTP_USERNAME", None)
    smtp = MagicMock()
    smtp.__enter__.return_value = smtp
    with patch.object(email_module.smtplib, "SMTP", return_value=smtp):
        await SmtpMailer().send(MESSAGE)

    smtp.starttls.assert_not_called()
    smtp.login.assert_not_called()
    smtp.send_message.assert_called_once()


async def test_a_smtp_failure_never_raises_and_never_logs_the_message(smtp_settings, caplog):
    with (
        patch.object(email_module.smtplib, "SMTP", side_effect=OSError("down")),
        caplog.at_level(logging.ERROR),
    ):
        await SmtpMailer().send(MESSAGE)

    assert "email could not be sent" in caplog.text
    assert "secret-link-123" not in caplog.text


async def test_the_log_mailer_prints_the_whole_message(caplog):
    with caplog.at_level(logging.INFO, logger="invoice_api.services.email"):
        await LogMailer().send(MESSAGE)

    assert "secret-link-123" in caplog.text


async def test_the_discard_mailer_keeps_the_link_out_of_the_log(caplog):
    with caplog.at_level(logging.WARNING, logger="invoice_api.services.email"):
        await DiscardMailer().send(MESSAGE)

    assert "not sent" in caplog.text
    assert "secret-link-123" not in caplog.text


@pytest.mark.parametrize(
    ("host", "environment", "expected"),
    [
        ("smtp.example.test", Environment.PRODUCTION, SmtpMailer),
        (None, Environment.DEVELOPMENT, LogMailer),
        (None, Environment.PRODUCTION, DiscardMailer),
    ],
)
async def test_the_mailer_follows_the_configuration(monkeypatch, host, environment, expected):
    monkeypatch.setattr(settings, "SMTP_HOST", host)
    monkeypatch.setattr(settings, "SMTP_FROM", "noreply@example.test")
    monkeypatch.setattr(settings, "ENVIRONMENT", environment)

    assert isinstance(await get_mailer(), expected)


def test_the_verification_link_carries_the_token(monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "https://demo.example.test/")

    mail = verification_email("a@example.com", "tok123")

    assert "https://demo.example.test/#/verify-email?token=tok123" in mail.body
    assert "//#" not in mail.body


# --- breached passwords -------------------------------------------------------------------


def _suffix(password: str) -> str:
    return hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()[5:]


@pytest.fixture
def check_on(monkeypatch):
    monkeypatch.setattr(settings, "BREACHED_PASSWORD_CHECK", True)


async def test_a_listed_password_is_breached(check_on, monkeypatch):
    async def fake(prefix):
        return f"0000000000000000000000000000000000A:3\r\n{_suffix('hunter2')}:42\r\n"

    monkeypatch.setattr(passwords, "_fetch_range", fake)

    assert await passwords.is_breached("hunter2") is True


async def test_a_padding_line_with_a_zero_count_is_not_a_match(check_on, monkeypatch):
    async def fake(prefix):
        return f"{_suffix('hunter2')}:0\r\n"

    monkeypatch.setattr(passwords, "_fetch_range", fake)

    assert await passwords.is_breached("hunter2") is False


async def test_only_the_five_character_prefix_is_sent(check_on, monkeypatch):
    seen = []

    async def fake(prefix):
        seen.append(prefix)
        return ""

    monkeypatch.setattr(passwords, "_fetch_range", fake)
    await passwords.is_breached("hunter2")

    assert len(seen[0]) == 5
    assert _suffix("hunter2") not in seen[0]


async def test_an_unreachable_service_accepts_the_password(check_on, monkeypatch, caplog):
    async def boom(prefix):
        raise TimeoutError

    monkeypatch.setattr(passwords, "_fetch_range", boom)

    assert await passwords.is_breached("hunter2") is False
    assert "unavailable" in caplog.text


async def test_the_check_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(settings, "BREACHED_PASSWORD_CHECK", False)

    async def fail(prefix):
        raise AssertionError("must not be called")

    monkeypatch.setattr(passwords, "_fetch_range", fail)

    assert await passwords.is_breached("hunter2") is False


# --- the local list of common passwords ---------------------------------------------------


@pytest.mark.parametrize("password", ["password123", "PASSWORD123", "Qwerty123", "12345678"])
async def test_a_common_password_is_refused_even_with_the_remote_check_off(
    password, monkeypatch
):
    monkeypatch.setattr(settings, "BREACHED_PASSWORD_CHECK", False)

    assert await passwords.is_breached(password) is True


async def test_a_common_password_is_refused_when_the_service_is_down(check_on, monkeypatch):
    async def down(prefix):
        raise httpx2.ConnectError("no network")

    monkeypatch.setattr(passwords, "_fetch_range", down)

    assert await passwords.is_breached("welcome123") is True
    assert await passwords.is_breached("a-long-unusual-passphrase-7") is False


def test_the_list_only_holds_passwords_the_policy_would_accept_by_length():
    from invoice_api.schemas.user import PASSWORD_MIN_LENGTH
    from invoice_api.services.common_passwords import COMMON_PASSWORDS

    assert all(len(p) >= PASSWORD_MIN_LENGTH for p in COMMON_PASSWORDS)
    assert all(p == p.casefold() for p in COMMON_PASSWORDS)
    assert len(COMMON_PASSWORDS) > 100


async def test_a_refused_address_is_not_written_to_the_log(smtp_settings, caplog):
    refused = smtplib.SMTPRecipientsRefused(
        {"secret-name@example.com": (550, b"no such user")}
    )
    smtp = MagicMock()
    smtp.__enter__.return_value = smtp
    smtp.send_message.side_effect = refused
    with patch.object(email_module.smtplib, "SMTP", return_value=smtp):
        await SmtpMailer().send(Email("secret-name@example.com", "s", "b"))

    assert "SMTPRecipientsRefused" in caplog.text
    assert "secret-name" not in caplog.text

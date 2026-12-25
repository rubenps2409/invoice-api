"""Outgoing email: the verification and password-reset messages.

No mail service is required to run the API. With SMTP_HOST set, messages go out over
SMTP; without it, development logs the message (so the link can be clicked from the
terminal) and production logs that nothing was sent, never the message itself: it
holds a secret link.
"""

import asyncio
import logging
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage as MimeMessage
from typing import Protocol

from invoice_api.config import Environment, settings

logger = logging.getLogger(__name__)

_SMTP_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    body: str


class Mailer(Protocol):
    async def send(self, email: Email) -> None: ...


class SmtpMailer:
    async def send(self, email: Email) -> None:
        try:
            await asyncio.to_thread(self._send, email)
        except Exception as exc:  # a mail failure must never break the request that asked
            # Only the kind of error: its message can carry the address it was for.
            logger.error("email could not be sent (smtp): %s", type(exc).__name__)

    @staticmethod
    def _send(email: Email) -> None:
        message = MimeMessage()
        message["From"] = settings.SMTP_FROM or ""
        message["To"] = email.to
        message["Subject"] = email.subject
        message.set_content(email.body)
        with smtplib.SMTP(
            settings.SMTP_HOST or "", settings.SMTP_PORT, timeout=_SMTP_TIMEOUT_SECONDS
        ) as smtp:
            if settings.SMTP_STARTTLS:
                smtp.starttls(context=ssl.create_default_context())
            if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                smtp.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD.get_secret_value())
            smtp.send_message(message)


class LogMailer:
    """Development: print the whole message, links included."""

    async def send(self, email: Email) -> None:
        logger.info("email to %s\nsubject: %s\n%s", email.to, email.subject, email.body)


class DiscardMailer:
    """Production without SMTP: say so, and keep the secret link out of the logs."""

    async def send(self, email: Email) -> None:
        logger.warning("email not sent: SMTP_HOST is not configured (%s)", email.subject)


async def get_mailer() -> Mailer:
    """FastAPI dependency; tests replace it with one that remembers what it was given."""
    if settings.SMTP_HOST and settings.SMTP_FROM:
        return SmtpMailer()
    if settings.ENVIRONMENT is Environment.DEVELOPMENT:
        return LogMailer()
    return DiscardMailer()


def verification_email(to: str, token: str) -> Email:
    link = f"{settings.PUBLIC_BASE_URL.rstrip('/')}/#/verify-email?token={token}"
    return Email(
        to=to,
        subject="Confirm your email address",
        body=(
            "Open this link to confirm your email address for Invoice API:\n\n"
            f"{link}\n\n"
            f"It works once and expires in {settings.EMAIL_VERIFICATION_EXPIRE_HOURS} hours. "
            "If you did not create an account, ignore this message."
        ),
    )


def password_reset_email(to: str, token: str) -> Email:
    link = f"{settings.PUBLIC_BASE_URL.rstrip('/')}/#/reset-password?token={token}"
    return Email(
        to=to,
        subject="Reset your password",
        body=(
            "Open this link to choose a new password for Invoice API:\n\n"
            f"{link}\n\n"
            f"It works once and expires in {settings.PASSWORD_RESET_EXPIRE_MINUTES} minutes. "
            "If you did not ask for it, ignore this message: your password has not changed."
        ),
    )


def new_sign_in_email(to: str, when: datetime) -> Email:
    return Email(
        to=to,
        subject="New sign-in to your account",
        body=(
            "Your Invoice API account was signed in to from a network it had not been "
            f"used from before, on {when:%Y-%m-%d at %H:%M} UTC.\n\n"
            "If it was you, there is nothing to do. If not, change your password now "
            "(that also ends every other session) and revoke any API key you do not "
            "recognise."
        ),
    )


def lockout_email(to: str, when: datetime, *, password_known: bool) -> Email:
    advice = (
        "The password was right and only the two-factor code was wrong, so somebody knows "
        "your password: change it now."
        if password_known
        else "Your password was not guessed. If it is short or used somewhere else, change "
        "it, and turn on two-factor authentication."
    )
    return Email(
        to=to,
        subject="Several failed sign-ins to your account",
        body=(
            "Somebody failed to sign in to your Invoice API account several times in a row, "
            f"the last one on {when:%Y-%m-%d at %H:%M} UTC, and has been blocked for a "
            "while.\n\n"
            f"If it was you, there is nothing to do. If not: {advice}\n\n"
            "You will not get this message more than once a day."
        ),
    )

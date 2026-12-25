from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from invoice_api.constants import RATE_LIMIT_MAX_WINDOW_MINUTES

# The value .env.example ships with: it is public, so it must never sign tokens.
SECRET_KEY_PLACEHOLDER = "generate-one-with-python-secrets-token_hex-32"
# token_hex(32) gives 64 characters; HS256 wants at least 32 bytes of key.
SECRET_KEY_MIN_LENGTH = 32
METRICS_TOKEN_MIN_LENGTH = 24

OutputMode = Literal["json", "tool"]
Effort = Literal["low", "medium", "high"]


class Environment(StrEnum):
    DEVELOPMENT = "development"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # `NAME=` (or a compose file passing an empty value) means "not set".
        env_ignore_empty=True,
    )

    # production hides the API docs, formats logs as JSON and refuses to seed demo data.
    ENVIRONMENT: Environment = Environment.DEVELOPMENT
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # The interactive API docs. Unset: shown in development, hidden in production.
    ENABLE_DOCS: bool | None = None

    DATABASE_URL: str
    SECRET_KEY: str
    # Only HMAC algorithms: the key is a shared secret, and a free string here could
    # downgrade the signature to something that checks nothing.
    ALGORITHM: Literal["HS256", "HS384", "HS512"] = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    # A session is renewed while it is used, but after this long the password is asked again:
    # a stolen token cannot be renewed forever.
    SESSION_MAX_AGE_HOURS: int = Field(12, ge=1)

    @field_validator("DATABASE_URL")
    @classmethod
    def _use_the_psycopg_driver(cls, value: str) -> str:
        # Hosts hand out `postgres://` or `postgresql://`, which SQLAlchemy would read
        # as the psycopg2 driver. This project installs psycopg 3.
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value.removeprefix(prefix)
        return value

    @field_validator("SECRET_KEY")
    @classmethod
    def _secret_key_is_strong(cls, value: str) -> str:
        if value == SECRET_KEY_PLACEHOLDER or len(value) < SECRET_KEY_MIN_LENGTH:
            raise ValueError(
                f"SECRET_KEY must be at least {SECRET_KEY_MIN_LENGTH} characters and not "
                "the .env.example placeholder; generate one with "
                'python -c "import secrets; print(secrets.token_hex(32))"'
            )
        return value

    # Rotating the signing key of the session tokens without ending every session: set
    # JWT_SECRET_KEY to a new key and move the old one to JWT_PREVIOUS_SECRET_KEY; tokens
    # signed with it still work until they expire (ACCESS_TOKEN_EXPIRE_MINUTES), then
    # remove it. Unset, tokens are signed with SECRET_KEY. SECRET_KEY itself also derives
    # the two-factor secrets, the webhook secrets and the sign-in fingerprints, so changing
    # it resets those: rotate this one instead.
    JWT_SECRET_KEY: str | None = None
    JWT_PREVIOUS_SECRET_KEY: str | None = None

    @field_validator("JWT_SECRET_KEY", "JWT_PREVIOUS_SECRET_KEY")
    @classmethod
    def _jwt_keys_are_strong(cls, value: str | None) -> str | None:
        if value is not None and (
            value == SECRET_KEY_PLACEHOLDER or len(value) < SECRET_KEY_MIN_LENGTH
        ):
            raise ValueError(
                f"the JWT keys must be at least {SECRET_KEY_MIN_LENGTH} characters"
            )
        return value

    # Where the links in emails point: the public address of this service.
    PUBLIC_BASE_URL: str = "http://127.0.0.1:8000"
    # When true, extraction needs a verified email address. Off by default so the app runs
    # without a mail server; turn it on together with the SMTP_* settings.
    REQUIRE_EMAIL_VERIFICATION: bool = False
    EMAIL_VERIFICATION_EXPIRE_HOURS: int = Field(48, ge=1)
    PASSWORD_RESET_EXPIRE_MINUTES: int = Field(60, ge=5)
    # Look new passwords up in the Have I Been Pwned range API (only the first 5 characters
    # of the SHA-1 leave the server). A failure of that service never blocks a sign-up.
    BREACHED_PASSWORD_CHECK: bool = False

    # Outgoing email. Without SMTP_HOST nothing is sent: development logs the message
    # (links included), production only logs that it could not be sent.
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USERNAME: str | None = None
    SMTP_PASSWORD: SecretStr | None = None
    SMTP_FROM: str | None = None
    SMTP_STARTTLS: bool = True

    # LLM extraction. The key is optional so the app and the tests run without
    # it; the extraction service fails with a clear error if it is missing.
    ANTHROPIC_API_KEY: SecretStr | None = None
    LLM_MODEL: str = "claude-haiku-5-5"
    LLM_TIMEOUT_SECONDS: float = 30.0
    # "json": the model writes the JSON as text (what the eval measured). "tool": it fills
    # a function call whose arguments the API keeps well-formed. Run the eval before
    # changing it.
    LLM_OUTPUT_MODE: OutputMode = "json"
    # Mark the constant part of the prompt (instructions and examples) cacheable. Measured with
    # the real model: about 82% less billed input per call when calls come within 5 minutes.
    LLM_PROMPT_CACHING: bool = True

    # How much the model thinks before it answers. Unset: the model's own default. Run the eval
    # (`--effort`) before changing it.
    LLM_EFFORT: Effort | None = None

    # Bearer token that opens GET /api/v1/metrics. Unset: the endpoint does not exist (404).
    METRICS_TOKEN: SecretStr | None = None

    # Owner connection used only by Alembic (see docker/db-roles.sql). Unset: DATABASE_URL.
    MIGRATION_DATABASE_URL: str | None = None
    # Where to report a vulnerability, published at /.well-known/security.txt when set
    # (a mailto: or https: URL).
    SECURITY_CONTACT: str | None = None
    # The model for the retry after an invalid answer, if a stronger one is wanted there.
    # Its prices must be set too.
    LLM_FALLBACK_MODEL: str | None = None
    LLM_FALLBACK_INPUT_PRICE_PER_MTOK: Decimal | None = None
    LLM_FALLBACK_OUTPUT_PRICE_PER_MTOK: Decimal | None = None
    LLM_MAX_RETRIES: int = 2
    LLM_MAX_OUTPUT_TOKENS: int = 1024
    # Model calls in flight at once, per process. Past it, extraction answers 503.
    LLM_MAX_CONCURRENT_CALLS: int = Field(20, ge=1)
    # And of one user, so that two or three cannot take every slot. Past it, 429.
    LLM_MAX_CONCURRENT_CALLS_PER_USER: int = Field(3, ge=1)
    MAX_INVOICE_TEXT_CHARS: int = 20_000
    # Largest request body the server reads, checked before the JSON is parsed. 20 000
    # characters are at most 120 000 bytes once escaped, so this leaves room.
    MAX_REQUEST_BODY_BYTES: int = Field(256 * 1024, ge=1024)
    # PDF upload. The file is read in memory and dropped: it is never stored.
    MAX_UPLOAD_BYTES: int = Field(5 * 1024 * 1024, ge=1024)
    # How long the file may take to arrive.
    UPLOAD_TIMEOUT_SECONDS: float = Field(60.0, gt=0)
    MAX_PDF_PAGES: int = Field(10, ge=1)
    # Texts one batch extraction accepts (each one is a model call and counts for the budget).
    MAX_BATCH_ITEMS: int = Field(5, ge=1)
    # Personal API keys a user can have at once (revoked ones do not count).
    MAX_API_KEYS_PER_USER: int = Field(10, ge=1)
    # Tell the owner by email when the account is signed in to from a new place.
    NEW_SIGN_IN_EMAIL: bool = True
    # Tell the owner when failed sign-ins got somebody locked out (once a day at most).
    LOCKOUT_EMAIL: bool = True
    # Webhooks.
    MAX_WEBHOOKS_PER_USER: int = Field(5, ge=1)
    # For a whole attempt: finding the address, connecting and answering.
    WEBHOOK_TIMEOUT_SECONDS: float = Field(5.0, gt=0)
    # Failed deliveries in a row that switch a webhook off.
    WEBHOOK_MAX_CONSECUTIVE_FAILURES: int = Field(10, ge=1)
    # Plain http is for trying it locally: never in production.
    WEBHOOK_ALLOW_HTTP: bool = False
    # A scan has no text, so the whole file goes to the model, which charges per page.
    MAX_SCANNED_PDF_PAGES: int = Field(3, ge=1)
    # Each PDF is read in a process of its own: killed after this long, refused more memory
    # than this (Linux only), and at most this many at once.
    PDF_PARSE_TIMEOUT_SECONDS: float = Field(10.0, gt=0)
    PDF_PARSE_MEMORY_MB: int = Field(256, ge=128)
    PDF_MAX_CONCURRENT_PARSES: int = Field(2, ge=1)
    LLM_INPUT_PRICE_PER_MTOK: Decimal = Decimal("0.10")
    LLM_OUTPUT_PRICE_PER_MTOK: Decimal = Decimal("0.50")

    # Spending limits, in USD and on the estimated cost stored in llm_calls. A
    # day is a UTC calendar day. The extraction that crosses the limit is still
    # served, so the real spending can exceed it by one extraction.
    # The global one protects the money, not the availability: whoever registers
    # GLOBAL / USER accounts can exhaust it for everybody. Keep that ratio high
    # (tests/test_config.py), and the user budget big enough for real use.
    USER_DAILY_BUDGET_USD: Decimal = Decimal("0.05")
    GLOBAL_DAILY_BUDGET_USD: Decimal = Decimal("5.00")

    # Abuse limits of the auth endpoints, counted per client IP.
    # Plain request flood control for signed-in users, per process and per minute (kept
    # in memory: counting every request in the database would cost more than it saves).
    REQUESTS_PER_MINUTE_PER_USER: int = Field(300, ge=1)
    EXTRACTIONS_PER_MINUTE_PER_USER: int = Field(10, ge=1)

    # Database pool and timeouts: a slow query or a burst cannot hold the service forever.
    DB_POOL_SIZE: int = Field(5, ge=1)
    DB_MAX_OVERFLOW: int = Field(10, ge=0)
    DB_POOL_TIMEOUT_SECONDS: float = Field(10.0, gt=0)
    # 0 turns either off (for a pooler that rejects session settings).
    DB_STATEMENT_TIMEOUT_MS: int = Field(15_000, ge=0)
    # A transaction that nobody is using gives its connection back: no slow step (the model,
    # a PDF, a webhook) should have one open, and this is what happens if one does.
    DB_IDLE_IN_TRANSACTION_TIMEOUT_MS: int = Field(30_000, ge=0)

    # What one user can store. Far above real use: they keep one account from filling the
    # database of everybody. Invoices in the trash count too.
    MAX_INVOICES_PER_USER: int = Field(20_000, ge=1)
    MAX_SUPPLIERS_PER_USER: int = Field(2_000, ge=1)
    MAX_CATEGORIES_PER_USER: int = Field(200, ge=1)

    # The model-call log is kept this long: the budgets only need today.
    LLM_CALLS_RETENTION_DAYS: int = Field(90, ge=1)
    # A deleted invoice can be restored for this long, then it is gone for good.
    TRASH_RETENTION_DAYS: int = Field(30, ge=1)

    LOGIN_MAX_FAILURES_PER_IP_AND_EMAIL: int = Field(5, ge=1)
    LOGIN_MAX_FAILURES_PER_IP: int = Field(20, ge=1)
    # Sign-ins of any kind, right or wrong: each one costs a deliberately slow hash.
    LOGIN_MAX_PER_IP: int = Field(100, ge=1)
    LOGIN_WINDOW_MINUTES: int = Field(15, ge=1, le=RATE_LIMIT_MAX_WINDOW_MINUTES)
    # Password-reset and verification emails: per IP, and per account for the resend.
    EMAIL_MAX_PER_IP: int = Field(5, ge=1)
    # Per mailbox and kind of email, whoever asks: past it nothing is sent, and the answer
    # does not say so.
    EMAIL_MAX_PER_ADDRESS: int = Field(5, ge=1)
    EMAIL_WINDOW_MINUTES: int = Field(60, ge=1, le=RATE_LIMIT_MAX_WINDOW_MINUTES)
    # Wrong current passwords when changing a password or deleting an account, per user.
    PASSWORD_CHECK_MAX_FAILURES: int = Field(5, ge=1)
    PASSWORD_CHECK_WINDOW_MINUTES: int = Field(15, ge=1, le=RATE_LIMIT_MAX_WINDOW_MINUTES)
    REGISTER_MAX_PER_IP: int = Field(5, ge=1)
    REGISTER_WINDOW_MINUTES: int = Field(60, ge=1, le=RATE_LIMIT_MAX_WINDOW_MINUTES)

    @field_validator("METRICS_TOKEN")
    @classmethod
    def _metrics_token_is_long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < METRICS_TOKEN_MIN_LENGTH:
            raise ValueError(
                f"METRICS_TOKEN must be at least {METRICS_TOKEN_MIN_LENGTH} characters"
            )
        return value

    @model_validator(mode="after")
    def _fallback_model_has_prices(self) -> "Settings":
        if self.LLM_FALLBACK_MODEL and (
            self.LLM_FALLBACK_INPUT_PRICE_PER_MTOK is None
            or self.LLM_FALLBACK_OUTPUT_PRICE_PER_MTOK is None
        ):
            raise ValueError(
                "LLM_FALLBACK_MODEL needs LLM_FALLBACK_INPUT_PRICE_PER_MTOK and "
                "LLM_FALLBACK_OUTPUT_PRICE_PER_MTOK: the budgets are computed from prices"
            )
        return self

    @model_validator(mode="after")
    def _previous_jwt_key_is_a_different_one(self) -> "Settings":
        if self.JWT_PREVIOUS_SECRET_KEY and self.JWT_PREVIOUS_SECRET_KEY == (
            self.JWT_SECRET_KEY or self.SECRET_KEY
        ):
            raise ValueError(
                "JWT_PREVIOUS_SECRET_KEY must differ from the current signing key"
            )
        return self

    @model_validator(mode="after")
    def _no_plain_http_webhooks_in_production(self) -> "Settings":
        if self.WEBHOOK_ALLOW_HTTP and self.ENVIRONMENT is Environment.PRODUCTION:
            raise ValueError("WEBHOOK_ALLOW_HTTP is only for development")
        return self


settings = Settings()

from datetime import datetime
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
    validate_email,
)

from invoice_api.models.user import USER_EMAIL_MAX_LENGTH

PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128
# Long enough for the 256-bit secrets of the emailed links, short enough to refuse junk.
SECRET_TOKEN_MAX_LENGTH = 200

NewPassword = Annotated[
    str, Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)
]
# The current password is only compared, never judged: no minimum.
CurrentPassword = Annotated[str, Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)]

PASSWORD_IS_EMAIL_DETAIL = "the password must not be the email address"


def stored_email(typed: str) -> str:
    """An address as registering stores it (lower case, the domain in its own letters), so
    that signing in with what was typed then finds the account."""
    try:
        return validate_email(typed)[1].lower()
    except ValueError:
        return typed.strip().lower()


def is_the_email(password: str, email: str) -> bool:
    return password.lower() == email.lower()


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(max_length=USER_EMAIL_MAX_LENGTH)

    @field_validator("email")
    @classmethod
    def _lowercase_email(cls, value: str) -> str:
        return value.lower()

    password: NewPassword

    @model_validator(mode="after")
    def _password_is_not_the_email(self) -> Self:
        if is_the_email(self.password, self.email):
            raise ValueError(PASSWORD_IS_EMAIL_DETAIL)
        return self


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    email_verified: bool = False
    created_at: datetime | None = None


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: CurrentPassword
    new_password: NewPassword


class PasswordConfirmation(BaseModel):
    """Body of the requests that need the password again (deleting the account)."""

    model_config = ConfigDict(extra="forbid")

    password: CurrentPassword


class ForgotPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(max_length=USER_EMAIL_MAX_LENGTH)

    @field_validator("email")
    @classmethod
    def _lowercase_email(cls, value: str) -> str:
        return value.lower()


class ResetPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: Annotated[str, Field(min_length=1, max_length=SECRET_TOKEN_MAX_LENGTH)]
    new_password: NewPassword


class EmailToken(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: Annotated[str, Field(min_length=1, max_length=SECRET_TOKEN_MAX_LENGTH)]


class AuditEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event: str
    detail: str | None
    created_at: datetime

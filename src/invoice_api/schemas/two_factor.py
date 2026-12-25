from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from invoice_api.schemas.token import Token
from invoice_api.schemas.user import CurrentPassword

# An app code has six digits, a recovery code ten hex characters and a dash.
SecondFactorCode = Annotated[str, Field(min_length=6, max_length=20)]


class TwoFactorStatus(BaseModel):
    enabled: bool
    recovery_codes_left: int


class TwoFactorSetup(BaseModel):
    """What the authenticator app needs: scan the URI as a QR code, or type the secret."""

    secret: str
    otpauth_uri: str


class TwoFactorEnable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: CurrentPassword
    code: SecondFactorCode


class TwoFactorDisable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: CurrentPassword
    code: SecondFactorCode


class RecoveryCodesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: CurrentPassword
    code: SecondFactorCode


class RecoveryCodes(BaseModel):
    """Shown once. Each works one time."""

    recovery_codes: list[str]


class TwoFactorEnabled(RecoveryCodes, Token):
    """The other sessions ended: this one goes on with the token of the answer."""

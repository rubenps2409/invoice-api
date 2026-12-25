from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from invoice_api.models.api_key import ApiKeyScope
from invoice_api.schemas.common import Str100
from invoice_api.schemas.user import CurrentPassword

_DEFAULT_LIFE_DAYS = 90


class ApiKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: CurrentPassword
    name: Str100
    scope: ApiKeyScope = ApiKeyScope.READ
    expires_in_days: Annotated[
        int | None,
        Field(ge=1, le=365, description="`null`: it works until it is revoked"),
    ] = _DEFAULT_LIFE_DAYS


class ApiKeyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    prefix: str
    scope: ApiKeyScope
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreated(ApiKeyRead):
    """The only answer that carries the key itself."""

    key: str

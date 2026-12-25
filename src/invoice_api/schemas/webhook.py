from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from invoice_api.models.webhook import WEBHOOK_URL_MAX_LENGTH
from invoice_api.schemas.user import CurrentPassword

Event = Literal["invoice.created", "invoice.updated", "invoice.deleted"]


def _unique(events: list[str]) -> list[str]:
    return sorted(set(events))


class WebhookCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: CurrentPassword
    url: Annotated[str, Field(min_length=8, max_length=WEBHOOK_URL_MAX_LENGTH)]
    events: Annotated[list[Event], Field(min_length=1), AfterValidator(_unique)]


class WebhookRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    events: list[str]
    created_at: datetime
    disabled_at: datetime | None
    consecutive_failures: int
    last_delivery_at: datetime | None
    last_status_code: int | None


class WebhookCreated(WebhookRead):
    """The only answer that carries the signing secret."""

    secret: str


class WebhookTest(BaseModel):
    delivered: bool
    status_code: int | None

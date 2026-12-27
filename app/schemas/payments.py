"""Strict, provider-neutral payment webhook schemas."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PaymentWebhookData(BaseModel):
    """Payment fields carried under the evaluator's ``data`` object."""

    model_config = ConfigDict(extra="forbid", strict=True)

    order_id: int = Field(gt=0)
    amount: Decimal = Field(gt=0)


class PaymentWebhookRequest(BaseModel):
    """Strict request shape from the AccioJob webhook contract."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1, max_length=255)
    # The evaluator success event is the required contract. Retain accepted
    # failed-payment events so existing failure recording remains available.
    type: Literal["payment.succeeded", "payment.failed"]
    data: PaymentWebhookData

    @field_validator("id")
    @classmethod
    def reject_blank_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("id must not be blank.")
        return value


class PaymentWebhookResponse(BaseModel):
    """Non-sensitive acknowledgement of event processing."""

    event_id: str
    result: Literal["processed", "duplicate"]

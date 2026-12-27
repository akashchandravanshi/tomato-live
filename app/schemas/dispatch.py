"""Validated schemas for rider dispatch offer APIs."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class RiderOfferResponse(BaseModel):
    """Safe offer fields returned to the owning rider."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    rider_id: int
    status: str
    created_at: datetime
    expires_at: datetime
    responded_at: datetime | None


class RiderOfferListItem(BaseModel):
    """Evaluator-compatible minimal offer reference."""

    offer_id: str
    order_id: str


class RiderOffersResponse(BaseModel):
    """Wrapper returned by the rider offers list endpoint."""

    offers: list[RiderOfferListItem]

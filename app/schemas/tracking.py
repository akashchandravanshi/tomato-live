"""Validated schemas for rider location and customer tracking APIs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from app.models.enums import OrderStatus


class RiderLocationUpdateRequest(BaseModel):
    """Coordinates submitted by an authenticated rider."""

    model_config = ConfigDict(extra="forbid")

    latitude: FiniteFloat = Field(ge=-90, le=90)
    longitude: FiniteFloat = Field(ge=-180, le=180)


class RiderLocationStoredResponse(BaseModel):
    """Acknowledgement returned after Redis stores a location update."""

    status: Literal["stored"] = "stored"
    updated_at: datetime


class RiderLocationResponse(BaseModel):
    """Latest location made visible to the owning order customer."""

    latitude: float
    longitude: float
    updated_at: datetime


class OrderTrackingResponse(BaseModel):
    """Order state, assigned rider location and an approximate ETA."""

    order_id: int
    status: OrderStatus
    location_available: bool
    location: RiderLocationResponse | None
    eta_minutes: int | None
    eta_description: str

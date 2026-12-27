"""Validated request and response schemas for order APIs."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import ActorType, OrderStatus


class OrderCreateRequest(BaseModel):
    """Fields accepted when creating an order."""

    model_config = ConfigDict(extra="forbid")

    restaurant_id: int = Field(gt=0, strict=True)


class OrderStatusUpdateRequest(BaseModel):
    """Requested next status for an existing order."""

    model_config = ConfigDict(extra="forbid")

    status: OrderStatus


class OrderResponse(BaseModel):
    """Safe representation of persisted order attributes."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    customer_id: int
    restaurant_id: int
    rider_id: int | None
    status: OrderStatus
    total: Decimal | None
    created_at: datetime
    updated_at: datetime


class OrderHistoryResponse(BaseModel):
    """Safe representation of a persisted order status history record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    old_status: OrderStatus | None
    new_status: OrderStatus
    actor_type: ActorType
    actor_id: int | None
    created_at: datetime

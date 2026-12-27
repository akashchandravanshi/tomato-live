"""Tests for order request and response schemas."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.models.enums import ActorType, OrderStatus
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.schemas.orders import (
    OrderCreateRequest,
    OrderHistoryResponse,
    OrderResponse,
    OrderStatusUpdateRequest,
)


@pytest.mark.parametrize("restaurant_id", (1, 42))
def test_order_create_accepts_positive_restaurant_id(restaurant_id: int) -> None:
    request = OrderCreateRequest(restaurant_id=restaurant_id)

    assert request.restaurant_id == restaurant_id


@pytest.mark.parametrize("restaurant_id", (0, -1, "2", True))
def test_order_create_rejects_non_positive_or_non_integer_id(
    restaurant_id: object,
) -> None:
    with pytest.raises(ValidationError):
        OrderCreateRequest(restaurant_id=restaurant_id)


def test_order_create_rejects_unexpected_fields() -> None:
    with pytest.raises(ValidationError):
        OrderCreateRequest(restaurant_id=3, customer_id=9)


def test_status_update_accepts_existing_order_status() -> None:
    request = OrderStatusUpdateRequest(status=OrderStatus.CONFIRMED)

    assert request.status is OrderStatus.CONFIRMED


@pytest.mark.parametrize("status_value", ("NOT_A_STATUS", "confirmed", 1))
def test_status_update_rejects_invalid_status(status_value: object) -> None:
    with pytest.raises(ValidationError):
        OrderStatusUpdateRequest(status=status_value)


def test_status_update_rejects_unexpected_fields() -> None:
    with pytest.raises(ValidationError):
        OrderStatusUpdateRequest(status=OrderStatus.CONFIRMED, actor_id=4)


def test_order_response_serializes_model_attributes() -> None:
    created_at = datetime.now(timezone.utc)
    order = Order(
        id=5,
        customer_id=7,
        restaurant_id=11,
        rider_id=None,
        status=OrderStatus.PLACED,
        total=None,
        created_at=created_at,
        updated_at=created_at,
    )

    response = OrderResponse.model_validate(order)

    assert response.model_dump() == {
        "id": 5,
        "customer_id": 7,
        "restaurant_id": 11,
        "rider_id": None,
        "status": OrderStatus.PLACED,
        "total": None,
        "created_at": created_at,
        "updated_at": created_at,
    }


def test_order_response_preserves_a_known_decimal_total() -> None:
    created_at = datetime.now(timezone.utc)
    order = Order(
        id=5,
        customer_id=7,
        restaurant_id=11,
        rider_id=None,
        status=OrderStatus.PLACED,
        total=Decimal("12.50"),
        created_at=created_at,
        updated_at=created_at,
    )

    response = OrderResponse.model_validate(order)

    assert response.total == Decimal("12.50")


def test_order_history_response_serializes_model_attributes() -> None:
    created_at = datetime.now(timezone.utc)
    history = OrderStatusHistory(
        id=8,
        order_id=5,
        old_status=OrderStatus.PLACED,
        new_status=OrderStatus.CONFIRMED,
        actor_type=ActorType.RESTAURANT,
        actor_id=12,
        created_at=created_at,
    )

    response = OrderHistoryResponse.model_validate(history)

    assert response.model_dump() == {
        "id": 8,
        "order_id": 5,
        "old_status": OrderStatus.PLACED,
        "new_status": OrderStatus.CONFIRMED,
        "actor_type": ActorType.RESTAURANT,
        "actor_id": 12,
        "created_at": created_at,
    }

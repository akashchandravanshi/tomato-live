"""HTTP routes for order creation."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.enums import OrderStatus, UserRole
from app.models.user import User
from app.modules.auth.dependencies import require_roles
from app.modules.orders import service
from app.modules.orders.state_machine import InvalidOrderTransitionError
from app.schemas.orders import (
    OrderCreateRequest,
    OrderResponse,
    OrderStatusUpdateRequest,
)


router = APIRouter(prefix="/orders", tags=["orders"])


@router.get("/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: int,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.CUSTOMER)),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> OrderResponse:
    """Return an order only to its owning customer."""
    try:
        order = service.get_customer_order(db, current_user, order_id)
    except service.OrderNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        ) from None
    except service.OrderPersistenceError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Order service temporarily unavailable.",
        ) from None
    return OrderResponse.model_validate(order)


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order(
    request: OrderCreateRequest,
    response: Response,
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=255),
    ],
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.CUSTOMER)),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> OrderResponse:
    """Create a customer order or return the matching idempotent result."""
    if not idempotency_key.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Idempotency-Key must not be empty or whitespace-only.",
        )

    try:
        order, created = service.create_order(
            db,
            current_user,
            request,
            idempotency_key,
        )
    except service.OrderIdempotencyConflictError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency key was already used with a different request.",
        ) from None
    except service.RestaurantUnavailableError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found or unavailable.",
        ) from None
    except service.OrderPersistenceError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Order service temporarily unavailable.",
        ) from None

    response.status_code = (
        status.HTTP_201_CREATED if created else status.HTTP_200_OK
    )
    return OrderResponse.model_validate(order)


@router.post(
    "/{order_id}/status",
    response_model=OrderResponse,
)
def update_order_status(
    order_id: int,
    request: OrderStatusUpdateRequest,
    current_user: Annotated[
        User,
        Depends(
            require_roles(
                UserRole.CUSTOMER,
                UserRole.RESTAURANT,
                UserRole.RIDER,
            )
        ),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> OrderResponse:
    """Apply the status action supported for the authenticated actor's role."""
    if (
        current_user.role == UserRole.CUSTOMER
        and request.status is not OrderStatus.CANCELLED
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Customers may only request order cancellation.",
        )
    if (
        current_user.role == UserRole.RIDER
        and request.status is not OrderStatus.DELIVERED
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Riders may only request delivery completion.",
        )
    if (
        current_user.role == UserRole.RESTAURANT
        and request.status
        not in {
            OrderStatus.CONFIRMED,
            OrderStatus.PREPARING,
            OrderStatus.READY_FOR_PICKUP,
        }
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Restaurants may only advance restaurant order statuses.",
        )

    try:
        if current_user.role == UserRole.CUSTOMER:
            order = service.cancel_customer_order(db, current_user, order_id)
        elif current_user.role == UserRole.RIDER:
            order = service.complete_rider_delivery(db, current_user, order_id)
        else:
            order = service.update_restaurant_order_status(
                db,
                current_user,
                order_id,
                request.status,
            )
    except service.OrderNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        ) from None
    except service.RiderNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        ) from None
    except InvalidOrderTransitionError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Order cannot be cancelled from its current status."
                if current_user.role == UserRole.CUSTOMER
                else (
                    "Order cannot be delivered from its current status."
                    if current_user.role == UserRole.RIDER
                    else "Order cannot be marked ready from its current status."
                )
            ),
        ) from None
    except service.RiderActiveOrderInvariantError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Order cannot be completed right now.",
        ) from None
    except service.OrderPersistenceError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Order service temporarily unavailable.",
        ) from None

    return OrderResponse.model_validate(order)

"""Order creation operations."""

from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.enums import ActorType, OrderStatus
from app.models.dispatch_job import DispatchJob
from app.models.order import ORDER_IDEMPOTENCY_CONSTRAINT, Order
from app.models.order_history import OrderStatusHistory
from app.models.rider import Rider
from app.models.restaurant import Restaurant
from app.models.user import User
from app.schemas.orders import OrderCreateRequest
from app.modules.orders.state_machine import (
    InvalidOrderTransitionError,
    validate_order_transition,
)


class OrderIdempotencyConflictError(ValueError):
    """Raised when a customer reuses a key with a different request payload."""


class RestaurantUnavailableError(LookupError):
    """Raised when a new order targets a missing or inactive restaurant."""


class OrderPersistenceError(RuntimeError):
    """Raised when an order transaction cannot be safely persisted."""


class OrderNotFoundError(LookupError):
    """Raised when an order is missing or is not owned by the customer."""


class RiderNotFoundError(LookupError):
    """Raised when an authenticated user has no mapped rider account."""


class RiderActiveOrderInvariantError(ValueError):
    """Raised when a rider has no active order to decrement."""


def mark_restaurant_order_ready(
    db: Session,
    current_user: User,
    order_id: int,
) -> Order:
    """Mark an owned order ready and enqueue dispatch atomically."""
    return update_restaurant_order_status(
        db,
        current_user,
        order_id,
        OrderStatus.READY_FOR_PICKUP,
    )


def update_restaurant_order_status(
    db: Session,
    current_user: User,
    order_id: int,
    new_status: OrderStatus,
) -> Order:
    """Apply one restaurant transition, enqueueing dispatch only when ready."""
    now = datetime.now(timezone.utc)
    try:
        order = db.scalar(
            select(Order)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(
                Order.id == order_id,
                Restaurant.user_id == current_user.id,
            )
            .with_for_update(of=(Order, Restaurant))
        )
        if order is None:
            raise OrderNotFoundError

        old_status = order.status
        validate_order_transition(
            old_status,
            new_status,
            ActorType.RESTAURANT,
        )
        order.status = new_status
        order.updated_at = now
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=old_status,
                new_status=new_status,
                actor_type=ActorType.RESTAURANT,
                actor_id=current_user.id,
            )
        )
        if new_status is OrderStatus.READY_FOR_PICKUP:
            db.add(
                DispatchJob(
                    order_id=order.id,
                    status="PENDING",
                    next_attempt_at=now,
                )
            )
        db.commit()
        return order
    except (OrderNotFoundError, InvalidOrderTransitionError):
        _rollback_safely(db)
        raise
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OrderPersistenceError from None
    except Exception:
        _rollback_safely(db)
        raise


def create_order(
    db: Session,
    customer: User,
    request: OrderCreateRequest,
    idempotency_key: str,
) -> tuple[Order, bool]:
    """Create an order once per customer/key pair and record its initial status.

    The boolean result is true only when this call created the order.
    """
    try:
        existing_order = db.scalar(
            select(Order).where(
                Order.customer_id == customer.id,
                Order.idempotency_key == idempotency_key,
            )
        )
        if existing_order is not None:
            _ensure_same_payload(existing_order, request)
            return existing_order, False

        restaurant = db.get(Restaurant, request.restaurant_id)
        if restaurant is None or not restaurant.is_active:
            raise RestaurantUnavailableError

        insert_statement = (
            postgresql_insert(Order)
            .values(
                customer_id=customer.id,
                restaurant_id=request.restaurant_id,
                idempotency_key=idempotency_key,
                status=OrderStatus.PLACED,
            )
            .on_conflict_do_nothing(constraint=ORDER_IDEMPOTENCY_CONSTRAINT)
            .returning(Order.id)
        )
        inserted_order_id = db.execute(insert_statement).scalar_one_or_none()

        if inserted_order_id is None:
            # Another transaction inserted this customer/key pair. PostgreSQL's
            # READ COMMITTED isolation makes its committed row visible here.
            winning_order = db.scalar(
                select(Order).where(
                    Order.customer_id == customer.id,
                    Order.idempotency_key == idempotency_key,
                )
            )
            if winning_order is None:
                _rollback_safely(db)
                raise OrderPersistenceError
            _ensure_same_payload(winning_order, request)
            return winning_order, False

        order = db.scalar(select(Order).where(Order.id == inserted_order_id))
        if order is None:
            _rollback_safely(db)
            raise OrderPersistenceError

        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=None,
                new_status=OrderStatus.PLACED,
                actor_type=ActorType.CUSTOMER,
                actor_id=customer.id,
            )
        )
        db.commit()
        return order, True
    except (OrderIdempotencyConflictError, RestaurantUnavailableError):
        raise
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OrderPersistenceError from None


def get_customer_order(db: Session, customer: User, order_id: int) -> Order:
    """Return an order only when it belongs to the authenticated customer."""
    try:
        order = db.scalar(
            select(Order).where(
                Order.id == order_id,
                Order.customer_id == customer.id,
            )
        )
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OrderPersistenceError from None
    if order is None:
        raise OrderNotFoundError
    return order


def cancel_customer_order(db: Session, customer: User, order_id: int) -> Order:
    """Cancel an owned order under a PostgreSQL row lock and record history."""
    try:
        order = db.scalar(
            select(Order)
            .where(
                Order.id == order_id,
                Order.customer_id == customer.id,
            )
            .with_for_update()
        )
        if order is None:
            raise OrderNotFoundError

        old_status = order.status
        validate_order_transition(
            old_status,
            OrderStatus.CANCELLED,
            ActorType.CUSTOMER,
        )

        order.status = OrderStatus.CANCELLED
        order.updated_at = datetime.now(timezone.utc)
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=old_status,
                new_status=OrderStatus.CANCELLED,
                actor_type=ActorType.CUSTOMER,
                actor_id=customer.id,
            )
        )
        db.commit()
        return order
    except (InvalidOrderTransitionError, OrderNotFoundError):
        raise
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OrderPersistenceError from None


def complete_rider_delivery(db: Session, current_user: User, order_id: int) -> Order:
    """Complete an assigned rider's delivery and release one capacity slot."""
    try:
        rider = db.scalar(
            select(Rider).where(Rider.user_id == current_user.id)
        )
        if rider is None:
            raise RiderNotFoundError("Rider account not found.")

        order = db.scalar(
            select(Order)
            .where(
                Order.id == order_id,
                Order.rider_id == rider.id,
            )
            .with_for_update()
        )
        if order is None:
            raise OrderNotFoundError

        old_status = order.status
        validate_order_transition(
            old_status,
            OrderStatus.DELIVERED,
            ActorType.RIDER,
        )

        decremented_rider_id = db.execute(
            update(Rider)
            .where(
                Rider.id == rider.id,
                Rider.active_orders > 0,
            )
            .values(active_orders=Rider.active_orders - 1)
            .returning(Rider.id)
        ).scalar_one_or_none()
        if decremented_rider_id is None:
            raise RiderActiveOrderInvariantError(
                "Rider has no active order to complete."
            )

        order.status = OrderStatus.DELIVERED
        order.updated_at = datetime.now(timezone.utc)
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=old_status,
                new_status=OrderStatus.DELIVERED,
                actor_type=ActorType.RIDER,
                actor_id=current_user.id,
            )
        )
        db.commit()
        return order
    except (
        RiderNotFoundError,
        OrderNotFoundError,
        InvalidOrderTransitionError,
        RiderActiveOrderInvariantError,
    ):
        _rollback_safely(db)
        raise
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OrderPersistenceError from None
    except Exception:
        _rollback_safely(db)
        raise


def _ensure_same_payload(order: Order, request: OrderCreateRequest) -> None:
    if order.restaurant_id != request.restaurant_id:
        raise OrderIdempotencyConflictError


def _rollback_safely(db: Session) -> None:
    try:
        db.rollback()
    except SQLAlchemyError:
        # Keep driver and database diagnostics out of the API exception path.
        pass

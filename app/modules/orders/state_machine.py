"""Explicit order status transition rules."""

from app.models.enums import ActorType, OrderStatus


class InvalidOrderTransitionError(ValueError):
    """Raised when an actor requests a transition not allowed by the state machine."""


_ALLOWED_TRANSITIONS: dict[
    ActorType,
    frozenset[tuple[OrderStatus, OrderStatus]],
] = {
    ActorType.CUSTOMER: frozenset(
        {
            (OrderStatus.PLACED, OrderStatus.CANCELLED),
            (OrderStatus.CONFIRMED, OrderStatus.CANCELLED),
        }
    ),
    ActorType.RESTAURANT: frozenset(
        {
            (OrderStatus.PLACED, OrderStatus.CONFIRMED),
            (OrderStatus.CONFIRMED, OrderStatus.PREPARING),
            (OrderStatus.PREPARING, OrderStatus.READY_FOR_PICKUP),
        }
    ),
    ActorType.SYSTEM: frozenset(
        {
            (OrderStatus.READY_FOR_PICKUP, OrderStatus.ASSIGNED),
        }
    ),
    ActorType.RIDER: frozenset(
        {
            (OrderStatus.ASSIGNED, OrderStatus.PICKED_UP),
            (OrderStatus.PICKED_UP, OrderStatus.DELIVERED),
        }
    ),
}

_TERMINAL_STATUSES = frozenset(
    {OrderStatus.DELIVERED, OrderStatus.CANCELLED}
)


def validate_order_transition(
    current_status: OrderStatus,
    new_status: OrderStatus,
    actor_type: ActorType,
) -> None:
    """Raise a predictable error unless the actor may make this transition."""
    if not isinstance(current_status, OrderStatus):
        raise InvalidOrderTransitionError("Current order status is invalid.")
    if not isinstance(new_status, OrderStatus):
        raise InvalidOrderTransitionError("Requested order status is invalid.")
    if not isinstance(actor_type, ActorType):
        raise InvalidOrderTransitionError("Order transition actor is invalid.")

    if current_status in _TERMINAL_STATUSES:
        raise InvalidOrderTransitionError(
            f"Cannot transition from terminal status {current_status.value}."
        )
    if current_status == new_status:
        raise InvalidOrderTransitionError("Order status cannot transition to itself.")
    if (current_status, new_status) not in _ALLOWED_TRANSITIONS[actor_type]:
        raise InvalidOrderTransitionError(
            f"Actor {actor_type.value} cannot transition order from "
            f"{current_status.value} to {new_status.value}."
        )

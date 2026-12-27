"""Tests for explicit order status transitions."""

import pytest

from app.models.enums import ActorType, OrderStatus
from app.modules.orders.state_machine import (
    InvalidOrderTransitionError,
    validate_order_transition,
)


ALLOWED_TRANSITIONS = (
    (ActorType.CUSTOMER, OrderStatus.PLACED, OrderStatus.CANCELLED),
    (ActorType.CUSTOMER, OrderStatus.CONFIRMED, OrderStatus.CANCELLED),
    (ActorType.RESTAURANT, OrderStatus.PLACED, OrderStatus.CONFIRMED),
    (ActorType.RESTAURANT, OrderStatus.CONFIRMED, OrderStatus.PREPARING),
    (ActorType.RESTAURANT, OrderStatus.PREPARING, OrderStatus.READY_FOR_PICKUP),
    (ActorType.SYSTEM, OrderStatus.READY_FOR_PICKUP, OrderStatus.ASSIGNED),
    (ActorType.RIDER, OrderStatus.ASSIGNED, OrderStatus.PICKED_UP),
    (ActorType.RIDER, OrderStatus.PICKED_UP, OrderStatus.DELIVERED),
)
ALLOWED_TRANSITION_SET = frozenset(ALLOWED_TRANSITIONS)
REJECTED_TRANSITIONS = tuple(
    (actor, current, new)
    for actor in ActorType
    for current in OrderStatus
    for new in OrderStatus
    if (actor, current, new) not in ALLOWED_TRANSITION_SET
)


@pytest.mark.parametrize(("actor", "current", "new"), ALLOWED_TRANSITIONS)
def test_all_defined_transitions_are_allowed(
    actor: ActorType,
    current: OrderStatus,
    new: OrderStatus,
) -> None:
    validate_order_transition(current, new, actor)


@pytest.mark.parametrize(("actor", "current", "new"), REJECTED_TRANSITIONS)
def test_every_undefined_transition_is_rejected(
    actor: ActorType,
    current: OrderStatus,
    new: OrderStatus,
) -> None:
    with pytest.raises(InvalidOrderTransitionError):
        validate_order_transition(current, new, actor)


@pytest.mark.parametrize("terminal", (OrderStatus.CANCELLED, OrderStatus.DELIVERED))
def test_terminal_states_reject_further_transitions(terminal: OrderStatus) -> None:
    with pytest.raises(InvalidOrderTransitionError, match="terminal status"):
        validate_order_transition(terminal, OrderStatus.PLACED, ActorType.SYSTEM)


def test_same_state_transition_is_rejected() -> None:
    with pytest.raises(InvalidOrderTransitionError, match="cannot transition to itself"):
        validate_order_transition(
            OrderStatus.PLACED,
            OrderStatus.PLACED,
            ActorType.CUSTOMER,
        )


def test_valid_transition_by_unauthorized_actor_is_rejected() -> None:
    with pytest.raises(InvalidOrderTransitionError, match="Actor CUSTOMER"):
        validate_order_transition(
            OrderStatus.PLACED,
            OrderStatus.CONFIRMED,
            ActorType.CUSTOMER,
        )


def test_only_restaurant_can_confirm_a_placed_order() -> None:
    with pytest.raises(InvalidOrderTransitionError):
        validate_order_transition(
            OrderStatus.PLACED,
            OrderStatus.CONFIRMED,
            ActorType.SYSTEM,
        )
    validate_order_transition(
        OrderStatus.PLACED,
        OrderStatus.CONFIRMED,
        ActorType.RESTAURANT,
    )


@pytest.mark.parametrize(
    ("current", "new", "actor"),
    (
        ("PLACED", OrderStatus.CONFIRMED, ActorType.RESTAURANT),
        (OrderStatus.PLACED, "CONFIRMED", ActorType.RESTAURANT),
        (OrderStatus.PLACED, OrderStatus.CONFIRMED, "RESTAURANT"),
    ),
)
def test_invalid_transition_inputs_raise_application_error(
    current: object,
    new: object,
    actor: object,
) -> None:
    with pytest.raises(InvalidOrderTransitionError):
        validate_order_transition(current, new, actor)  # type: ignore[arg-type]

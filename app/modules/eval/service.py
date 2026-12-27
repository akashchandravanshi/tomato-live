"""Seed evaluator actors with database identities and normal JWTs."""

from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.security import create_access_token, hash_password
from app.models.enums import UserRole
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.modules.tracking.service import store_rider_location
from app.schemas.eval import EvalActorsRequest, EvalActorsResponse


class EvaluationActorSeedError(RuntimeError):
    """Raised when evaluator actors cannot be seeded safely."""


def seed_evaluation_actors(
    db: Session,
    request: EvalActorsRequest,
) -> EvalActorsResponse:
    """Create actors and nearby Redis locations as one best-effort seed run.

    The test-hook users receive normal JWTs. Their random, undisclosed password
    hash is not a credential returned to the evaluator.
    """
    password_hash = hash_password(token_urlsafe(32))
    rider_results = []
    restaurant_results = []
    customer_results = []
    try:
        for _ in range(request.riders):
            user = _new_eval_user(UserRole.RIDER, password_hash)
            db.add(user)
            db.flush()
            rider = Rider(
                user_id=user.id,
                name=f"Evaluation Rider {uuid4().hex[:12]}",
                phone=f"+999{uuid4().int % 10**15:015d}",
                is_available=True,
                active_orders=0,
                max_capacity=request.rider_capacity,
            )
            db.add(rider)
            db.flush()
            store_rider_location(
                rider_id=rider.id,
                latitude=request.near.lat,
                longitude=request.near.lng,
            )
            rider_results.append(
                {
                    "id": rider.id,
                    "token": create_access_token(str(user.id)),
                    "capacity": rider.max_capacity,
                }
            )

        for _ in range(request.restaurants):
            user = _new_eval_user(UserRole.RESTAURANT, password_hash)
            db.add(user)
            db.flush()
            restaurant = Restaurant(
                user_id=user.id,
                name=f"Evaluation Restaurant {uuid4().hex[:12]}",
                address="Evaluation location",
                latitude=request.near.lat,
                longitude=request.near.lng,
                is_active=True,
            )
            db.add(restaurant)
            db.flush()
            restaurant_results.append(
                {"id": restaurant.id, "token": create_access_token(str(user.id))}
            )

        for _ in range(request.customers):
            user = _new_eval_user(UserRole.CUSTOMER, password_hash)
            db.add(user)
            db.flush()
            customer_results.append(
                {"id": user.id, "token": create_access_token(str(user.id))}
            )

        db.commit()
    except Exception:
        _rollback_safely(db)
        raise EvaluationActorSeedError from None

    return EvalActorsResponse(
        riders=rider_results,
        restaurants=restaurant_results,
        customers=customer_results,
    )


def _new_eval_user(role: UserRole, password_hash: str) -> User:
    return User(
        email=f"eval-{role.value.casefold()}-{uuid4().hex}@tomato-live.invalid",
        password_hash=password_hash,
        role=role,
        is_active=True,
    )


def _rollback_safely(db: Session) -> None:
    try:
        db.rollback()
    except SQLAlchemyError:
        pass

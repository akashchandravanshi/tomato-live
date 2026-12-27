"""Authenticated rider dispatch offer endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.enums import UserRole
from app.models.rider import Rider
from app.models.user import User
from app.modules.auth.dependencies import require_roles
from app.modules.dispatch import service
from app.modules.orders.state_machine import InvalidOrderTransitionError
from app.schemas.dispatch import RiderOfferListItem, RiderOffersResponse, RiderOfferResponse


router = APIRouter(prefix="/riders", tags=["dispatch"])


@router.post(
    "/{rider_id}/offers/{offer_id}/accept",
    response_model=RiderOfferResponse,
)
def accept_offer(
    rider_id: int,
    offer_id: int,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.RIDER)),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> RiderOfferResponse:
    """Accept an offer only when its URL rider matches the user mapping."""
    _get_owned_rider(db, current_user, rider_id)
    try:
        # The service derives rider identity from current_user again; no URL ID
        # is passed as an identity or authorization input.
        offer = service.accept_rider_offer(
            db,
            offer_id=offer_id,
            current_user=current_user,
        )
    except (service.RiderOfferNotFoundError, service.RiderNotFoundError):
        raise HTTPException(404, "Offer not found.") from None
    except service.OrderNotFoundError:
        raise HTTPException(404, "Offer not found.") from None
    except (
        service.OfferNotPendingError,
        service.OfferExpiredError,
        service.OrderNotReadyForOfferError,
        service.OrderAlreadyAssignedError,
        service.RiderUnavailableError,
        service.RiderAtCapacityError,
        InvalidOrderTransitionError,
    ):
        raise HTTPException(409, "Offer can no longer be accepted.") from None
    except service.OfferPersistenceError:
        raise HTTPException(
            503,
            "Dispatch service temporarily unavailable.",
        ) from None
    return RiderOfferResponse.model_validate(offer)


@router.get(
    "/{rider_id}/offers",
    response_model=RiderOffersResponse,
)
def list_offers(
    rider_id: int,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.RIDER)),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> RiderOffersResponse:
    """List only pending offers for the authenticated rider."""
    rider = _get_owned_rider(db, current_user, rider_id)
    try:
        offers = service.list_pending_rider_offers(db, rider_id=rider.id)
    except service.OfferPersistenceError:
        raise HTTPException(
            503,
            "Dispatch service temporarily unavailable.",
        ) from None
    return RiderOffersResponse(
        offers=[
            RiderOfferListItem(
                offer_id=str(offer.id),
                order_id=str(offer.order_id),
            )
            for offer in offers
        ]
    )


def _get_owned_rider(db: Session, current_user: User, rider_id: int) -> Rider:
    """Resolve a URL rider ID only when it belongs to the authenticated user."""
    try:
        rider = db.scalar(
            select(Rider).where(Rider.user_id == current_user.id)
        )
    except SQLAlchemyError:
        raise HTTPException(
            503,
            "Dispatch service temporarily unavailable.",
        ) from None
    if rider is None or rider.id != rider_id:
        raise HTTPException(status_code=404, detail="Rider not found.")
    return rider

"""Rider location ingestion and customer-authorized live tracking routes."""

import asyncio
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.enums import UserRole
from app.models.rider import Rider
from app.models.user import User
from app.modules.auth.dependencies import require_roles
from app.modules.tracking import service
from app.schemas.tracking import (
    OrderTrackingResponse,
    RiderLocationStoredResponse,
    RiderLocationUpdateRequest,
)


router = APIRouter(tags=["tracking"])
_SSE_POLL_INTERVAL_SECONDS = 2


@router.post(
    "/riders/{rider_id}/location",
    response_model=RiderLocationStoredResponse,
)
def update_rider_location(
    rider_id: int,
    request: RiderLocationUpdateRequest,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.RIDER)),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> RiderLocationStoredResponse:
    """Store a location only for the authenticated rider's mapped record."""
    try:
        rider = db.scalar(
            select(Rider).where(
                Rider.id == rider_id,
                Rider.user_id == current_user.id,
            )
        )
    except SQLAlchemyError:
        raise HTTPException(
            status_code=503,
            detail="Tracking service temporarily unavailable.",
        ) from None
    if rider is None:
        raise HTTPException(status_code=404, detail="Rider not found.")

    try:
        return service.store_rider_location(
            rider_id=rider.id,
            latitude=request.latitude,
            longitude=request.longitude,
        )
    except service.TrackingUnavailableError:
        raise HTTPException(
            status_code=503,
            detail="Tracking service temporarily unavailable.",
        ) from None


@router.get(
    "/orders/{order_id}/track",
    response_model=OrderTrackingResponse,
)
def get_order_tracking(
    order_id: int,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.CUSTOMER)),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> OrderTrackingResponse:
    """Return tracking data only to the customer who owns the order."""
    try:
        snapshot = service.get_tracking_snapshot(
            db,
            customer=current_user,
            order_id=order_id,
        )
        return service.tracking_response(snapshot)
    except service.TrackingOrderNotFoundError:
        raise HTTPException(status_code=404, detail="Order not found.") from None
    except service.TrackingUnavailableError:
        raise HTTPException(
            status_code=503,
            detail="Tracking service temporarily unavailable.",
        ) from None


@router.get("/orders/{order_id}/track/stream", tags=["tracking-stream"])
def stream_order_tracking(
    order_id: int,
    request: Request,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.CUSTOMER)),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> StreamingResponse:
    """Poll Redis asynchronously and emit owner-scoped SSE location updates."""
    try:
        snapshot = service.get_tracking_snapshot(
            db,
            customer=current_user,
            order_id=order_id,
        )
        initial_response = service.tracking_response(snapshot)
    except service.TrackingOrderNotFoundError:
        raise HTTPException(status_code=404, detail="Order not found.") from None
    except service.TrackingUnavailableError:
        raise HTTPException(
            status_code=503,
            detail="Tracking service temporarily unavailable.",
        ) from None

    async def event_stream():
        current_snapshot = snapshot
        current_response = initial_response
        previous_payload = current_response.model_dump_json()
        yield f"event: tracking\ndata: {previous_payload}\n\n"

        if current_snapshot.rider_id is None:
            return

        while not await request.is_disconnected():
            await asyncio.sleep(_SSE_POLL_INTERVAL_SECONDS)
            if await request.is_disconnected():
                return
            try:
                location = await asyncio.to_thread(
                    service.get_latest_rider_location,
                    current_snapshot.rider_id,
                )
            except service.TrackingUnavailableError:
                yield 'event: error\ndata: {"detail":"Tracking service temporarily unavailable."}\n\n'
                return

            current_snapshot = replace(current_snapshot, location=location)
            current_response = service.tracking_response(current_snapshot)
            payload = current_response.model_dump_json()
            if payload != previous_payload:
                yield f"event: tracking\ndata: {payload}\n\n"
                previous_payload = payload
            else:
                yield ": keep-alive\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )

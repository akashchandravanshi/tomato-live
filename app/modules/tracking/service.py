"""Redis location storage and owner-scoped order tracking queries."""

from dataclasses import dataclass
from datetime import datetime, timezone
import math

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.enums import OrderStatus
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.user import User
from app.modules.tracking.redis_client import get_redis_client
from app.schemas.tracking import (
    OrderTrackingResponse,
    RiderLocationResponse,
    RiderLocationStoredResponse,
)


LOCATION_TTL_SECONDS = 300
DISPATCH_LOCATION_MAX_AGE_SECONDS = 60
DISPATCH_GEO_RADIUS_KM = 50.0
RIDER_GEO_KEY = "tomato-live:riders:geo"
RIDER_LAST_SEEN_KEY = "tomato-live:riders:last-seen"
ETA_SPEED_KM_PER_HOUR = 25.0
ETA_DESCRIPTION = (
    "Approximate straight-line ETA to the restaurant at 25 km/h; "
    "road routing and customer destination coordinates are not available."
)


class TrackingOrderNotFoundError(LookupError):
    """Raised when an order is missing or not owned by the customer."""


class TrackingUnavailableError(RuntimeError):
    """Raised when Redis or tracking data cannot be read safely."""


@dataclass(frozen=True)
class NearbyRider:
    """Rider GEO member and its sorted distance from a restaurant."""

    rider_id: int
    distance_km: float
    last_seen: datetime


@dataclass(frozen=True)
class TrackingSnapshot:
    """Authorized tracking data used by JSON and SSE responses."""

    order_id: int
    status: OrderStatus
    rider_id: int | None
    restaurant_latitude: float | None
    restaurant_longitude: float | None
    location: RiderLocationResponse | None


def store_rider_location(
    *,
    rider_id: int,
    latitude: float,
    longitude: float,
) -> RiderLocationStoredResponse:
    """Store the latest rider coordinates with a server-generated UTC time."""
    updated_at = datetime.now(timezone.utc)
    try:
        member = str(rider_id)
        client = get_redis_client()
        with client.pipeline(transaction=True) as pipeline:
            pipeline.geoadd(
                RIDER_GEO_KEY,
                [longitude, latitude, member],
            )
            pipeline.zadd(
                RIDER_LAST_SEEN_KEY,
                {member: updated_at.timestamp()},
            )
            pipeline.execute()
    except (RedisError, ValueError):
        raise TrackingUnavailableError from None
    return RiderLocationStoredResponse(updated_at=updated_at)


def get_latest_rider_location(rider_id: int) -> RiderLocationResponse | None:
    """Read a rider coordinate from GEO and its separate last-seen score."""
    try:
        client = get_redis_client()
        member = str(rider_id)
        coordinates = client.geopos(RIDER_GEO_KEY, member)
        timestamp = client.zscore(RIDER_LAST_SEEN_KEY, member)
    except (RedisError, ValueError):
        raise TrackingUnavailableError from None
    if not coordinates or coordinates[0] is None or timestamp is None:
        return None
    try:
        longitude, latitude = coordinates[0]
        last_seen = datetime.fromtimestamp(float(timestamp), timezone.utc)
        if (
            datetime.now(timezone.utc) - last_seen
        ).total_seconds() > LOCATION_TTL_SECONDS:
            return None
        return RiderLocationResponse(
            latitude=float(latitude),
            longitude=float(longitude),
            updated_at=last_seen,
        )
    except (TypeError, ValueError, OverflowError):
        raise TrackingUnavailableError from None


def find_nearby_riders(
    *,
    latitude: float,
    longitude: float,
    max_age_seconds: int = DISPATCH_LOCATION_MAX_AGE_SECONDS,
    radius_km: float = DISPATCH_GEO_RADIUS_KM,
) -> list[NearbyRider]:
    """Return fresh GEO members nearest-first, leaving eligibility to SQL."""
    now = datetime.now(timezone.utc)
    try:
        client = get_redis_client()
        nearby = client.geosearch(
            RIDER_GEO_KEY,
            longitude=longitude,
            latitude=latitude,
            radius=radius_km,
            unit="km",
            sort="ASC",
            withdist=True,
        )
        parsed: list[tuple[int, float]] = []
        for result in nearby:
            member, distance = result
            try:
                parsed.append((int(member), float(distance)))
            except (TypeError, ValueError):
                continue

        if not parsed:
            return []
        with client.pipeline(transaction=False) as pipeline:
            for rider_id, _ in parsed:
                pipeline.zscore(RIDER_LAST_SEEN_KEY, str(rider_id))
            timestamps = pipeline.execute()
    except (RedisError, ValueError, TypeError):
        raise TrackingUnavailableError from None

    cutoff = now.timestamp() - max_age_seconds
    fresh: list[NearbyRider] = []
    for (rider_id, distance_km), timestamp in zip(parsed, timestamps):
        if timestamp is None or float(timestamp) < cutoff:
            continue
        fresh.append(
            NearbyRider(
                rider_id=rider_id,
                distance_km=distance_km,
                last_seen=datetime.fromtimestamp(float(timestamp), timezone.utc),
            )
        )
    return fresh


def is_rider_location_fresh(
    rider_id: int,
    *,
    max_age_seconds: int = DISPATCH_LOCATION_MAX_AGE_SECONDS,
    now: datetime | None = None,
) -> bool:
    """Recheck Redis last-seen immediately before creating a dispatch offer.

    This narrows the lookup-to-offer freshness window; Redis cannot make the
    check atomic with the PostgreSQL offer transaction.
    """
    current_time = now or datetime.now(timezone.utc)
    try:
        timestamp = get_redis_client().zscore(RIDER_LAST_SEEN_KEY, str(rider_id))
        return timestamp is not None and float(timestamp) >= (
            current_time.timestamp() - max_age_seconds
        )
    except (RedisError, ValueError, TypeError, OverflowError):
        raise TrackingUnavailableError from None


def get_tracking_snapshot(
    db: Session,
    *,
    customer: User,
    order_id: int,
) -> TrackingSnapshot:
    """Load tracking data only for an order owned by the authenticated user."""
    try:
        order = db.scalar(
            select(Order).where(
                Order.id == order_id,
                Order.customer_id == customer.id,
            )
        )
        if order is None:
            raise TrackingOrderNotFoundError
        restaurant = db.get(Restaurant, order.restaurant_id)
    except TrackingOrderNotFoundError:
        raise
    except SQLAlchemyError:
        _rollback_safely(db)
        raise TrackingUnavailableError from None

    location = (
        get_latest_rider_location(order.rider_id)
        if order.rider_id is not None
        else None
    )
    return TrackingSnapshot(
        order_id=order.id,
        status=order.status,
        rider_id=order.rider_id,
        restaurant_latitude=restaurant.latitude if restaurant else None,
        restaurant_longitude=restaurant.longitude if restaurant else None,
        location=location,
    )


def tracking_response(snapshot: TrackingSnapshot) -> OrderTrackingResponse:
    """Build a response and estimate minutes to the restaurant when possible."""
    eta_minutes = None
    if (
        snapshot.location is not None
        and snapshot.restaurant_latitude is not None
        and snapshot.restaurant_longitude is not None
    ):
        eta_minutes = estimate_eta_minutes(
            snapshot.location.latitude,
            snapshot.location.longitude,
            snapshot.restaurant_latitude,
            snapshot.restaurant_longitude,
        )
    return OrderTrackingResponse(
        order_id=snapshot.order_id,
        status=snapshot.status,
        location_available=snapshot.location is not None,
        location=snapshot.location,
        eta_minutes=eta_minutes,
        eta_description=ETA_DESCRIPTION,
    )


def estimate_eta_minutes(
    origin_latitude: float,
    origin_longitude: float,
    destination_latitude: float,
    destination_longitude: float,
) -> int:
    """Estimate straight-line travel time to a coordinate at 25 km/h."""
    earth_radius_km = 6371.0088
    origin_lat = math.radians(origin_latitude)
    destination_lat = math.radians(destination_latitude)
    latitude_delta = destination_lat - origin_lat
    longitude_delta = math.radians(destination_longitude - origin_longitude)
    haversine = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(origin_lat)
        * math.cos(destination_lat)
        * math.sin(longitude_delta / 2) ** 2
    )
    distance_km = 2 * earth_radius_km * math.asin(math.sqrt(haversine))
    return math.ceil(distance_km / ETA_SPEED_KM_PER_HOUR * 60)


def _rollback_safely(db: Session) -> None:
    try:
        db.rollback()
    except SQLAlchemyError:
        pass

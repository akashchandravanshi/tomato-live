"""Standalone PostgreSQL outbox worker for sequential rider dispatch offers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import signal
from threading import Event
from types import FrameType
from typing import Callable

from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.database.engine import engine
from app.database.session import SessionLocal
from app.models.dispatch_job import DispatchJob
from app.models.enums import OrderStatus
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.modules.dispatch.service import (
    DuplicateRiderOfferError,
    OrderAlreadyAssignedError,
    OrderNotFoundError,
    OrderNotReadyForOfferError,
    RiderAtCapacityError,
    RiderNotFoundError,
    RiderUnavailableError,
    create_rider_offer_in_transaction,
)
from app.modules.tracking.service import (
    TrackingUnavailableError,
    find_nearby_riders,
    is_rider_location_fresh,
)
from app.modules.tracking.redis_client import get_redis_client


logger = logging.getLogger("tomato_live.dispatch.worker")
OFFER_LIFETIME_SECONDS = 30
NO_CANDIDATE_RETRY_SECONDS = 5
MAX_NO_CANDIDATE_RETRIES = 12
MAX_OFFER_ATTEMPTS = 100
WORKER_POLL_SECONDS = 1
FAILURE_BACKOFF_BASE_SECONDS = 1
FAILURE_BACKOFF_MAX_SECONDS = 300
EXPECTED_DISPATCH_JOB_COLUMNS = frozenset(
    {
        "id",
        "order_id",
        "status",
        "attempt_count",
        "retry_count",
        "failure_count",
        "failure_reason",
        "next_attempt_at",
        "created_at",
        "updated_at",
    }
)


class DispatchWorkerPersistenceError(RuntimeError):
    """Raised when a dispatch job transaction cannot be safely completed."""


NearbyRiderIds = Callable[[float, float], list[int]]
LocationFreshnessCheck = Callable[[int], bool]
JobClaimedCallback = Callable[[DispatchJob], None]


def process_one_due_job(
    db: Session,
    *,
    now: datetime | None = None,
    nearby_rider_ids: NearbyRiderIds | None = None,
    location_is_fresh: LocationFreshnessCheck | None = None,
    exclude_job_ids: set[int] | None = None,
    on_job_claimed: JobClaimedCallback | None = None,
) -> bool:
    """Claim and advance one due job; return False if none is claimable.

    The job row is claimed with ``SKIP LOCKED``. The same transaction expires
    old offers, inserts the next offer, and updates durable retry timing.
    """
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("Worker time must be timezone-aware.")

    try:
        due_jobs = select(DispatchJob).where(
            DispatchJob.status.in_(("PENDING", "WAITING")),
            DispatchJob.next_attempt_at <= current_time,
        )
        if exclude_job_ids:
            due_jobs = due_jobs.where(DispatchJob.id.not_in(exclude_job_ids))

        job = db.scalar(
            due_jobs
            .order_by(DispatchJob.next_attempt_at, DispatchJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return False

        if on_job_claimed is not None:
            on_job_claimed(job)

        order = db.scalar(
            select(Order)
            .where(Order.id == job.order_id)
            .with_for_update()
        )
        if (
            order is None
            or order.status is not OrderStatus.READY_FOR_PICKUP
            or order.rider_id is not None
        ):
            job.status = "COMPLETED"
            job.updated_at = current_time
            db.commit()
            return True

        pending_offer = db.scalar(
            select(RiderOffer)
            .where(
                RiderOffer.order_id == order.id,
                RiderOffer.status == "PENDING",
            )
            .order_by(RiderOffer.id)
            .limit(1)
            .with_for_update()
        )
        if pending_offer is not None:
            pending_expiry = _as_utc(pending_offer.expires_at)
            if pending_expiry > current_time:
                job.status = "WAITING"
                job.next_attempt_at = pending_expiry
                job.updated_at = current_time
                db.commit()
                return True

            pending_offer.status = "EXPIRED"
            pending_offer.responded_at = current_time

        if job.attempt_count >= MAX_OFFER_ATTEMPTS:
            _exhaust(job, current_time)
            db.commit()
            return True

        restaurant = db.get(Restaurant, order.restaurant_id)
        if restaurant is None:
            _exhaust(job, current_time)
            db.commit()
            return True

        find_ids = nearby_rider_ids or _find_nearby_rider_ids
        ordered_ids = list(
            dict.fromkeys(find_ids(restaurant.latitude, restaurant.longitude))
        )
        if not ordered_ids:
            _defer_or_exhaust(job, current_time)
            db.commit()
            return True

        previously_offered = set(
            db.scalars(
                select(RiderOffer.rider_id).where(
                    RiderOffer.order_id == order.id
                )
            ).all()
        )
        untried_ids = [
            rider_id for rider_id in ordered_ids
            if rider_id not in previously_offered
        ]
        if not untried_ids:
            _exhaust(job, current_time)
            db.commit()
            return True

        eligible_ids = set(
            db.scalars(
                select(Rider.id).where(
                    Rider.id.in_(untried_ids),
                    Rider.is_available.is_(True),
                    Rider.active_orders < Rider.max_capacity,
                )
            ).all()
        )
        if not eligible_ids:
            _defer_or_exhaust(job, current_time)
            db.commit()
            return True

        freshness_check = location_is_fresh
        if freshness_check is None and nearby_rider_ids is None:
            freshness_check = is_rider_location_fresh

        for rider_id in ordered_ids:
            if rider_id not in eligible_ids or (
                freshness_check is not None
                and not freshness_check(rider_id)
            ):
                continue

            try:
                create_rider_offer_in_transaction(
                    db,
                    order_id=order.id,
                    rider_id=rider_id,
                    expires_at=current_time
                    + timedelta(seconds=OFFER_LIFETIME_SECONDS),
                    now=current_time,
                )
            except (
                DuplicateRiderOfferError,
                RiderAtCapacityError,
                RiderNotFoundError,
                RiderUnavailableError,
            ):
                # Candidate eligibility can change between the query and row
                # lock. Try the next fresh, untried rider in GEO distance order.
                continue
            except (
                OrderAlreadyAssignedError,
                OrderNotFoundError,
                OrderNotReadyForOfferError,
            ):
                raise
            else:
                job.attempt_count += 1
                job.retry_count = 0
                job.status = "WAITING"
                job.next_attempt_at = current_time + timedelta(
                    seconds=OFFER_LIFETIME_SECONDS
                )
                job.updated_at = current_time
                db.commit()
                return True

        _defer_or_exhaust(job, current_time)
        db.commit()
        return True

    except TrackingUnavailableError:
        _rollback_safely(db)
        raise
    except SQLAlchemyError as error:
        _rollback_safely(db)
        # Preserve the database exception as the cause. This is essential for
        # diagnosing schema, SQL, connection, and transaction failures.
        raise DispatchWorkerPersistenceError(
            "Dispatch job database transaction failed."
        ) from error
    except Exception:
        _rollback_safely(db)
        raise


def process_due_jobs(
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
    batch_size: int = 25,
    nearby_rider_ids: NearbyRiderIds | None = None,
    location_is_fresh: LocationFreshnessCheck | None = None,
    now: datetime | None = None,
) -> int:
    """Process a batch independently, recording failures in fresh sessions."""
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1.")

    processed = 0
    failed_job_ids: set[int] = set()

    for _ in range(batch_size):
        claim: list[tuple[int, tuple[object, ...]]] = []
        failure: Exception | None = None
        did_process = False

        with session_factory() as db:
            try:
                did_process = process_one_due_job(
                    db,
                    now=now,
                    nearby_rider_ids=nearby_rider_ids,
                    location_is_fresh=location_is_fresh,
                    exclude_job_ids=failed_job_ids,
                    on_job_claimed=lambda job: claim.append(
                        (job.id, _failure_snapshot(job))
                    ),
                )
            except Exception as error:
                failure = error

        if failure is not None:
            if not claim:
                # No job row was identified, so there is no safe per-job retry
                # record to update. Log only a safe exception class.
                logger.error(
                    "Dispatch worker failed before identifying a job "
                    "(error_type=%s, sqlstate=%s).",
                    _safe_error_type(failure),
                    _safe_sqlstate(failure),
                )
                break

            job_id, snapshot = claim[0]
            failed_job_ids.add(job_id)

            try:
                recorded = _record_job_failure(
                    session_factory,
                    job_id=job_id,
                    expected_snapshot=snapshot,
                    reason=_safe_failure_reason(failure),
                    now=now or datetime.now(timezone.utc),
                )
                if recorded:
                    processed += 1
            except Exception as error:
                logger.error(
                    "Dispatch worker could not persist failure state "
                    "(job_id=%s, error_type=%s, sqlstate=%s).",
                    job_id,
                    _safe_error_type(error),
                    _safe_sqlstate(error),
                )
            continue

        if not did_process:
            break

        processed += 1

    return processed


def _failure_snapshot(job: DispatchJob) -> tuple[object, ...]:
    """Capture progress fields to avoid recording a stale worker failure."""
    return (
        job.status,
        job.attempt_count,
        job.retry_count,
        job.next_attempt_at,
        job.updated_at,
    )


def _safe_failure_reason(error: Exception) -> str:
    """Return a fixed reason code; never persist exception text or payloads."""
    if isinstance(error, (DispatchWorkerPersistenceError, SQLAlchemyError)):
        return "DATABASE_ERROR"
    if isinstance(error, TrackingUnavailableError):
        return "LOCATION_UNAVAILABLE"
    return "UNEXPECTED_ERROR"


def _safe_error_type(error: Exception) -> str:
    """Expose the underlying exception class without logging its message."""
    return type(_root_exception(error)).__name__


def _safe_sqlstate(error: Exception) -> str:
    """Return only a validated five-character PostgreSQL SQLSTATE code."""
    root = _root_exception(error)
    driver_error = getattr(root, "orig", root)
    sqlstate = getattr(driver_error, "sqlstate", None) or getattr(
        driver_error, "pgcode", None
    )
    if (
        isinstance(sqlstate, str)
        and len(sqlstate) == 5
        and sqlstate.isascii()
        and sqlstate.isalnum()
    ):
        return sqlstate.upper()
    return "UNAVAILABLE"


def _root_exception(error: Exception) -> Exception:
    """Unwrap only the worker's known safe persistence wrapper."""
    cause = error.__cause__
    if isinstance(error, DispatchWorkerPersistenceError) and cause is not None:
        return cause
    return error


def _record_job_failure(
    session_factory: sessionmaker[Session],
    *,
    job_id: int,
    expected_snapshot: tuple[object, ...],
    reason: str,
    now: datetime,
) -> bool:
    """Record a retry after the failed processing session has been closed."""
    from app.core.config import get_dispatch_job_max_failures

    with session_factory() as db:
        db.info["dispatch_failure_recording"] = True
        try:
            job = db.scalar(
                select(DispatchJob)
                .where(DispatchJob.id == job_id)
                .with_for_update()
            )
            if (
                job is None
                or job.status not in ("PENDING", "WAITING")
                or _failure_snapshot(job) != expected_snapshot
            ):
                return False

            job.failure_count += 1
            job.failure_reason = reason
            job.updated_at = now

            if job.failure_count >= get_dispatch_job_max_failures():
                job.status = "FAILED"
            else:
                delay = min(
                    FAILURE_BACKOFF_MAX_SECONDS,
                    FAILURE_BACKOFF_BASE_SECONDS
                    * 2 ** (job.failure_count - 1),
                )
                job.status = "WAITING"
                job.next_attempt_at = now + timedelta(seconds=delay)

            db.commit()
            return True

        except Exception:
            _rollback_safely(db)
            raise


def run_worker(stop_event: Event | None = None) -> None:
    """Run as a separate process with process-local DB and Redis pools."""
    stop = stop_event or Event()
    log_database_schema_diagnostic(engine)

    try:
        while not stop.is_set():
            try:
                processed = process_due_jobs(batch_size=25)
            except (DispatchWorkerPersistenceError, TrackingUnavailableError) as error:
                logger.warning(
                    "Dispatch worker operation failed; jobs remain retryable "
                    "(error_type=%s, sqlstate=%s).",
                    _safe_error_type(error),
                    _safe_sqlstate(error),
                )
                processed = 0
            except Exception as error:
                logger.error(
                    "Dispatch worker encountered an unexpected failure "
                    "(error_type=%s).",
                    _safe_error_type(error),
                )
                processed = 0

            if processed == 0:
                stop.wait(WORKER_POLL_SECONDS)

    finally:
        try:
            get_redis_client().close()
        except Exception as error:
            logger.warning(
                "Dispatch worker could not close its Redis client cleanly "
                "(error_type=%s).",
                type(error).__name__,
            )

        engine.dispose()


def log_database_schema_diagnostic(db_engine: Engine) -> None:
    """Log one read-only schema snapshot without exposing connection details."""
    try:
        with db_engine.connect() as connection:
            with connection.begin():
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                identity = connection.execute(
                    text(
                        "SELECT current_database(), current_schema(), "
                        "current_setting('search_path'), "
                        "to_regclass('public.alembic_version') IS NOT NULL, "
                        "to_regclass('public.dispatch_jobs') IS NOT NULL"
                    )
                ).one()
                database_name, schema_name, search_path, has_revision_table, jobs_exist = identity

                revisions: list[str] = []
                if has_revision_table:
                    revisions = list(
                        connection.execute(
                            text(
                                "SELECT version_num FROM public.alembic_version "
                                "ORDER BY version_num"
                            )
                        ).scalars().all()
                    )

                job_columns: list[str] = []
                if jobs_exist:
                    job_columns = list(
                        connection.execute(
                            text(
                                "SELECT column_name "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'dispatch_jobs' "
                                "ORDER BY ordinal_position"
                            )
                        ).scalars().all()
                    )

        existing = set(job_columns)
        missing = sorted(EXPECTED_DISPATCH_JOB_COLUMNS - existing)
        logger.info(
            "Worker database schema diagnostic: database_name=%s schema=%s "
            "search_path=%s alembic_revision=%s dispatch_jobs_exists=%s "
            "dispatch_jobs_columns=%s all_expected_columns_exist=%s "
            "missing_columns=%s",
            _safe_metadata_text(database_name),
            _safe_metadata_text(schema_name),
            _safe_metadata_text(search_path),
            _safe_metadata_text(",".join(revisions) if revisions else "unavailable"),
            bool(jobs_exist),
            sorted(_safe_metadata_text(column) for column in job_columns),
            not missing,
            missing,
        )
    except Exception as error:
        logger.error(
            "Worker database schema diagnostic failed "
            "(error_type=%s, sqlstate=%s).",
            _safe_error_type(error),
            _safe_sqlstate(error),
        )


def _safe_metadata_text(value: object) -> str:
    """Keep database metadata on one bounded log line."""
    value_text = str(value)
    return "".join(
        character if character.isprintable() and character not in "\r\n" else "?"
        for character in value_text
    )[:256]


def _find_nearby_rider_ids(latitude: float, longitude: float) -> list[int]:
    return [
        rider.rider_id
        for rider in find_nearby_riders(
            latitude=latitude,
            longitude=longitude,
        )
    ]


def _defer_or_exhaust(job: DispatchJob, now: datetime) -> None:
    job.retry_count += 1
    if job.retry_count >= MAX_NO_CANDIDATE_RETRIES:
        _exhaust(job, now)
        return

    job.status = "WAITING"
    job.next_attempt_at = now + timedelta(seconds=NO_CANDIDATE_RETRY_SECONDS)
    job.updated_at = now


def _exhaust(job: DispatchJob, now: datetime) -> None:
    job.status = "EXHAUSTED"
    job.updated_at = now


def _rollback_safely(db: Session) -> None:
    try:
        db.rollback()
    except SQLAlchemyError as error:
        logger.error(
            "Dispatch worker database rollback failed "
            "(error_type=%s, sqlstate=%s).",
            _safe_error_type(error),
            _safe_sqlstate(error),
        )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def main() -> None:
    """CLI entry point: ``python -m app.modules.dispatch.worker``."""
    logging.basicConfig(level=logging.INFO)
    stop = Event()

    def request_stop(_: int, __: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)

    run_worker(stop)


if __name__ == "__main__":
    main()

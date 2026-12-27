"""Unit tests for durable outbox dispatch and sequential offer retry."""

from datetime import datetime, timedelta, timezone
from collections.abc import Iterator
import logging
from threading import Event
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Engine, create_engine, event, func, select
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

import app.models  # noqa: F401 - register all tables
from app.database.base import Base
from app.models.dispatch_job import DispatchJob
from app.models.enums import OrderStatus, UserRole
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User
from app.modules.dispatch import worker
from app.modules.dispatch.worker import (
    DispatchWorkerPersistenceError,
    process_due_jobs,
    process_one_due_job,
)
from app.modules.tracking.service import TrackingUnavailableError


@pytest.fixture
def dispatch_world() -> Iterator[tuple[Session, Engine, int, int, int, int]]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)
    customer = User(
        email="worker-customer@example.com",
        password_hash="test-only-hash",
        role=UserRole.CUSTOMER,
    )
    restaurant = Restaurant(
        name="Worker Restaurant",
        address="Test address",
        latitude=12.5,
        longitude=77.6,
    )
    db.add_all((customer, restaurant))
    db.flush()
    riders: list[Rider] = []
    for index in range(3):
        user = User(
            email=f"worker-rider-{index}@example.com",
            password_hash="test-only-hash",
            role=UserRole.RIDER,
        )
        db.add(user)
        db.flush()
        rider = Rider(
            user_id=user.id,
            name=f"Worker Rider {index}",
            phone=f"+1000000010{index}",
            is_available=True,
            active_orders=0,
            max_capacity=2,
        )
        db.add(rider)
        db.flush()
        riders.append(rider)
    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        status=OrderStatus.READY_FOR_PICKUP,
    )
    db.add(order)
    db.flush()
    now = datetime.now(timezone.utc)
    job = DispatchJob(order_id=order.id, next_attempt_at=now)
    db.add(job)
    db.commit()
    try:
        yield db, engine, order.id, restaurant.id, riders[0].id, riders[1].id
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_worker_offers_to_nearest_database_eligible_rider_for_30_seconds(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, _, order_id, _, full_rider_id, nearest_rider_id = dispatch_world
    full_rider = db.get(Rider, full_rider_id)
    assert full_rider is not None
    full_rider.active_orders = full_rider.max_capacity
    db.commit()
    now = datetime.now(timezone.utc)

    processed = process_one_due_job(
        db,
        now=now,
        nearby_rider_ids=lambda *_: [full_rider_id, nearest_rider_id],
    )

    offer = db.scalar(select(RiderOffer).where(RiderOffer.order_id == order_id))
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id))
    assert processed is True
    assert offer is not None and offer.rider_id == nearest_rider_id
    assert offer.status == "PENDING"
    assert offer.created_at.replace(tzinfo=timezone.utc) == now
    assert offer.expires_at.replace(tzinfo=timezone.utc) == now + timedelta(seconds=30)
    assert offer.responded_at is None
    assert job is not None and job.attempt_count == 1
    assert job.next_attempt_at.replace(tzinfo=timezone.utc) == now + timedelta(
        seconds=30
    )
    assert db.get(Rider, nearest_rider_id).active_orders == 0
    assert process_one_due_job(
        db,
        now=now,
        nearby_rider_ids=lambda *_: [full_rider_id, nearest_rider_id],
    ) is False
    assert db.scalar(
        select(func.count()).select_from(RiderOffer).where(
            RiderOffer.order_id == order_id
        )
    ) == 1


def test_expired_offer_is_marked_then_worker_recovers_next_rider_after_restart(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, engine, order_id, _, first_rider_id, next_rider_id = dispatch_world
    now = datetime.now(timezone.utc)
    first_offer = RiderOffer(
        order_id=order_id,
        rider_id=first_rider_id,
        status="PENDING",
        created_at=now - timedelta(seconds=30),
        expires_at=now - timedelta(microseconds=1),
    )
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id))
    assert job is not None
    job.attempt_count = 1
    job.next_attempt_at = now
    db.add(first_offer)
    db.commit()
    first_offer_id = first_offer.id
    db.close()

    with Session(engine, expire_on_commit=False) as restarted_worker_session:
        assert process_one_due_job(
            restarted_worker_session,
            now=now,
            nearby_rider_ids=lambda *_: [first_rider_id, next_rider_id],
        ) is True
        offers = list(
            restarted_worker_session.scalars(
                select(RiderOffer)
                .where(RiderOffer.order_id == order_id)
                .order_by(RiderOffer.id)
            ).all()
        )
        recovered_job = restarted_worker_session.scalar(
            select(DispatchJob).where(DispatchJob.order_id == order_id)
        )

    assert len(offers) == 2
    old_offer = next(offer for offer in offers if offer.id == first_offer_id)
    next_offer = next(offer for offer in offers if offer.id != first_offer_id)
    assert old_offer.status == "EXPIRED"
    assert old_offer.responded_at is not None
    assert old_offer.responded_at.replace(tzinfo=timezone.utc) == now
    assert next_offer.status == "PENDING"
    assert next_offer.rider_id == next_rider_id
    assert next_offer.expires_at.replace(tzinfo=timezone.utc) == now + timedelta(seconds=30)
    assert recovered_job is not None
    assert recovered_job.attempt_count == 2
    assert recovered_job.next_attempt_at == next_offer.expires_at


def test_worker_does_not_offer_to_unavailable_or_full_riders(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, _, order_id, _, full_rider_id, unavailable_rider_id = dispatch_world
    full_rider = db.get(Rider, full_rider_id)
    unavailable = db.get(Rider, unavailable_rider_id)
    assert full_rider is not None and unavailable is not None
    full_rider.active_orders = full_rider.max_capacity
    unavailable.is_available = False
    db.commit()

    assert process_one_due_job(
        db,
        nearby_rider_ids=lambda *_: [full_rider_id, unavailable_rider_id],
    ) is True

    assert db.scalar(select(RiderOffer).where(RiderOffer.order_id == order_id)) is None
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id))
    assert job is not None and job.status == "WAITING"
    assert job.retry_count == 1
    assert full_rider.active_orders == full_rider.max_capacity


def test_worker_exhausts_job_when_every_fresh_rider_was_already_offered(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, _, order_id, _, first_rider_id, _ = dispatch_world
    db.add(
        RiderOffer(
            order_id=order_id,
            rider_id=first_rider_id,
            status="DECLINED",
            expires_at=datetime.now(timezone.utc),
            responded_at=datetime.now(timezone.utc),
        )
    )
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id))
    assert job is not None
    job.attempt_count = 1
    db.commit()

    process_one_due_job(
        db,
        nearby_rider_ids=lambda *_: [first_rider_id],
    )

    db.refresh(job)
    assert job.status == "EXHAUSTED"
    assert db.scalar(select(func.count()).select_from(RiderOffer)) == 1


def test_worker_retries_safely_when_redis_is_unavailable(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, _, order_id, _, _, _ = dispatch_world

    with pytest.raises(TrackingUnavailableError):
        process_one_due_job(
            db,
            nearby_rider_ids=lambda *_: (_ for _ in ()).throw(
                TrackingUnavailableError
            ),
        )

    db.expire_all()
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id))
    assert job is not None and job.status == "PENDING"
    assert job.attempt_count == 0


def test_partial_unique_index_allows_at_most_one_pending_offer_per_order() -> None:
    indexes = {index.name: index for index in RiderOffer.__table__.indexes}
    index = indexes["uq_rider_offers_one_pending_per_order"]

    assert index.unique is True
    assert str(index.dialect_options["postgresql"]["where"]) == "status = 'PENDING'"


def test_database_rejects_a_second_pending_offer_for_an_order(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, _, order_id, _, first_rider_id, second_rider_id = dispatch_world
    db.add(
        RiderOffer(
            order_id=order_id,
            rider_id=first_rider_id,
            status="PENDING",
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
    )
    db.commit()
    db.add(
        RiderOffer(
            order_id=order_id,
            rider_id=second_rider_id,
            status="PENDING",
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
    )

    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    assert db.scalar(
        select(func.count()).select_from(RiderOffer).where(
            RiderOffer.order_id == order_id,
            RiderOffer.status == "PENDING",
        )
    ) == 1


def _add_second_ready_order(db: Session, restaurant_id: int) -> int:
    customer = db.scalar(select(User).where(User.email == "worker-customer@example.com"))
    assert customer is not None
    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant_id,
        status=OrderStatus.READY_FOR_PICKUP,
    )
    db.add(order)
    db.flush()
    db.add(DispatchJob(order_id=order.id, next_attempt_at=datetime.now(timezone.utc)))
    db.commit()
    return order.id


def test_failed_job_does_not_block_a_later_healthy_job(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, engine, first_order_id, restaurant_id, rider_id, _ = dispatch_world
    second_order_id = _add_second_ready_order(db, restaurant_id)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    calls = 0

    def fail_first_order_once(_: float, __: float) -> list[int]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("do not persist this sensitive exception text")
        return [rider_id]

    processed = process_due_jobs(
        session_factory=factory,
        batch_size=2,
        nearby_rider_ids=fail_first_order_once,
        now=now,
    )

    with factory() as check:
        failed_job = check.scalar(
            select(DispatchJob).where(DispatchJob.order_id == first_order_id)
        )
        healthy_job = check.scalar(
            select(DispatchJob).where(DispatchJob.order_id == second_order_id)
        )
        healthy_offer = check.scalar(
            select(RiderOffer).where(RiderOffer.order_id == second_order_id)
        )
    assert processed == 2
    assert failed_job is not None
    assert failed_job.failure_count == 1
    assert failed_job.failure_reason == "UNEXPECTED_ERROR"
    assert "sensitive" not in (failed_job.failure_reason or "")
    assert failed_job.next_attempt_at.replace(tzinfo=timezone.utc) == now + timedelta(seconds=1)
    assert healthy_job is not None and healthy_job.attempt_count == 1
    assert healthy_offer is not None


def test_failure_count_and_retry_time_persist_across_worker_sessions(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, engine, order_id, _, _, _ = dispatch_world
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    now = datetime.now(timezone.utc)

    process_due_jobs(
        session_factory=factory,
        batch_size=1,
        nearby_rider_ids=lambda *_: (_ for _ in ()).throw(RuntimeError("safe")),
        now=now,
    )

    # A new Session models a worker restart and reads durable scheduling state.
    with sessionmaker(bind=engine, expire_on_commit=False)() as restarted_worker:
        job = restarted_worker.scalar(
            select(DispatchJob).where(DispatchJob.order_id == order_id)
        )
        assert job is not None
        assert job.failure_count == 1
        assert job.status == "WAITING"
        assert job.failure_reason == "UNEXPECTED_ERROR"
        assert job.next_attempt_at.replace(tzinfo=timezone.utc) == now + timedelta(seconds=1)


def test_repeated_failures_move_job_to_terminal_failed_state(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import config

    monkeypatch.setattr(config, "get_dispatch_job_max_failures", lambda: 5)
    db, engine, order_id, _, _, _ = dispatch_world
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    failure = lambda *_: (_ for _ in ()).throw(RuntimeError("private details"))

    for attempt in range(5):
        process_due_jobs(
            session_factory=factory,
            batch_size=1,
            nearby_rider_ids=failure,
            now=now,
        )
        with factory() as check:
            job = check.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id))
            assert job is not None
            assert job.failure_count == attempt + 1
            if attempt < 4:
                assert job.status == "WAITING"
                scheduled = job.next_attempt_at.replace(tzinfo=timezone.utc)
                assert scheduled == now + timedelta(seconds=2**attempt)
                now = scheduled
            else:
                assert job.status == "FAILED"
                assert job.failure_reason == "UNEXPECTED_ERROR"


def test_failure_recording_error_rolls_back_and_does_not_block_next_job(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, engine, first_order_id, restaurant_id, rider_id, _ = dispatch_world
    second_order_id = _add_second_ready_order(db, restaurant_id)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def fail_failure_recording(session: Session) -> None:
        if session.info.get("dispatch_failure_recording"):
            raise RuntimeError("sensitive failure-record detail")

    event.listen(Session, "before_commit", fail_failure_recording)
    try:
        calls = 0

        def fail_first_then_succeed(*_: float) -> list[int]:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("safe")
            return [rider_id]

        process_due_jobs(
            session_factory=factory,
            batch_size=2,
            nearby_rider_ids=fail_first_then_succeed,
        )
    finally:
        event.remove(Session, "before_commit", fail_failure_recording)

    with factory() as check:
        failed_job = check.scalar(
            select(DispatchJob).where(DispatchJob.order_id == first_order_id)
        )
        second_offer = check.scalar(
            select(RiderOffer).where(RiderOffer.order_id == second_order_id)
        )
    assert failed_job is not None
    assert failed_job.status == "PENDING"
    assert failed_job.failure_count == 0
    assert failed_job.failure_reason is None
    assert second_offer is not None
    assert "sensitive failure-record detail" not in caplog.text
    assert "error_type=RuntimeError" in caplog.text


def test_worker_rechecks_location_freshness_before_offer_creation(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
) -> None:
    db, _, order_id, _, stale_rider_id, fresh_rider_id = dispatch_world

    assert process_one_due_job(
        db,
        nearby_rider_ids=lambda *_: [stale_rider_id, fresh_rider_id],
        location_is_fresh=lambda rider_id: rider_id == fresh_rider_id,
    ) is True

    offer = db.scalar(select(RiderOffer).where(RiderOffer.order_id == order_id))
    assert offer is not None and offer.rider_id == fresh_rider_id


def test_safe_error_type_keeps_database_category_without_exception_text() -> None:
    class FakeDriverError(Exception):
        sqlstate = "42P01"

    try:
        raise ProgrammingError(
            "statement text must not be logged",
            {},
            FakeDriverError("sensitive parameter detail"),
        )
    except ProgrammingError as cause:
        try:
            raise DispatchWorkerPersistenceError(
                "Dispatch job database transaction failed."
            ) from cause
        except DispatchWorkerPersistenceError as wrapped:
            assert wrapped.__cause__ is cause
            assert worker._safe_error_type(wrapped) == "ProgrammingError"
            assert worker._safe_sqlstate(wrapped) == "42P01"
            assert "sensitive parameter detail" not in worker._safe_error_type(wrapped)


def test_claim_failure_logs_sqlstate_without_sql_or_parameter_text(
    dispatch_world: tuple[Session, Engine, int, int, int, int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, engine, _, _, _, _ = dispatch_world
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    class FakeDriverError(Exception):
        sqlstate = "42P01"

    def fail_before_claim(*args: object, **kwargs: object) -> bool:
        try:
            raise ProgrammingError(
                "sensitive SQL and parameter detail",
                {},
                FakeDriverError("sensitive driver detail"),
            )
        except ProgrammingError as cause:
            raise DispatchWorkerPersistenceError(
                "Dispatch job database transaction failed."
            ) from cause

    monkeypatch.setattr(worker, "process_one_due_job", fail_before_claim)
    assert process_due_jobs(session_factory=factory, batch_size=1) == 0

    assert "error_type=ProgrammingError" in caplog.text
    assert "sqlstate=42P01" in caplog.text
    assert "sensitive SQL and parameter detail" not in caplog.text
    assert "sensitive driver detail" not in caplog.text


def test_startup_schema_diagnostic_logs_required_metadata_without_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    identity = MagicMock()
    identity.one.return_value = (
        "neondb",
        "public",
        '"$user", public',
        True,
        True,
    )
    revision_result = MagicMock()
    revision_result.scalars.return_value.all.return_value = ["c71d9f2a840e"]
    columns_result = MagicMock()
    expected = sorted(worker.EXPECTED_DISPATCH_JOB_COLUMNS)
    columns_result.scalars.return_value.all.return_value = expected
    connection.execute.side_effect = [identity, revision_result, columns_result]

    worker.log_database_schema_diagnostic(engine)

    assert "database_name=neondb" in caplog.text
    assert "schema=public" in caplog.text
    assert "search_path=\"$user\", public" in caplog.text
    assert "alembic_revision=c71d9f2a840e" in caplog.text
    assert "dispatch_jobs_exists=True" in caplog.text
    assert "all_expected_columns_exist=True" in caplog.text
    for column in expected:
        assert column in caplog.text
    assert "DATABASE_URL" not in caplog.text
    assert "password" not in caplog.text.casefold()
    connection.exec_driver_sql.assert_called_once_with("SET TRANSACTION READ ONLY")


def test_startup_diagnostic_failure_logs_only_error_type_and_sqlstate(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class FakeDriverError(Exception):
        sqlstate = "42P01"

    engine = MagicMock()
    engine.connect.side_effect = ProgrammingError(
        "sensitive connection or SQL details",
        {},
        FakeDriverError("sensitive driver details"),
    )

    worker.log_database_schema_diagnostic(engine)

    assert "error_type=ProgrammingError" in caplog.text
    assert "sqlstate=42P01" in caplog.text
    assert "sensitive connection or SQL details" not in caplog.text
    assert "sensitive driver details" not in caplog.text


def test_worker_runs_schema_diagnostic_once_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    diagnostic = MagicMock()
    redis = MagicMock()
    monkeypatch.setattr(worker, "log_database_schema_diagnostic", diagnostic)
    monkeypatch.setattr(worker, "get_redis_client", lambda: redis)
    monkeypatch.setattr(worker.engine, "dispose", MagicMock())
    stop = Event()
    stop.set()

    worker.run_worker(stop)

    diagnostic.assert_called_once_with(worker.engine)
    redis.close.assert_called_once_with()

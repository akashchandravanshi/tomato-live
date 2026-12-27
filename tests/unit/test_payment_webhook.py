"""Unit tests for signed, idempotent payment webhooks."""

from collections.abc import Iterator
from datetime import datetime, timezone
from decimal import Decimal
import asyncio
import hashlib
import hmac
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, func, select, text
from sqlalchemy.orm import Session
from starlette.requests import Request

import app.models  # noqa: F401 - register all tables
from app.database.base import Base
from app.database.session import get_db
from app.models.enums import OrderStatus, UserRole
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.models.payment_webhook_event import PaymentWebhookEvent
from app.models.restaurant import Restaurant
from app.models.user import User
from app.modules.payments import security, service
from app.modules.payments.routes import router
from app.schemas.payments import PaymentWebhookData, PaymentWebhookRequest


TEST_SECRET = "isolated-payment-webhook-test-secret"


@pytest.fixture
def payment_session() -> Iterator[tuple[Session, Engine, int]]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)
    customer = User(
        email="payment-customer@example.com",
        password_hash="test-only-hash",
        role=UserRole.CUSTOMER,
    )
    restaurant = Restaurant(
        name="Payment Test Restaurant",
        address="Test address",
        latitude=0,
        longitude=0,
    )
    db.add_all((customer, restaurant))
    db.flush()
    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        status=OrderStatus.PLACED,
    )
    db.add(order)
    db.commit()
    try:
        yield db, engine, order.id
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def payment_payload(
    *,
    event_id: str = "evt-unit-001",
    order_id: int,
) -> PaymentWebhookRequest:
    return PaymentWebhookRequest(
        id=event_id,
        type="payment.succeeded",
        data=PaymentWebhookData(order_id=order_id, amount=Decimal("100")),
    )


def test_payment_payload_rejects_extra_or_mismatched_fields() -> None:
    with pytest.raises(ValueError):
        PaymentWebhookRequest.model_validate(
            {
                "id": "evt-1",
                "type": "payment.succeeded",
                "data": {"order_id": 1, "amount": 100},
                "payment_status": "FAILED",
            }
        )
    with pytest.raises(ValueError):
        PaymentWebhookRequest.model_validate(
            {
                "id": "evt-1",
                "type": "payment.succeeded",
                "data": {"order_id": 1, "amount": 100},
                "order_status": "DELIVERED",
            }
        )


def test_signature_verification_uses_exact_body_and_rejects_bad_signatures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        security,
        "get_settings",
        lambda: SimpleNamespace(payment_webhook_secret=SecretStr(TEST_SECRET)),
    )
    raw_body = b'{"id":"evt-1","type":"payment.succeeded"}'
    timestamp = int(datetime.now(timezone.utc).timestamp())
    signing_input = str(timestamp).encode() + b"." + raw_body
    digest = hmac.new(TEST_SECRET.encode(), signing_input, hashlib.sha256).hexdigest()

    assert security.verify_payment_signature(
        raw_body, f"t={timestamp},v1={digest}"
    ) == timestamp

    with pytest.raises(security.InvalidPaymentSignatureError):
        security.verify_payment_signature(raw_body, None)
    with pytest.raises(security.InvalidPaymentSignatureError):
        security.verify_payment_signature(raw_body, "t=123,v1=not-a-digest")
    with pytest.raises(security.InvalidPaymentSignatureError):
        security.verify_payment_signature(
            raw_body + b" ", f"t={timestamp},v1={digest}"
        )
    with pytest.raises(security.InvalidPaymentTimestampError):
        security.verify_payment_timestamp(1)


@pytest.fixture
def webhook_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, MagicMock]]:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    db = MagicMock(spec=Session)
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(
        security,
        "get_settings",
        lambda: SimpleNamespace(payment_webhook_secret=SecretStr(TEST_SECRET)),
    )
    with TestClient(app) as client:
        yield client, db
    app.dependency_overrides.clear()


def signed_header(raw_body: bytes, *, timestamp: int | None = None) -> str:
    signed_at = timestamp or int(datetime.now(timezone.utc).timestamp())
    signing_input = str(signed_at).encode("ascii") + b"." + raw_body
    signature = hmac.new(TEST_SECRET.encode(), signing_input, hashlib.sha256).hexdigest()
    return f"t={signed_at},v1={signature}"


def test_webhook_route_accepts_valid_signature_over_raw_body(
    webhook_client: tuple[TestClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, db = webhook_client
    timestamp = int(datetime.now(timezone.utc).timestamp())
    raw_body = (
        f'{{"id":"evt-route-1","type":"payment.succeeded",'
        f'"data":{{"order_id":31,"amount":100}}}}'
    ).encode()
    process = MagicMock(return_value=True)
    monkeypatch.setattr(service, "process_payment_webhook", process)

    response = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Signature": signed_header(raw_body, timestamp=timestamp),
        },
    )

    assert response.status_code == 200
    assert response.json() == {"event_id": "evt-route-1", "result": "processed"}
    args = process.call_args
    assert args.args[0] is db
    assert args.kwargs["payload"].id == "evt-route-1"
    assert args.kwargs["payload_sha256"] == hashlib.sha256(raw_body).hexdigest()


@pytest.mark.parametrize("signature", (None, "t=1,v1=bad", "t=1,v1=" + "0" * 64))
def test_webhook_route_rejects_missing_malformed_and_invalid_signatures(
    webhook_client: tuple[TestClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
    signature: str | None,
) -> None:
    client, _ = webhook_client
    process = MagicMock(return_value=True)
    monkeypatch.setattr(service, "process_payment_webhook", process)
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers["X-Signature"] = signature

    response = client.post(
        "/api/payments/webhook",
        content=b"{}",
        headers=headers,
    )

    assert response.status_code == 401
    assert "signature" in response.json()["detail"].casefold()
    assert TEST_SECRET not in response.text
    process.assert_not_called()


def test_webhook_route_rejects_tampered_body_and_invalid_signed_payload(
    webhook_client: tuple[TestClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = webhook_client
    process = MagicMock(return_value=True)
    monkeypatch.setattr(service, "process_payment_webhook", process)
    valid = (
        b'{"id":"evt-route-2","type":"payment.succeeded",'
        b'"data":{"order_id":31,"amount":100}}'
    )
    tampered = valid.replace(b"evt-route-2", b"evt-route-3")
    tampered_response = client.post(
        "/api/payments/webhook",
        content=tampered,
        headers={"X-Signature": signed_header(valid)},
    )
    invalid_payload = b'{"id":"evt-invalid","type":"payment.succeeded","data":{"order_id":31,"amount":100},"unexpected":"value"}'
    invalid_response = client.post(
        "/api/payments/webhook",
        content=invalid_payload,
        headers={"X-Signature": signed_header(invalid_payload)},
    )

    assert tampered_response.status_code == 401
    assert invalid_response.status_code == 422
    assert "evt-invalid" not in invalid_response.text
    process.assert_not_called()


def test_webhook_route_rejects_stale_signed_timestamp(
    webhook_client: tuple[TestClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = webhook_client
    process = MagicMock(return_value=True)
    monkeypatch.setattr(service, "process_payment_webhook", process)
    body = (
        b'{"id":"evt-stale","type":"payment.succeeded",'
        b'"data":{"order_id":31,"amount":100}}'
    )

    response = client.post(
        "/api/payments/webhook",
        content=body,
        headers={"X-Signature": signed_header(body, timestamp=1)},
    )

    assert response.status_code == 401
    assert "timestamp" in response.json()["detail"]
    process.assert_not_called()


def test_verified_success_is_recorded_without_changing_order_or_history(
    payment_session: tuple[Session, Engine, int],
) -> None:
    db, _, order_id = payment_session
    payload = payment_payload(order_id=order_id)
    digest = "a" * 64

    assert service.process_payment_webhook(
        db,
        payload=payload,
        payload_sha256=digest,
    ) is True
    assert service.process_payment_webhook(
        db,
        payload=payload,
        payload_sha256=digest,
    ) is False

    db.expire_all()
    order = db.get(Order, order_id)
    event_count = db.scalar(
        select(func.count()).select_from(PaymentWebhookEvent)
    )
    history_count = db.scalar(
        select(func.count()).select_from(OrderStatusHistory).where(
            OrderStatusHistory.order_id == order_id
        )
    )
    assert order is not None and order.status is OrderStatus.PLACED
    assert event_count == 1
    assert history_count == 0


def test_payment_success_event_records_no_order_state_change(
    payment_session: tuple[Session, Engine, int],
) -> None:
    db, _, order_id = payment_session
    payload = payment_payload(event_id="evt-success-1", order_id=order_id)

    assert service.process_payment_webhook(
        db,
        payload=payload,
        payload_sha256="b" * 64,
    ) is True
    db.expire_all()
    order = db.get(Order, order_id)
    assert order is not None and order.status is OrderStatus.PLACED
    assert db.scalar(select(func.count()).select_from(PaymentWebhookEvent)) == 1


def test_failed_payment_event_remains_recorded_without_order_state_change(
    payment_session: tuple[Session, Engine, int],
) -> None:
    db, _, order_id = payment_session
    payload = PaymentWebhookRequest(
        id="evt-failed-1",
        type="payment.failed",
        data=PaymentWebhookData(order_id=order_id, amount=Decimal("100")),
    )

    assert service.process_payment_webhook(
        db,
        payload=payload,
        payload_sha256="f" * 64,
    ) is True
    db.expire_all()
    event = db.scalar(select(PaymentWebhookEvent))
    order = db.get(Order, order_id)
    assert event is not None and event.payment_status == "FAILED"
    assert order is not None and order.status is OrderStatus.PLACED


def test_reused_event_id_with_different_payload_is_rejected(
    payment_session: tuple[Session, Engine, int],
) -> None:
    db, _, order_id = payment_session
    payload = payment_payload(order_id=order_id)
    service.process_payment_webhook(db, payload=payload, payload_sha256="a" * 64)

    with pytest.raises(service.PaymentEventConflictError):
        service.process_payment_webhook(
            db,
            payload=payload,
            payload_sha256="c" * 64,
        )

    db.expire_all()
    assert db.scalar(select(func.count()).select_from(PaymentWebhookEvent)) == 1


@pytest.mark.parametrize(
    "status",
    (OrderStatus.CONFIRMED, OrderStatus.CANCELLED, OrderStatus.DELIVERED),
)
@pytest.mark.parametrize(
    "event_id",
    ("evt-ineligible-1", "evt-ineligible-2"),
)
def test_payment_events_on_ineligible_orders_do_not_persist(
    payment_session: tuple[Session, Engine, int],
    status: OrderStatus,
    event_id: str,
) -> None:
    db, _, order_id = payment_session
    order = db.get(Order, order_id)
    assert order is not None
    order.status = status
    db.commit()

    with pytest.raises(service.PaymentOrderStateConflictError):
        service.process_payment_webhook(
            db,
            payload=payment_payload(
                order_id=order_id,
                event_id=event_id,
            ),
            payload_sha256="d" * 64,
        )

    db.expire_all()
    order = db.get(Order, order_id)
    assert order is not None and order.status is status
    assert db.scalar(select(func.count()).select_from(PaymentWebhookEvent)) == 0
    assert db.scalar(select(func.count()).select_from(OrderStatusHistory)) == 0


def test_duplicate_race_without_matching_event_rolls_back() -> None:
    db = MagicMock(spec=Session)
    db.scalar.return_value = None

    with pytest.raises(service.PaymentPersistenceError):
        service._resolve_duplicate_after_race(db, "evt-missing-race", "a" * 64)

    db.rollback.assert_called_once_with()


def _request_with_body(
    body: bytes,
    *,
    content_length: str | None,
) -> Request:
    headers = []
    if content_length is not None:
        headers.append((b"content-length", content_length.encode("ascii")))

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/payments/webhook",
            "raw_path": b"/api/payments/webhook",
            "query_string": b"",
            "headers": headers,
            "server": ("testserver", 80),
            "client": ("testclient", 50000),
        },
        receive,
    )


def test_body_at_limit_is_accepted_and_signed_as_exact_raw_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.payments import routes

    monkeypatch.setattr(
        security,
        "get_settings",
        lambda: SimpleNamespace(payment_webhook_secret=SecretStr(TEST_SECRET)),
    )
    body_prefix = (
        b'{"id":"evt-limit","type":"payment.succeeded",'
        b'"data":{"order_id":31,"amount":100}}'
    )
    raw_body = body_prefix + b" " * (routes.MAX_PAYMENT_WEBHOOK_BODY_BYTES - len(body_prefix))
    db = MagicMock(spec=Session)
    process = MagicMock(return_value=True)
    monkeypatch.setattr(service, "process_payment_webhook", process)
    request = _request_with_body(
        raw_body,
        content_length=str(routes.MAX_PAYMENT_WEBHOOK_BODY_BYTES),
    )

    response = asyncio.run(
        routes.payment_webhook(request, signed_header(raw_body), db)
    )

    assert response.result == "processed"
    assert process.call_args.kwargs["payload_sha256"] == hashlib.sha256(raw_body).hexdigest()


@pytest.mark.parametrize("content_length", (None, "1"))
def test_streamed_oversized_body_is_rejected_even_without_reliable_length(
    content_length: str | None,
) -> None:
    from app.modules.payments import routes

    body = b"x" * (routes.MAX_PAYMENT_WEBHOOK_BODY_BYTES + 1)
    request = _request_with_body(body, content_length=content_length)

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            routes.payment_webhook(
                request,
                "malformed-signature",
                MagicMock(spec=Session),
            )
        )

    assert error.value.status_code == 413


def test_event_persistence_failure_rolls_back_cleanly(
    payment_session: tuple[Session, Engine, int],
) -> None:
    db, _, order_id = payment_session
    db.execute(
        text(
            "CREATE TRIGGER reject_payment_event BEFORE INSERT "
            "ON payment_webhook_events BEGIN "
            "SELECT RAISE(ABORT, 'private payment persistence detail'); END"
        )
    )
    db.commit()

    with pytest.raises(service.PaymentPersistenceError) as error:
        service.process_payment_webhook(
            db,
            payload=payment_payload(order_id=order_id),
            payload_sha256="e" * 64,
        )

    assert "private payment persistence detail" not in str(error.value)
    db.expire_all()
    order = db.get(Order, order_id)
    event_count = db.scalar(
        select(func.count()).select_from(PaymentWebhookEvent)
    )
    assert order is not None and order.status is OrderStatus.PLACED
    assert event_count == 0

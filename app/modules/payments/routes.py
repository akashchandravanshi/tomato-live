"""Authenticated-by-signature payment webhook endpoint."""

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.payments import service
from app.modules.payments.security import (
    InvalidPaymentSignatureError,
    InvalidPaymentTimestampError,
    PaymentWebhookConfigurationError,
    verify_payment_signature,
    verify_payment_timestamp,
)
from app.schemas.payments import PaymentWebhookRequest, PaymentWebhookResponse


router = APIRouter(prefix="/payments", tags=["payments"])
MAX_PAYMENT_WEBHOOK_BODY_BYTES = 16 * 1024


async def _read_bounded_body(request: Request) -> bytes:
    """Read at most the documented maximum, enforcing it while streaming."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_PAYMENT_WEBHOOK_BODY_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Payment webhook request is too large.",
                )
        except ValueError:
            # A missing or malformed length is still constrained by stream size.
            pass

    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > MAX_PAYMENT_WEBHOOK_BODY_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Payment webhook request is too large.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/webhook", response_model=PaymentWebhookResponse)
async def payment_webhook(
    request: Request,
    signature: Annotated[
        str | None,
        Header(alias="X-Signature"),
    ] = None,
    db: Session = Depends(get_db),
) -> PaymentWebhookResponse:
    """Bound and verify the exact raw body before parsing its payload."""
    raw_body = await _read_bounded_body(request)
    try:
        timestamp = verify_payment_signature(raw_body, signature)
    except InvalidPaymentSignatureError:
        raise HTTPException(
            status_code=401,
            detail="Invalid payment webhook signature.",
        ) from None
    except PaymentWebhookConfigurationError:
        raise HTTPException(
            status_code=503,
            detail="Payment webhook temporarily unavailable.",
        ) from None

    try:
        payload = PaymentWebhookRequest.model_validate_json(raw_body)
    except ValidationError:
        raise HTTPException(
            status_code=422,
            detail="Invalid payment webhook payload.",
        ) from None
    try:
        verify_payment_timestamp(timestamp)
    except InvalidPaymentTimestampError:
        raise HTTPException(
            status_code=401,
            detail="Invalid payment webhook timestamp.",
        ) from None

    payload_sha256 = hashlib.sha256(raw_body).hexdigest()
    try:
        processed = await run_in_threadpool(
            service.process_payment_webhook,
            db,
            payload=payload,
            payload_sha256=payload_sha256,
        )
    except service.PaymentOrderNotFoundError:
        raise HTTPException(status_code=404, detail="Order not found.") from None
    except (
        service.PaymentOrderStateConflictError,
        service.PaymentEventConflictError,
    ):
        raise HTTPException(
            status_code=409,
            detail="Payment event conflicts with current state.",
        ) from None
    except service.PaymentPersistenceError:
        raise HTTPException(
            status_code=503,
            detail="Payment webhook temporarily unavailable.",
        ) from None

    return PaymentWebhookResponse(
        event_id=payload.id,
        result="processed" if processed else "duplicate",
    )

"""Generic raw-body HMAC-SHA256 payment webhook verification."""

import hashlib
import hmac
import re
from datetime import datetime, timezone

from pydantic import ValidationError

from app.core.config import get_settings


_SIGNATURE_PATTERN = re.compile(r"t=([0-9]{1,12}),v1=([0-9a-fA-F]{64})\Z")
PAYMENT_TIMESTAMP_TOLERANCE_SECONDS = 300


class InvalidPaymentSignatureError(ValueError):
    """Raised when a webhook signature is missing, malformed, or invalid."""


class PaymentWebhookConfigurationError(RuntimeError):
    """Raised when the webhook signing secret is not configured."""


class InvalidPaymentTimestampError(ValueError):
    """Raised when the signed event timestamp is outside the allowed window."""


def verify_payment_signature(raw_body: bytes, signature_header: str | None) -> int:
    """Verify HMAC-SHA256 over the exact ``<t>.<raw body>`` signing input."""
    try:
        secret = get_settings().payment_webhook_secret
    except ValidationError:
        raise PaymentWebhookConfigurationError from None
    if secret is None:
        raise PaymentWebhookConfigurationError from None
    if signature_header is None:
        raise InvalidPaymentSignatureError from None

    match = _SIGNATURE_PATTERN.fullmatch(signature_header)
    if match is None:
        raise InvalidPaymentSignatureError from None

    timestamp_text = match.group(1)
    timestamp = int(timestamp_text)
    signed_body = timestamp_text.encode("ascii") + b"." + raw_body

    expected = hmac.new(
        secret.get_secret_value().encode("utf-8"),
        signed_body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, match.group(2).lower()):
        raise InvalidPaymentSignatureError from None
    return timestamp


def verify_payment_timestamp(timestamp: int) -> None:
    """Reject signed event timestamps more than five minutes from UTC now."""
    now = int(datetime.now(timezone.utc).timestamp())
    if abs(now - timestamp) > PAYMENT_TIMESTAMP_TOLERANCE_SECONDS:
        raise InvalidPaymentTimestampError from None

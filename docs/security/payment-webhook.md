# Payment webhook contract and security

## Configuration

Set `PAYMENT_WEBHOOK_SECRET` to a unique, randomly generated signing secret.
The known placeholder in `.env.example` is rejected. Keep the configured value
out of source control and logs. If the secret is unset, the endpoint returns a
generic service-unavailable response.

## Evaluator request contract

The evaluator contract uses `X-Signature` and signs the timestamp together with
the exact raw body. It does not claim to match a particular payment provider's
signature format.

```http
POST /api/payments/webhook
Content-Type: application/json
X-Signature: t=<unix-seconds>,v1=<64 hexadecimal characters>

{"id":"evt-example-123","type":"payment.succeeded","data":{"order_id":314,"amount":100}}
```

The signing input is the ASCII decimal timestamp from the header, followed by
a period byte (`.`), followed by the **exact raw request body bytes**. The
`v1` value is the hexadecimal HMAC-SHA256 digest of that byte sequence. The
timestamp is checked against a five-minute tolerance. The success payload has
the required `id`, `type`, `data.order_id`, and positive `data.amount` fields;
unknown fields, including client-supplied order status, are rejected. The
existing `payment.failed` event remains accepted with the same `data` shape
and is recorded as a failed payment event. Request bodies are limited to 16
KiB; the endpoint enforces this while reading the request stream, including
when `Content-Length` is absent or inaccurate.

## Processing and idempotency

The `id` value is the unique event ID in `payment_webhook_events` and prevents repeated processing.
The raw payload is not stored; a SHA-256 digest is kept to detect reuse of an
event ID with different content. A matching repeat returns `duplicate`; reuse
with a different signed body returns a generic conflict.

The order row is locked before processing. Successful and failed payment
events are recorded only while the order is `PLACED`; neither changes order
status or writes order history. Restaurant acceptance alone moves an order
from `PLACED` to `CONFIRMED`. Payment handling does not assign riders or mark
deliveries complete. The supplied amount is validated as positive but is not
compared to an order total because Tomato Live has no pricing calculation;
the order total remains nullable until pricing exists. Event persistence
commits atomically.

## Safety and limitations

- Signature checks use constant-time `hmac.compare_digest`.
- Signature, payload, state, and database errors do not return secrets, raw
  signatures, raw payloads, SQL details, or stack traces.
- The database stores event identifiers, order references, event/status labels,
  a payload digest, and a receive timestamp. It stores no card data.
- Unit tests use isolated secrets and SQLite/fakes. A PostgreSQL integration
  test exercises concurrent duplicate delivery only when the dedicated safe
  test database is configured; it does not target Neon.

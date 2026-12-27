# Customer support threat model

## Scope and assets

This endpoint is a FastAPI route inside the Tomato Live modular monolith. It
accepts authenticated customer questions, may read an order and its payment
event from PostgreSQL, and may send a minimized context to an optional
OpenAI-compatible provider. Assets are customer/order confidentiality,
payment-event status, provider credentials, and response integrity.

Actors and trust boundaries:

- Customers are authenticated by the existing JWT/current-user dependency and
  authorized from the database-backed `CUSTOMER` role.
- The request body is untrusted, including its question and optional order ID.
- PostgreSQL is authoritative for order ownership, order status and recorded
  payment-event status.
- The configured AI provider is an external trust boundary. No live provider
  has been exercised by unit tests.

## Threats and mitigations

| Threat | Mitigation | Evidence / residual risk |
| --- | --- | --- |
| Non-customer or unauthenticated access | Require existing CUSTOMER RBAC dependency | `tests/unit/test_support.py`; JWT behavior covered by auth tests |
| BOLA/IDOR via another customer's order ID | Query requires both requested order ID and authenticated customer ID; missing and non-owned orders share a 404 | `test_another_customers_order_is_not_found_or_disclosed`; database remains authoritative |
| Prompt injection asks for another user's data or overrides instructions | Treat the question as untrusted JSON data and include a system instruction to use only owner-scoped context | Provider prompting test; model output cannot be guaranteed perfectly grounded |
| Hallucinated status, payment, location or ETA | Minimized verified context, explicit system restrictions and deterministic fallback that reports only known fields | Fallback tests; configured model output can still hallucinate and should be reviewed before production |
| Sensitive context or credentials leak to logs/API errors | No support data logging; API key is `SecretStr`; validation errors redact rejected input/context; provider failures become fallback | Validation and provider error tests; infrastructure-level logging must also be reviewed |
| Provider outage or slow response | 8-second total and 2-second connection timeouts; deterministic fallback for missing configuration or provider failure | Mocked timeout tests; no live provider test |
| Oversized question/payload abuse | Question length limited to 2,000 characters and strict schema rejects extras | Validation tests; no endpoint-specific raw-body cap or rate limit is added in this slice |

## Assumptions and follow-up

The provider endpoint URL, model and key are trusted deployment configuration.
Only the latest persisted payment-event status is exposed; absence of an event
does not prove that no payment attempt occurred elsewhere. The support endpoint
has no live rider location or ETA source. Add deployment-level request limits
and rate limiting before exposing this endpoint to untrusted high-volume
traffic, and validate the selected provider's retention and privacy terms.

# Customer support endpoint

## Endpoint and access

`POST /api/support/ask` requires a valid bearer token for an active `CUSTOMER`
account. The request can contain a question and an optional positive order ID:

```http
POST /api/support/ask
Authorization: Bearer <access-token>
Content-Type: application/json

{"question":"What is the latest status of my order?","order_id":314}
```

The response contains an answer, whether order context was used, and whether
the answer came from the configured AI endpoint or the deterministic fallback:

```json
{
  "answer": "Order 314 is ready for rider pickup. No payment event is recorded for this order.",
  "order_id": 314,
  "order_context_used": true,
  "ai_generated": false,
  "result": "fallback"
}
```

Questions are limited to 2,000 characters. Extra request fields are rejected.
Clients cannot supply a customer ID. When an order ID is present, the database
query is scoped to both that ID and the authenticated user's ID. Missing and
non-owned orders receive the same `404 Order not found` response.

## AI configuration and fallback

No AI provider was previously configured. The optional integration uses the
existing HTTPX dependency and an OpenAI-compatible chat-completions endpoint.
Set all of these environment variables to enable it:

- `SUPPORT_AI_API_KEY` — stored as a secret and never logged.
- `SUPPORT_AI_ENDPOINT_URL` — full chat-completions endpoint URL.
- `SUPPORT_AI_MODEL` — provider model name.

Without complete configuration, or if the provider times out or returns an
error, the endpoint returns a deterministic fallback. Provider calls have an
8-second total timeout and a 2-second connection timeout. No provider
credentials are hardcoded and no package was added.

Order context contains only the owner-verified order ID and status, whether a
rider is assigned, and the latest recorded payment-event status. It does not
include customer identity, raw payment data, rider location, or ETA. The prompt
treats both the question and context as untrusted data and instructs the model
to use only supplied facts. The deterministic fallback states only recorded
status/payment information and clearly says that live location or ETA is
unavailable. General questions receive a capability-oriented fallback.

## Limitations and risks

- Provider output is model-generated and cannot be guaranteed perfectly
  grounded despite the system instruction. Review the provider and model before
  enabling it for customer traffic.
- The provider receives the submitted question and minimized verified order
  context. Do not include secrets or unrelated personal data in support prompts.
- Payment context reflects the latest persisted webhook event, not a complete
  payment ledger. No payment event means the support service cannot confirm a
  payment.
- The support endpoint does not provide real-time rider location or ETA.
- Rate limiting and broader request-body limits remain deployment/application
  controls to configure separately.

## Security tests

`tests/unit/test_support.py` covers customer-only access, owner-scoped order
lookup, response redaction, request validation, missing provider configuration,
provider timeout/error fallback, and the configured provider request timeout.
Tests use SQLite and provider mocks; they do not verify a live AI provider.

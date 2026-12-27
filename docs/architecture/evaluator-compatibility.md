# Evaluator compatibility notes

## Payment webhook

`POST /api/payments/webhook` accepts `X-Signature: t=<unix seconds>,v1=<hex
HMAC-SHA256>`. The signed bytes are the ASCII timestamp, a period (`.`), and
the exact raw JSON body. The required success event is
`{"id":"...","type":"payment.succeeded","data":{"order_id":123,"amount":100}}`.
The timestamp has a five-minute tolerance and the unique event ID is persisted
to prevent duplicate effects. A payment event records a result only; it does
not accept an order or dispatch a rider. For current MVP data, amount is
validated as positive but cannot be reconciled against an order price because
pricing is not implemented.

## Evaluation actors

Set `EVAL_HOOKS_ENABLED=true` only in an evaluator environment. When enabled,
`POST /api/eval/actors` accepts numeric `riders`, `restaurants`, and `customers`
counts, a `near` object with `lat` and `lng`, and numeric `rider_capacity`.
It returns rider objects with `id`, JWT `token`, and `capacity`, plus
restaurant and customer objects with `id` and JWT `token`. Rider locations and
restaurant coordinates are seeded at the supplied coordinates. Tokens use the
normal application JWT signing configuration. The hook is not registered when
the flag is false.

This hook creates persistent test actors and has no cleanup lifecycle. Keep it
disabled in production.

## Orders

`GET /api/orders/{id}` is customer-only and scopes lookup to the authenticated
customer. The JSON response contains `total`, represented as a nullable decimal
with two fractional digits. It remains `null` until item and pricing rules
exist; the API does not fabricate or infer a price. A nullable column preserves
existing orders and avoids a false zero total.

## Rider offers

`GET /api/riders/{id}/offers` is rider-owned and pending-only. Its response
wrapper is `{"offers":[{"offer_id":"...","order_id":"..."}]}`; both IDs
are serialized as strings to match the evaluator hook contract.

# Order creation threat model

## Scope and assumptions

This note covers `POST /api/orders`, the synchronous FastAPI/SQLAlchemy
application, and PostgreSQL as the authoritative store. The authenticated user
is loaded from the database and must have the `CUSTOMER` role. The request body
currently contains only `restaurant_id`; the customer ID is never accepted from
the client.

## Idempotency and duplicate requests

The `Idempotency-Key` value is scoped to the authenticated customer by the
unique database constraint on `(customer_id, idempotency_key)`. The service
compares the stored restaurant ID with the new payload: identical requests
return the existing order, and key reuse with a different restaurant returns
HTTP 409. Keys are length-limited and are not trimmed or otherwise normalized.

## Race protection and transaction atomicity

Order insertion uses PostgreSQL `ON CONFLICT ON CONSTRAINT` against the named
customer/key constraint. A losing concurrent insert retrieves the committed
winner, so only the inserting request adds the initial `PLACED` history row.
The order and initial history record are committed in one transaction; database
errors trigger rollback and produce a generic service-unavailable response.

The endpoint checks that a restaurant exists and is active before creating a
new order. Existing idempotent requests are resolved first so a retry does not
create a second order merely because restaurant availability changed later.

## Threats, controls, and residual risks

| Threat | Control | Test / residual risk |
| --- | --- | --- |
| Actor submits another actor's object ID | Customer ID comes from `get_current_user()`; customer cancellation scopes by order and customer. Restaurant status changes scope through `restaurants.user_id`; rider delivery scopes through `riders.user_id`. | Unit/API tests check ownership. Restaurant mapping is nullable for existing rows, which remain unable to update orders until mapped. |
| Non-customer creates an order | Existing database-backed `require_roles(UserRole.CUSTOMER)` dependency | Unit/API test checks 403 before service invocation |
| Duplicate or altered retry | Customer-scoped unique constraint and stored restaurant comparison | Unit and integration tests; future request fields must be included in payload comparison |
| Two requests race for the same key | PostgreSQL conflict handling on the named unique constraint | Integration test uses independent sessions and synchronizes both inserts; only a PostgreSQL run verifies this behavior |
| Order exists without initial history (or vice versa) | Both records commit in one SQLAlchemy transaction | Unit rollback test and PostgreSQL integration history count |
| Invalid/unavailable restaurant | Active restaurant lookup before a new insert | Unit/API tests; restaurant deactivation can race unless future restaurant administration uses compatible locking |

The database role should remain least-privilege. The integration race test must
use a clearly named test database and an isolated temporary schema; it must not
use the application `DATABASE_URL` or a Neon development database.

## Customer cancellation

`POST /api/orders/{order_id}/status` permits CUSTOMER cancellation, mapped
RESTAURANT transitions through `READY_FOR_PICKUP`, and authenticated RIDER
delivery completion. Restaurant transition lookup scopes the order through the
authenticated user's mapped restaurant. Transition validation and history
writes are transactional. Reaching `READY_FOR_PICKUP` inserts a unique
dispatch outbox job in the same transaction. Customer cancellation and rider
delivery retain their object ownership checks. The row locks are intended to
serialize competing changes in PostgreSQL; SQLite unit tests do not verify
PostgreSQL locking behavior.

# Tomato Live

Tomato Live is an API-first food-delivery dispatch and live-tracking backend. It is designed to be exercised directly by an automated evaluator, Postman, `curl`, or another HTTP client; a separate frontend is not required.

## Capabilities

- JWT authentication with customer, restaurant, and rider roles.
- Customer order creation with customer-scoped idempotency keys.
- Explicit order lifecycle and status history.
- Restaurant-owned order progression and transactional dispatch outbox insertion.
- PostgreSQL-backed asynchronous dispatch worker with sequential rider offers, 30-second expiry, retry, and capacity-safe acceptance.
- Redis GEO rider proximity and timestamp-based location freshness.
- Customer-authorized order tracking and Server-Sent Events (SSE).
- HMAC-SHA256 payment webhook verification and replay/idempotency protection.
- Customer support endpoint with deterministic fallback when optional AI credentials are not configured.
- Optional evaluator actor seeding endpoint.

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md), [dispatch worker design](docs/architecture/dispatch-worker.md), [live tracking design](docs/architecture/live-tracking.md), and [evaluator compatibility notes](docs/architecture/evaluator-compatibility.md).

## Requirements

- Python 3.13 (Python 3.12+ should also work; production image uses 3.13).
- PostgreSQL.
- Redis 6.2+ (GEOSEARCH support is required).
- `requirements.txt` dependencies.

## Local setup

PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Set real local values in `.env`. Generate a JWT secret:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Configure:
- `DATABASE_URL`: SQLAlchemy URL, e.g. `postgresql+psycopg://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require`
- `REDIS_URL`: Redis connection URL, including TLS scheme if required by the provider.
- `JWT_SECRET_KEY`: random secret of at least 32 UTF-8 bytes.
- `PAYMENT_WEBHOOK_SECRET`: webhook HMAC secret when payment webhook processing is enabled.
- `EVAL_HOOKS_ENABLED=true`: only for the evaluator deployment that requires `POST /api/eval/actors`.

Do not commit `.env`, credentials, database URLs, or provider API keys.

## Database migrations

Review the migration chain before applying it. For a new database:

```powershell
alembic upgrade head
```

For deployment, run this command as a one-off release/pre-deploy step using the same `DATABASE_URL` as the API and worker. Do not run migrations automatically in every API or worker startup. Back up production data before applying schema changes.

## Run API and worker

Run the API in one terminal:

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Run the dispatch worker in a second terminal:

```powershell
python -m app.modules.dispatch.worker
```

Both processes require the same `DATABASE_URL` and `REDIS_URL`. The API also requires `JWT_SECRET_KEY`; the current shared Redis client configuration loads application settings, so provide the same valid JWT secret to the worker too.

Useful URLs:
- API root: `http://localhost:8000/`
- OpenAPI / Swagger UI: `http://localhost:8000/docs`
- OpenAPI JSON: `http://localhost:8000/openapi.json`
- Database health: `http://localhost:8000/health/db`

The dispatch worker is essential: without it, restaurant READY transitions can create durable jobs but no rider offers will be generated.

## Core API surface

All API routes are under `/api` unless noted.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/auth/register` | Register an actor |
| `POST` | `/api/auth/login` | Obtain JWT |
| `POST` | `/api/orders` | Create an order; send `Idempotency-Key` |
| `GET` | `/api/orders/{order_id}` | Get an owned order |
| `POST` | `/api/orders/{order_id}/status` | Actor-authorized lifecycle action |
| `POST` | `/api/riders/{rider_id}/location` | Rider location update |
| `GET` | `/api/riders/{rider_id}/offers` | List pending rider offers |
| `POST` | `/api/riders/{rider_id}/offers/{offer_id}/accept` | Accept a rider offer |
| `GET` | `/api/orders/{order_id}/track` | Get current tracking snapshot |
| `GET` | `/api/orders/{order_id}/track/stream` | Subscribe to SSE tracking updates |
| `POST` | `/api/payments/webhook` | Verify/process payment webhook |
| `POST` | `/api/support/ask` | Ask about an owned order |
| `POST` | `/api/eval/actors` | Seed evaluator actors when enabled |

The exact request/response schemas are published by FastAPI at `/docs`. Authentication uses `Authorization: Bearer <token>` where applicable. Role and ownership checks are enforced by the API.

## Dispatch behavior

1. A mapped restaurant user advances its order to `READY_FOR_PICKUP`.
2. The order transition and unique `dispatch_jobs` outbox row are committed in one PostgreSQL transaction.
3. The separate worker claims due jobs using PostgreSQL row locking with `SKIP LOCKED`.
4. It searches Redis GEO for fresh nearby riders, then checks availability and capacity in PostgreSQL.
5. It creates one pending offer with a 30-second deadline.
6. If the offer expires, the worker marks it expired and tries the next eligible rider.
7. Offer acceptance performs the authoritative capacity increment and order assignment transactionally.

Redis location freshness is based on server-side last-seen timestamps; dispatch excludes locations older than 60 seconds at candidate lookup and performs a final freshness check before offer insertion. PostgreSQL remains authoritative for assignments and rider capacity.

## Tests

Run:

```powershell
pytest -q tests/
```

PostgreSQL integration tests are opt-in and require a dedicated disposable test database:

```powershell
$env:TOMATO_TEST_DATABASE_URL = "postgresql+psycopg://.../tomato_test"
pytest -q tests/integration/
```

The integration fixture is designed to reject production/Neon hosts and requires a test-named database. Never point it at production. Redis behavior in unit tests uses fakes unless a live Redis test is explicitly configured.

Report skipped integration tests honestly: passing unit tests do not prove PostgreSQL row-locking behavior or managed Redis behavior.

## Deployment

A Docker image and Render Blueprint are included:
- `Dockerfile`
- `render.yaml`

The Free-plan Blueprint defines one public web service. Its container supervisor starts exactly one API process and one dispatch worker process. Configure `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET_KEY`, and `PAYMENT_WEBHOOK_SECRET` as provider secrets. The evaluator API service has `EVAL_HOOKS_ENABLED=true`.

This combined arrangement fits the Free plan but is not continuously available: when Render spins down an inactive Free web service, both the API and dispatch worker stop. Requests can incur cold-start delay, and dispatch jobs wait in PostgreSQL until the container wakes. Use a paid always-on web service or separate persistent worker for reliable continuous dispatch. Apply `alembic upgrade head` once as a controlled deployment step before routing evaluator traffic.

## Security notes

- Never upload or commit `.env`.
- Use unique production JWT and webhook secrets.
- Use TLS database/Redis URLs where supported.
- Keep evaluator hooks enabled only on the intended evaluator deployment.
- Do not expose database credentials in logs, screenshots, issue reports, or walkthrough recordings.
- See `docs/security/` and `docs/threat-model/` for implementation-specific notes.

## Known limitations

- ETA is an approximate straight-line estimate to the restaurant at a fixed assumed speed; road routing and customer destination coordinates are not implemented.
- Rider offline status is inferred from location freshness, not a separate persisted online/offline state.
- Redis GEO stale members are ignored by timestamp checks; periodic index pruning is not yet implemented.
- Dispatch jobs that reach `EXHAUSTED` or `FAILED` do not currently have an operator requeue endpoint.
- PostgreSQL and managed Redis behavior must be verified in the target deployment environment; unit tests with fakes do not replace those checks.

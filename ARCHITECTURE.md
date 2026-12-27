# Tomato Live — Architecture

## System boundary

Tomato Live is an API-first backend. Clients and the evaluator communicate with FastAPI over HTTP/HTTPS. No browser frontend is required.

```text
Evaluator / API client
        |
      HTTPS
        |
   FastAPI API
    /       \
   /         \
PostgreSQL   Redis
   ^           ^
   |           |
Dispatch worker
   |
   +-- claims durable dispatch jobs from PostgreSQL
   +-- queries nearby rider coordinates from Redis GEO
   +-- checks rider eligibility and writes offers in PostgreSQL
```

## Components

### FastAPI application

- Authenticates users with JWT.
- Enforces customer, restaurant, and rider roles.
- Applies ownership checks before exposing orders, offers, or tracking.
- Creates orders and records state history.
- Accepts rider location updates.
- Exposes current tracking and SSE endpoints.
- Verifies payment webhook signatures and replay protection.
- Provides data-scoped customer support responses.
- Registers evaluator actor seeding only when `EVAL_HOOKS_ENABLED=true`.

### PostgreSQL

PostgreSQL is the durable source of truth for:
- Users and role mappings.
- Restaurants and riders.
- Orders and status history.
- Rider offers and acceptance state.
- Payment webhook event idempotency.
- Dispatch outbox jobs and retry/failure metadata.

Transactions and row locks protect order assignment, rider capacity, offer lifecycle, and dispatch job progression. The worker uses `FOR UPDATE SKIP LOCKED` to claim independent due jobs.

### Redis

Redis is used for ephemeral, frequently updated rider location:
- GEO index stores rider coordinates.
- Sorted-set last-seen scores store server-generated Unix timestamps.
- Dispatch candidate lookup applies a 60-second freshness threshold.
- Redis is not the source of truth for rider capacity or assignment.

### Dispatch worker

The worker runs as a separate process and uses process-local database and Redis clients. It:
1. Claims one due outbox job.
2. Locks and validates the order.
3. Expires a due offer if necessary.
4. Finds nearby fresh rider candidates.
5. Filters candidates against PostgreSQL availability and capacity.
6. Creates a single 30-second pending offer.
7. Schedules the job for offer expiry or bounded retry.
8. Records unexpected failures in a fresh transaction with bounded backoff and a terminal failure threshold.

The API and worker must share the same PostgreSQL and Redis services and compatible environment configuration. They must not share SQLAlchemy sessions.

## Critical flows

### Order dispatch

`READY_FOR_PICKUP` and the unique outbox row are committed in the same PostgreSQL transaction. This avoids the dual-write failure where an order becomes ready but a separately enqueued Redis job is lost.

### Offer acceptance

Acceptance locks the order and offer, validates rider ownership and expiry, conditionally increments rider capacity, conditionally assigns the order, updates offer state, and writes status history in one transaction. Creating an offer does not reserve capacity.

### Live tracking

Rider updates write coordinates and last-seen time to Redis. Customer tracking endpoints first verify order ownership in PostgreSQL, then read the assigned rider's latest location. SSE emits tracking changes while the client remains connected.

## Deployment topology

The Free Render deployment runs one container with a small shell supervisor:
- API process: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Dispatch worker process: `python -m app.modules.dispatch.worker`

The supervisor starts exactly one of each process, forwards termination by stopping both children, and exits nonzero if either child exits unexpectedly. Both processes use the same `DATABASE_URL`, `REDIS_URL`, and valid `JWT_SECRET_KEY`; the API additionally uses the evaluator flag and payment webhook secret when those features are required.

Render Free services spin down during inactivity. When the container sleeps, both API and worker stop; queued dispatch waits until the service wakes, and API requests may experience cold-start delay. This is a submission/demo option, not an always-on dispatch guarantee. A paid always-on service or separate persistent worker is needed for continuous dispatch.

Apply Alembic migrations once through a controlled release step. Do not run schema migrations concurrently from every replica.

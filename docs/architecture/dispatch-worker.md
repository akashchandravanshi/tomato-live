# Queue-driven dispatch worker

## Durable queue and ownership

When a mapped RESTAURANT moves an owned order from `PREPARING` to
`READY_FOR_PICKUP`, the order update, RESTAURANT history row, and one
`dispatch_jobs` outbox row commit together. `uq_dispatch_jobs_order_id` makes
job creation idempotent. The worker claims due rows with PostgreSQL
`FOR UPDATE SKIP LOCKED`; job state and offer creation are committed in the
same transaction. PostgreSQL remains authoritative for order state, rider
availability/capacity, offers, and assignment.

`riders.user_id` and `restaurants.user_id` are nullable unique foreign keys so
existing unmapped records stay valid. Evaluator-created restaurants are mapped
to their generated RESTAURANT users. Only that user can mark an order for its
mapped restaurant ready.

## Location and candidate selection

The existing tracking service is the only location write path. It writes
coordinates to `tomato-live:riders:geo` and server UTC timestamps to
`tomato-live:riders:last-seen`. Candidate lookup uses Redis GEO nearest-first
within 50 km and excludes location timestamps older than 60 seconds. Each
candidate is then checked in PostgreSQL for availability and unused capacity.
Offer creation does not increment `active_orders`; acceptance retains the
atomic conditional capacity update.

## Offer lifecycle and recovery

The worker offers to one rider at a time. Every pending offer expires exactly
30 seconds after creation. A due job marks an expired pending offer `EXPIRED`
and selects the next nearby rider that has not previously received an offer
for that order. `uq_rider_offers_one_pending_per_order` is a PostgreSQL partial
unique index protecting the one-live-offer rule; the existing
`uq_rider_offers_order_id_rider_id` still prevents repeat offers to the same
rider. The migration expires all but the newest currently pending offer per
order before creating the partial index, preserving the invariant for existing
rows.

If nearby riders exist but none currently meet PostgreSQL availability or
capacity checks, the job retries every five seconds up to twelve times before
becoming `EXHAUSTED`. It also becomes `EXHAUSTED` after 100 offers or when all
fresh nearby riders have already been offered. A completed/assigned or no
longer-ready order ends as `COMPLETED`. `PENDING` and `WAITING` jobs remain in
PostgreSQL with a durable `next_attempt_at`, so process restart does not erase
progress.

Unexpected per-job failures are isolated from the rest of a worker batch. The
failed processing transaction is rolled back and closed before a fresh session
increments `failure_count`, stores a fixed safe reason code, and schedules the
next attempt with exponential backoff (1, 2, 4, ... seconds, capped at 300
seconds). `DISPATCH_JOB_MAX_FAILURES` defaults to 5 and is bounded from 1 to
100. At the threshold the job becomes terminal `FAILED`; failure text and
exception details are never stored. The fresh-session recorder compares the
job progress snapshot captured before processing, so it cannot overwrite a
different worker's committed progress. If failure recording itself fails, its
transaction rolls back and the job remains unchanged for a later worker pass.

The worker rechecks each candidate's Redis last-seen timestamp immediately
before attempting offer creation and excludes locations older than 60 seconds.
This narrows the stale-location race but cannot make a Redis freshness read
atomic with the PostgreSQL transaction; a location can age immediately after
the recheck. Initial GEO lookup freshness is also checked at lookup time.

## Running the worker

Run it separately from Uvicorn, with the same `DATABASE_URL` and `REDIS_URL`:

```powershell
.\.venv\Scripts\python.exe -m app.modules.dispatch.worker
```

The process also needs a valid `JWT_SECRET_KEY` because the current central
settings object validates it when loading `REDIS_URL`. The worker creates its
own process-local SQLAlchemy engine/session factory and Redis connection pool;
it never shares a request session. It uses one short-lived SQLAlchemy session
per job and disposes the pools when stopped.

## Limits and verification

The 50 km search radius and retry limits are initial operating bounds, not
learned dispatch policy. GEO stale members are ignored by timestamp; this
implementation does not periodically remove old member IDs from the Redis
indexes. PostgreSQL integration tests use only `TOMATO_TEST_DATABASE_URL`, a
test-named database, and an isolated schema. Unit tests and SQLite do not prove
PostgreSQL lock or multi-process behavior, and fake Redis tests do not prove a
managed Redis deployment.

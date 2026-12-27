# Dispatch worker threat model

## Scope and trust boundaries

The HTTP service accepts authenticated actors and writes PostgreSQL. A
separate worker reads durable dispatch jobs, Redis GEO location data, and
PostgreSQL rider/order records. Redis coordinates are untrusted candidate
discovery data; PostgreSQL is authoritative for rider identity, availability,
capacity, offer state, and order assignment.

## Threats and controls

| Threat | Control | Residual risk / test |
| --- | --- | --- |
| A restaurant marks another restaurant's order ready | Nullable unique Restaurant-to-User mapping; query scopes both order and restaurant ownership; role and transition validation | Unit tests cover owner and non-owner paths. Existing unmapped restaurants cannot perform the transition until explicitly mapped. |
| READY transition commits but dispatch is lost | Outbox row is inserted in the same PostgreSQL transaction; unique order constraint | SQLite tests verify atomic state and one job. PostgreSQL worker tests use isolated test schemas. |
| Multiple workers dispatch the same order | `FOR UPDATE SKIP LOCKED` job claim, order row lock, one-job-per-order unique constraint, partial unique pending-offer index | PostgreSQL integration test is required to verify independent worker claims. |
| Stale or forged location attracts an offer | Location coordinates and server timestamp share the service write path; worker filters entries older than 60 seconds; database decides availability/capacity | Unit tests use fake Redis. Redis itself is not authoritative and may be unavailable. |
| Rider capacity is consumed by an offer or oversubscribed on acceptance | Offer insertion does not increment capacity; acceptance uses conditional atomic increment and order assignment in one transaction | Existing PostgreSQL integration tests cover concurrent acceptance/capacity; no Redis lock is used. |
| A stale offer is accepted after its deadline | Worker expires due offer under the order lock; acceptance independently checks UTC expiry and status | Worker scheduling may run late; acceptance rejects based on the stored expiry even before worker cleanup. |
| Worker restarts lose dispatch progress | `next_attempt_at`, attempt counters, and status are persisted in PostgreSQL; uncommitted claims roll back | Restart recovery is covered by unit tests; live process restart and Neon are not verified. |
| Redis or database errors expose secrets or strand a job | Generic worker logs/errors; transaction rollback leaves the durable job due for retry | Operational alerting/backoff beyond the bounded job retry policy remains a deployment concern. |

## Assumptions and follow-up

Redis is available to both processes through `REDIS_URL`; each process owns its
own connection pool. The current GEO indexes retain stale IDs, which are
ignored by last-seen checks but are not periodically pruned. Add safe pruning
and operational metrics if rider churn makes the indexes grow materially.
PostgreSQL migrations must be applied through the deployment's migration
process before starting the new worker.

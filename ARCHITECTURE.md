# Tomato Live — System Architecture

## 1. Overview

Tomato Live is an API-first food delivery backend designed around asynchronous dispatch, transactional order management, rider proximity discovery, and live delivery tracking.

The system coordinates four primary actors:

- **Customer:** Creates orders and monitors delivery progress.
- **Restaurant:** Processes orders and marks them ready for pickup.
- **Rider:** Publishes location updates and responds to delivery offers.
- **Evaluator / API Client:** Interacts with the system through documented HTTP APIs.

The architecture uses:

- FastAPI for HTTP request handling and business APIs.
- PostgreSQL for durable application state and transactional consistency.
- Redis for rider location indexing and proximity discovery.
- A separate dispatch worker process for asynchronous job processing.

The central architectural principle is to keep durable business state in PostgreSQL while using Redis for frequently changing location data.

---

## 2. High-Level Architecture

```mermaid
flowchart TB
    Customer["Customer"]
    Restaurant["Restaurant"]
    Rider["Rider"]
    Evaluator["Evaluator / API Client"]

    subgraph Render["Render Application Container"]
        API["FastAPI Application"]
        Worker["Dispatch Worker"]
        Supervisor["Process Supervisor"]
    end

    PostgreSQL[("Neon PostgreSQL")]
    Redis[("Upstash Redis")]

    Customer -->|"HTTPS / REST"| API
    Restaurant -->|"HTTPS / REST"| API
    Rider -->|"HTTPS / REST"| API
    Evaluator -->|"HTTPS / REST"| API

    API -->|"Orders / Users / Offers"| PostgreSQL
    API -->|"Location updates"| Redis

    Worker -->|"Dispatch jobs / assignments"| PostgreSQL
    Worker -->|"GEO candidate discovery"| Redis

    Supervisor -.-> API
    Supervisor -.-> Worker
```

### Component responsibilities

| Component | Responsibility |
|---|---|
| FastAPI | Authentication, authorization, validation and business APIs |
| PostgreSQL | Durable application state and transactional operations |
| Redis | Rider location storage and proximity queries |
| Dispatch Worker | Asynchronous dispatch and rider offer lifecycle |
| Process Supervisor | Starts and monitors API and worker processes |
| Render | Hosts the application container |
| Neon | Managed PostgreSQL database |
| Upstash | Managed Redis service |

The production deployment currently uses one Render Web Service containing both the API and worker.

---

## 3. Application Components

### 3.1 FastAPI Application

The API is responsible for synchronous client interactions.

Its responsibilities include:

1. Authenticating users.
2. Enforcing role-based access control.
3. Validating incoming requests.
4. Managing order lifecycle operations.
5. Creating durable dispatch jobs.
6. Receiving rider location updates.
7. Providing tracking snapshots and SSE streams.
8. Verifying payment webhooks.
9. Providing order-scoped customer support.
10. Exposing optional evaluator functionality.

Authentication uses JWT, and passwords are hashed with Argon2id.

Database transactions are used for operations requiring multiple related state changes.

### 3.2 PostgreSQL

PostgreSQL is the system's durable source of truth.

It stores:

- User identities and role information.
- Restaurant and rider mappings.
- Orders and lifecycle state.
- Order status history.
- Rider offers and assignment information.
- Dispatch jobs and retry metadata.
- Payment webhook event records.

PostgreSQL also provides transaction and row-locking mechanisms used to coordinate concurrent dispatch operations.

### 3.3 Redis

Redis handles frequently updated rider location data.

It stores two primary structures:

| Redis key | Data structure | Purpose |
|---|---|---|
| `tomato-live:riders:geo` | GEO index | Rider coordinates |
| `tomato-live:riders:last-seen` | Sorted set | Server-generated location timestamps |

Redis is not authoritative for rider capacity, order assignment, or payment state.

PostgreSQL remains responsible for those durable business operations.

### 3.4 Dispatch Worker

The dispatch worker runs as a separate process from FastAPI.

It continuously checks PostgreSQL for due dispatch jobs.

Its responsibilities include:

1. Claiming a due dispatch job.
2. Validating the associated order.
3. Checking for existing pending offers.
4. Expiring offers when their deadline passes.
5. Discovering nearby riders through Redis GEO.
6. Filtering riders using PostgreSQL eligibility data.
7. Creating a sequential rider offer.
8. Scheduling subsequent processing or retries.
9. Recording unexpected failures.

The worker uses its own database sessions and Redis client configuration. SQLAlchemy sessions are not shared with the API process.

---

## 4. Data Model

The following entities represent the main persistent application model.

```mermaid
erDiagram
    USERS ||--o| RESTAURANTS : maps_to
    USERS ||--o| RIDERS : maps_to

    USERS ||--o{ ORDERS : places
    RESTAURANTS ||--o{ ORDERS : receives
    RIDERS ||--o{ ORDERS : assigned_to

    ORDERS ||--o{ ORDER_STATUS_HISTORY : records
    ORDERS ||--o{ RIDER_OFFERS : receives
    RIDERS ||--o{ RIDER_OFFERS : receives

    ORDERS ||--o| DISPATCH_JOBS : generates
    ORDERS ||--o{ PAYMENT_WEBHOOK_EVENTS : references

    USERS {
        int id PK
        string email
        string password_hash
        string role
        boolean is_active
    }

    RESTAURANTS {
        int id PK
        int user_id FK
        string name
        string address
        float latitude
        float longitude
        boolean is_active
    }

    RIDERS {
        int id PK
        int user_id FK
        boolean is_available
        int active_orders
        int max_capacity
    }

    ORDERS {
        int id PK
        int customer_id FK
        int restaurant_id FK
        int rider_id FK
        string status
        string idempotency_key
        decimal total
    }

    ORDER_STATUS_HISTORY {
        int id PK
        int order_id FK
        string old_status
        string new_status
        string actor_type
        int actor_id
    }

    RIDER_OFFERS {
        int id PK
        int order_id FK
        int rider_id FK
        string status
        datetime expires_at
        datetime responded_at
    }

    DISPATCH_JOBS {
        int id PK
        int order_id FK
        string status
        int attempt_count
        int retry_count
        int failure_count
        datetime next_attempt_at
    }

    PAYMENT_WEBHOOK_EVENTS {
        int id PK
        string provider_event_id
        int order_id FK
        string event_type
        string payload_digest
    }
```

The diagram is a conceptual representation of the main persisted entities and relationships. Exact constraints, nullability, indexes, and column types are defined by SQLAlchemy models and Alembic migrations.

### Important data model decisions

**Users and role mappings**

Restaurant and rider records have nullable unique user mappings, allowing account associations while preserving compatibility with existing unmapped records.

**Orders**

Orders reference customers and restaurants and may reference an assigned rider.

The order total is nullable because a complete pricing model is not currently implemented.

Customer-scoped idempotency keys prevent duplicate order creation for the same customer and key.

**Rider offers**

A unique order/rider pair prevents duplicate offers to the same rider.

A PostgreSQL partial unique index enforces at most one pending offer per order.

**Dispatch jobs**

A unique dispatch workflow is associated with each order.

The job stores retry scheduling and failure metadata.

**Payment webhook events**

Provider event identifiers are used for idempotency.

The system stores event metadata and payload digests rather than payment card information.

**Rider locations**

Location data is intentionally stored in Redis rather than in a durable PostgreSQL location-history table.

---

## 5. Order Lifecycle

The order lifecycle and dispatch workflow are separate concepts.

The order describes the customer-facing business state, while the dispatch job describes asynchronous rider assignment work.

The actual allowed order transitions are enforced by the application service layer.

A simplified business progression is:

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> CONFIRMED
    CONFIRMED --> PREPARING
    PREPARING --> READY_FOR_PICKUP
    READY_FOR_PICKUP --> PICKED_UP
    PICKED_UP --> DELIVERED
```

This diagram represents the normal successful progression, not every exceptional transition or cancellation rule. The implementation's transition validation remains authoritative.

---

## 6. Transactional Outbox Pattern

### Problem

A restaurant marking an order ready must also initiate asynchronous dispatch.

If the order update and queue publication are independent operations, a failure between them can leave an order ready without a corresponding dispatch task.

### Solution

Tomato Live uses a PostgreSQL-backed transactional outbox.

The order status transition and dispatch job insertion occur within the same database transaction.

```mermaid
sequenceDiagram
    participant Restaurant
    participant API as FastAPI
    participant DB as PostgreSQL
    participant Worker

    Restaurant->>API: Mark order READY_FOR_PICKUP

    API->>DB: Begin transaction
    API->>DB: Update order status
    API->>DB: Insert dispatch job
    API->>DB: Commit transaction

    DB-->>API: Commit successful
    API-->>Restaurant: Status update response

    Worker->>DB: Poll due dispatch jobs
    DB-->>Worker: Available dispatch job
```

### Benefits

- Avoids the database/queue dual-write problem.
- Keeps dispatch work durable.
- Allows worker recovery after temporary process downtime.
- Makes job state inspectable through PostgreSQL.
- Avoids requiring a separate message broker for the current deployment.

### Trade-offs

- The worker must poll PostgreSQL.
- Dispatch progress depends on database availability.
- Polling introduces additional database queries.
- A worker outage delays processing but does not automatically remove the persisted job.

---

## 7. Dispatch Job Processing

The worker claims due jobs using PostgreSQL row locking.

The implementation uses:

`FOR UPDATE SKIP LOCKED`

This allows multiple worker processes to claim independent jobs without intentionally processing the same locked job concurrently.

### Simplified dispatch processing flow

```mermaid
flowchart TD
    A["Worker polling loop"] --> B["Find due dispatch job"]
    B --> C{"Job available?"}

    C -->|"No"| A
    C -->|"Yes"| D["Claim job with row lock"]

    D --> E["Validate order state"]
    E --> F{"Order eligible?"}

    F -->|"No"| G["Stop or update job"]
    F -->|"Yes"| H["Check pending offer"]

    H --> I{"Pending offer exists?"}
    I -->|"Yes"| J["Check expiry"]
    I -->|"No"| K["Find nearby riders"]

    J -->|"Not expired"| L["Schedule next check"]
    J -->|"Expired"| K

    K --> M["Check rider eligibility"]
    M --> N{"Eligible candidate?"}

    N -->|"No"| O["Defer or exhaust"]
    N -->|"Yes"| P["Create rider offer"]

    P --> Q["Schedule offer expiry"]
    Q --> A

    O --> A
    L --> A
    G --> A
```

### Rider candidate discovery

Candidate selection uses two data sources.

**Redis:**

- Finds riders within the configured GEO radius.
- Retrieves rider coordinates.
- Checks location freshness.

**PostgreSQL:**

- Confirms rider records exist.
- Checks rider availability.
- Checks active order count.
- Checks maximum rider capacity.

The implementation currently uses:

| Parameter | Value |
|---|---:|
| Nearby search radius | 50 km |
| Maximum location age for dispatch | 60 seconds |
| Offer lifetime | 30 seconds |
| No-candidate retry interval | 5 seconds |
| No-candidate retry limit | 12 |

These values are implementation settings and may change with future configuration updates.

### Retry and failure handling

The implementation distinguishes between:

- No eligible candidate found.
- An offer awaiting response.
- An expired offer.
- An unexpected processing exception.

No-candidate retries and unexpected processing failures are tracked separately.

A job can reach a terminal state after exhausting its configured retry or failure threshold.

The current system does not provide a dedicated operator-facing requeue endpoint for terminal dispatch jobs.

---

## 8. Rider Offer Lifecycle

Rider offers are created sequentially rather than broadcast to every nearby rider.

```mermaid
stateDiagram-v2
    [*] --> PENDING

    PENDING --> ACCEPTED: Rider accepts
    PENDING --> REJECTED: Rider rejects
    PENDING --> EXPIRED: Deadline passes

    ACCEPTED --> [*]
    REJECTED --> [*]
    EXPIRED --> [*]
```

### Sequential offer behavior

1. The worker discovers nearby eligible riders.
2. A pending offer is created for one rider.
3. The offer has a 30-second response deadline.
4. The worker waits for acceptance or expiration.
5. If the offer expires, the worker can attempt another eligible rider.

The partial unique index on pending offers prevents multiple simultaneous pending offers for the same order.

### Why sequential offers?

Advantages:

- Prevents unnecessary simultaneous claims.
- Simplifies offer ownership.
- Reduces race conditions during assignment.
- Provides predictable offer expiration behavior.

Trade-off:

- Delivery assignment can take longer if riders do not respond.

---

## 9. Atomic Rider Acceptance

Rider acceptance is a critical concurrency-sensitive operation.

Two requests must not assign the same order to different riders or exceed rider capacity.

The implementation performs authoritative assignment checks inside a PostgreSQL transaction.

```mermaid
sequenceDiagram
    participant Rider
    participant API
    participant DB as PostgreSQL

    Rider->>API: Accept offer
    API->>DB: Begin transaction

    API->>DB: Lock order and offer
    API->>DB: Validate ownership and expiry
    API->>DB: Check rider capacity

    alt All validations pass
        API->>DB: Increment active_orders
        API->>DB: Assign rider to order
        API->>DB: Update offer status
        API->>DB: Write order history
        API->>DB: Commit transaction
        API-->>Rider: Acceptance successful
    else Validation fails
        API->>DB: Rollback transaction
        API-->>Rider: Rejection / conflict
    end
```

### Important design principle

Redis is not used to reserve rider capacity.

PostgreSQL performs the authoritative capacity and assignment operations because those values require durable transactional consistency.

Creating an offer does not itself reserve capacity.

---

## 10. Rider Location and Live Tracking

### Location update flow

Riders publish their coordinates through:

`POST /api/riders/{rider_id}/location`

The API verifies the rider's identity and stores the location information in Redis.

The Redis service maintains:

- A GEO index for spatial lookup.
- A sorted set for server-generated last-seen timestamps.

```mermaid
sequenceDiagram
    participant Rider
    participant API as FastAPI
    participant Redis

    Rider->>API: Publish latitude and longitude
    API->>API: Validate rider identity
    API->>Redis: GEOADD rider coordinates
    API->>Redis: ZADD last-seen timestamp
    Redis-->>API: Write result
    API-->>Rider: Location stored
```

The implementation uses a transactional Redis pipeline for the location and timestamp updates.

### Freshness policy

The tracking service defines:

| Setting | Value |
|---|---:|
| Location TTL | 300 seconds |
| Dispatch maximum location age | 60 seconds |
| Dispatch GEO radius | 50 km |

The distinction matters:

- The location retention TTL controls how long location data may remain available.
- The dispatch freshness threshold determines whether a rider is considered sufficiently current for dispatch.

A location can still exist in Redis while being too old to qualify for dispatch.

### Customer tracking

Customers can retrieve tracking information through:

`GET /api/orders/{order_id}/track`

The API checks order ownership before accessing tracking information.

The SSE endpoint:

`GET /api/orders/{order_id}/track/stream`

provides tracking updates while the client connection remains active.

---

## 11. Payment Webhook Processing

The payment webhook endpoint is:

`POST /api/payments/webhook`

The implementation uses:

- HMAC-SHA256 signature verification.
- Provider event identifiers.
- Persistent webhook event records.
- Idempotency protection.

The webhook processing flow is designed to reject invalid signatures and prevent duplicate event processing.

The system does not currently implement complete provider-specific payment reconciliation or store card information.

---

## 12. Security Architecture

### Authentication

- JWT-based authentication.
- Argon2id password hashing.
- Role-based access control.
- User and resource ownership checks.

### API authorization

Customer, restaurant, and rider operations are restricted to the corresponding actor and resource ownership rules.

### Payment security

Webhook signatures are verified using HMAC-SHA256.

Event identifiers provide durable idempotency protection.

### Database security

- SQLAlchemy parameterized queries.
- Database transactions for critical state transitions.
- Database constraints and indexes.
- Separate database sessions per process.

### Operational security

- Secrets are supplied through environment variables.
- `.env` is excluded from version control.
- Production credentials must not appear in logs or documentation.
- Evaluator hooks should be enabled only in the intended evaluator environment.

---

## 13. Deployment Architecture

The current production environment uses:

| Service | Provider |
|---|---|
| Application hosting | Render |
| Relational database | Neon |
| Redis | Upstash |
| API framework | FastAPI |
| Container runtime | Docker |

### Combined API and worker deployment

The current Render Free deployment uses one web service containing two processes:

```mermaid
flowchart TB
    Render["Render Web Service"]

    Supervisor["start.sh Supervisor"]

    API["Uvicorn / FastAPI"]
    Worker["Dispatch Worker"]

    DB[("Neon PostgreSQL")]
    Redis[("Upstash Redis")]

    Render --> Supervisor
    Supervisor --> API
    Supervisor --> Worker

    API --> DB
    API --> Redis

    Worker --> DB
    Worker --> Redis
```

The process supervisor:

- Starts one API process.
- Starts one dispatch worker process.
- Uses the Render-provided port.
- Handles termination by stopping both children.
- Exits nonzero if either child exits unexpectedly.

Both processes use compatible environment configuration and connect independently to the same managed services.

### Free-tier trade-off

The combined deployment avoids requiring a separately billed background worker.

However, Render Free services can spin down during inactivity.

When the service sleeps:

- The API becomes temporarily unavailable.
- The dispatch worker stops processing jobs.
- Persisted PostgreSQL jobs wait until the service wakes.
- Requests may experience cold-start delay.

This architecture is suitable for a cost-constrained demonstration but does not guarantee continuous background processing.

A paid always-on service or a separately hosted persistent worker is preferable for production reliability.

### Database migrations

Alembic migrations are applied as a controlled deployment step.

Schema migrations should not execute concurrently during every API or worker startup.

---

## 14. Failure Handling and Recovery

| Failure | Expected behavior | Limitation |
|---|---|---|
| Redis unavailable | Tracking operations can fail; dispatch processing may encounter tracking errors | Redis availability is required for rider discovery |
| Stale rider location | Rider is excluded from dispatch candidate selection | Rider must publish a fresh update |
| No eligible rider | Job is deferred and retried within configured limits | Job can eventually become exhausted |
| Offer expires | Offer can be marked expired and another candidate attempted | Assignment is delayed |
| Worker interruption | Durable PostgreSQL jobs remain available | Processing waits for worker recovery |
| Database unavailable | Transactional operations fail | PostgreSQL availability is required |
| Concurrent acceptance | Database locking and conditional updates protect assignment | Conflicting requests may be rejected |
| Terminal dispatch job | Job remains in its terminal state | No dedicated operator requeue endpoint currently exists |

### Production verification status

The production deployment has demonstrated:

- API availability.
- Database health endpoint availability.
- OpenAPI and Swagger accessibility.
- Successful database migration to the current head.
- Successful rider location API response.

However, the latest production dispatch investigation observed a READY_FOR_PICKUP order whose dispatch job exhausted its retries without creating a rider offer.

The exact cause was not confirmed against live Redis state.

Possible explanations include stale or missing rider location data, but these remain hypotheses rather than established findings.

Therefore, production end-to-end dispatch and rider acceptance are not claimed as verified.

---

## 15. Technical Trade-offs

### PostgreSQL outbox instead of a separate message broker

**Decision:** Use PostgreSQL for durable dispatch job storage.

**Reason:** The order status transition and dispatch job insertion can occur within one transaction.

**Trade-off:** Polling introduces database overhead and makes job progression dependent on PostgreSQL availability.

### Redis GEO instead of relational geospatial queries

**Decision:** Use Redis GEO for frequently updated rider coordinates.

**Reason:** Redis provides efficient proximity lookup for dynamic location data.

**Trade-off:** Redis candidate discovery and PostgreSQL eligibility checks are separate operations. Location freshness must be rechecked before offer creation, and a small race window remains.

### Sequential offers instead of broadcast dispatch

**Decision:** Offer a delivery to one rider at a time.

**Reason:** This reduces simultaneous claims and simplifies assignment.

**Trade-off:** Assignment can take longer when riders do not respond.

### PostgreSQL transactions for capacity management

**Decision:** Treat PostgreSQL as the authority for rider capacity and assignment.

**Reason:** Capacity changes and order assignment require atomicity.

**Trade-off:** Row locking can reduce throughput under heavy contention, but protects correctness.

### Combined API and worker process

**Decision:** Run both processes in one Render Free service.

**Reason:** Avoids the cost of a separate paid background worker.

**Trade-off:** Both processes stop during service spin-down, so continuous processing is not guaranteed.

### Nullable order total

**Decision:** Keep the order total nullable until a proper pricing model exists.

**Reason:** Avoid presenting an unsupported zero or fabricated price.

**Trade-off:** Financial totals are incomplete until pricing logic is implemented.

### Straight-line ETA

**Decision:** Use an approximate distance-based estimate.

**Reason:** Road routing and traffic integrations are not currently implemented.

**Trade-off:** Actual delivery times can differ substantially from the estimate.

---

## 16. Future Engineering Improvements

The following improvements are planned rather than claimed as completed:

1. Complete end-to-end production dispatch validation.
2. Improve worker observability and structured operational diagnostics.
3. Add an operator-controlled recovery workflow for exhausted dispatch jobs.
4. Introduce road-routing-based ETA calculations.
5. Add periodic Redis GEO stale-member cleanup.
6. Improve production worker availability and deployment isolation.
7. Add more managed-service integration testing.
8. Improve operational monitoring and alerting.

---

## 17. Related Documentation

- [Project README](README.md)
- [Dispatch Worker Design](docs/architecture/dispatch-worker.md)
- [Live Tracking Design](docs/architecture/live-tracking.md)
- [Evaluator Compatibility](docs/architecture/evaluator-compatibility.md)

---

## 18. Engineering Summary

Tomato Live demonstrates a backend architecture that combines synchronous API operations with asynchronous dispatch processing.

Its main engineering focus is the separation of durable business state from ephemeral location data, transactional job creation, concurrency-safe rider assignment, and real-time delivery tracking.

The project prioritizes correctness, explicit failure handling, and documented trade-offs over hiding unfinished integrations behind successful-looking demonstrations.

**Core principle: PostgreSQL owns business consistency; Redis accelerates location discovery; the dispatch worker coordinates the workflow.**

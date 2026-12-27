# 🍅 Tomato Live

### Real-Time Food Delivery Dispatch & Tracking Backend

**Tomato Live** is an API-first food delivery backend designed to manage the complete delivery workflow — from customer order creation and restaurant processing to rider discovery, delivery assignment, and live tracking.

Built with **FastAPI, PostgreSQL, Redis, and Python**, the system focuses on reliable order processing, asynchronous dispatch, concurrency-safe rider assignment, and real-time location tracking.

<p align="center">

**Production API:** https://tomato-live-ylpm.onrender.com

**Swagger Documentation:** https://tomato-live-ylpm.onrender.com/docs

**OpenAPI Specification:** https://tomato-live-ylpm.onrender.com/openapi.json

</p>

> **Deployment note:** The current production deployment uses Render's Free service. It may spin down during inactivity, causing cold starts and pausing background dispatch processing until the service wakes up.

---

## Table of Contents

- [Project Overview](#project-overview)
- [Key Features](#key-features)
- [Technology Stack](#technology-stack)
- [System Architecture](#system-architecture)
- [Order Dispatch Workflow](#order-dispatch-workflow)
- [Core API Endpoints](#core-api-endpoints)
- [Project Structure](#project-structure)
- [Local Installation](#local-installation)
- [Environment Configuration](#environment-configuration)
- [Database Migrations](#database-migrations)
- [Running the Application](#running-the-application)
- [Testing](#testing)
- [Demo and Evaluator Access](#demo-and-evaluator-access)
- [Feature and Verification Status](#feature-and-verification-status)
- [Known Limitations](#known-limitations)
- [Documentation](#documentation)
- [AI Usage Disclosure](#ai-usage-disclosure)
- [Security Considerations](#security-considerations)

---

## Project Overview

Traditional food delivery workflows require multiple independent components to coordinate:

1. Customers place orders.
2. Restaurants process and prepare orders.
3. Riders become available for delivery.
4. The system identifies nearby eligible riders.
5. Delivery offers are created and accepted.
6. Customers receive delivery tracking updates.

Tomato Live implements these backend workflows through a role-based API and an asynchronous dispatch system.

The architecture separates responsibilities between:

- **PostgreSQL:** Durable application state and transactional operations.
- **Redis:** Frequently updated rider location and proximity discovery.
- **FastAPI:** Authentication, business APIs, authorization, and request handling.
- **Dispatch Worker:** Asynchronous job processing and rider offer coordination.

The backend is API-first. A separate frontend is not required to interact with the system.

## Key Features

### Authentication and Authorization
- JWT-based authentication.
- Customer, restaurant, and rider roles.
- Argon2id password hashing.
- Role-based authorization and ownership validation.

### Order Management
- Customer order creation.
- Customer-scoped idempotency keys.
- Explicit order lifecycle transitions.
- Persistent order status history.
- Transactional dispatch job creation.

### Intelligent Rider Dispatch
- Redis GEO-based nearby rider discovery.
- Timestamp-based location freshness validation.
- PostgreSQL-backed rider availability and capacity checks.
- Sequential rider offers.
- Offer expiration and retry handling.
- Transactional rider acceptance and assignment.

### Live Delivery Tracking
- Redis-backed rider location updates.
- Customer-authorized tracking snapshots.
- Server-Sent Events (SSE) for tracking updates.

### Payment Webhooks
- HMAC-SHA256 signature verification.
- Webhook event idempotency.
- Replay protection.
- Durable webhook event records.

### Customer Support
- Order-scoped support context.
- Deterministic fallback responses.
- Optional AI provider integration.

### Evaluator Support
- Optional evaluator actor seeding endpoint.
- Configurable evaluator hooks.
- API-first testing without a dedicated frontend.

---

## Technology Stack

| Technology | Responsibility |
|---|---|
| Python 3.13 | Backend programming language |
| FastAPI | REST API framework |
| PostgreSQL | Persistent relational database |
| SQLAlchemy | ORM and database operations |
| Alembic | Database schema migrations |
| Redis 6.2+ | GEO location indexing and freshness |
| Pydantic | Validation and configuration |
| JWT | Authentication |
| Argon2id | Password hashing |
| Docker | Application containerization |
| Render | Application deployment |
| Neon | Managed PostgreSQL |
| Upstash | Managed Redis |
| Pytest | Automated testing |
| HTTPX | HTTP/API testing |

---

## System Architecture

```mermaid
flowchart TB
    Client["Customer / Restaurant / Rider / Evaluator"]

    subgraph Application["Tomato Live Application"]
        API["FastAPI Application"]
        Worker["Dispatch Worker"]
    end

    DB[("PostgreSQL")]
    Redis[("Redis GEO")]

    Client -->|"HTTPS / REST"| API

    API -->|"Persistent state"| DB
    API -->|"Rider location updates"| Redis

    Worker -->|"Claim jobs / create offers"| DB
    Worker -->|"Nearby rider discovery"| Redis

    API -->|"Tracking snapshot / SSE"| Client
```

PostgreSQL is the durable source of truth for orders, rider assignments, offers, and dispatch jobs. Redis provides fast location lookup and freshness information.

For the detailed design, see [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Order Dispatch Workflow

```mermaid
flowchart TD
    A["Customer creates order"] --> B["Restaurant processes order"]
    B --> C["Order becomes READY_FOR_PICKUP"]
    C --> D["Transactional dispatch job created"]
    D --> E["Worker claims due job"]
    E --> F["Find nearby fresh riders"]
    F --> G{"Eligible rider found?"}

    G -->|"No"| H["Schedule retry"]
    H --> E

    G -->|"Yes"| I["Create rider offer"]
    I --> J{"Rider responds?"}

    J -->|"Accepts"| K["Validate and assign rider"]
    J -->|"Expires / rejects"| L["Try next eligible rider"]

    L --> E
    K --> M["Delivery tracking"]
```

The dispatch worker uses PostgreSQL job locking and Redis proximity lookup to coordinate rider assignment.

**Important:** The dispatch implementation and automated tests exist, but the latest production dispatch demonstration did not successfully produce a rider offer. End-to-end production dispatch remains unverified.

---

## Core API Endpoints

All API routes are under `/api` unless otherwise specified.

| Method | Endpoint | Description |
|---|---|---|
| POST | `/api/auth/register` | Register an actor |
| POST | `/api/auth/login` | Authenticate and obtain JWT |
| POST | `/api/orders` | Create an order |
| GET | `/api/orders/{order_id}` | Retrieve an owned order |
| POST | `/api/orders/{order_id}/status` | Update order lifecycle |
| POST | `/api/riders/{rider_id}/location` | Publish rider location |
| GET | `/api/riders/{rider_id}/offers` | Retrieve rider offers |
| POST | `/api/riders/{rider_id}/offers/{offer_id}/accept` | Accept an offer |
| GET | `/api/orders/{order_id}/track` | Retrieve tracking snapshot |
| GET | `/api/orders/{order_id}/track/stream` | Subscribe to tracking updates |
| POST | `/api/payments/webhook` | Process payment webhook |
| POST | `/api/support/ask` | Ask about an owned order |
| POST | `/api/eval/actors` | Seed evaluator actors when enabled |

Refer to the live [Swagger UI](https://tomato-live-ylpm.onrender.com/docs) for exact request and response schemas.

Authentication uses:

`Authorization: Bearer <token>`

Role and resource ownership checks are enforced by the API.

---

## Project Structure

```text
tomato-live/
│
├── app/
│   ├── core/
│   │   ├── config.py
│   │   └── security.py
│   │
│   ├── modules/
│   │   ├── auth/
│   │   ├── orders/
│   │   ├── restaurants/
│   │   ├── riders/
│   │   ├── dispatch/
│   │   ├── tracking/
│   │   ├── payments/
│   │   ├── support/
│   │   └── eval/
│   │
│   └── main.py
│
├── alembic/
│   └── versions/
│
├── docs/
│   ├── architecture/
│   │   ├── dispatch-worker.md
│   │   ├── live-tracking.md
│   │   └── evaluator-compatibility.md
│   ├── security/
│   └── threat-model/
│
├── tests/
│   ├── unit/
│   ├── integration/
│   └── ...
│
├── Dockerfile
├── render.yaml
├── start.sh
├── requirements.txt
├── alembic.ini
├── .env.example
├── README.md
└── ARCHITECTURE.md
```

This is a conceptual overview of the repository structure; individual modules may contain additional files.

---

## Local Installation

### Prerequisites

- Python 3.12+ (Python 3.13 recommended).
- PostgreSQL.
- Redis 6.2+ with GEOSEARCH support.
- Git.

### 1. Clone the repository

```powershell
git clone https://github.com/akashchandravanshi/tomato-live.git
cd tomato-live
```

### 2. Create a virtual environment

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 3. Install dependencies

```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 4. Configure environment variables

```powershell
Copy-Item .env.example .env
```

Update `.env` with your local database and Redis configuration.

See [Environment Configuration](#environment-configuration).

---

## Environment Configuration

The application uses environment-based configuration.

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection URL |
| `REDIS_URL` | Redis connection URL |
| `JWT_SECRET_KEY` | JWT signing secret |
| `PAYMENT_WEBHOOK_SECRET` | Payment webhook HMAC secret |
| `EVAL_HOOKS_ENABLED` | Enables evaluator actor seeding |

Example configuration formats:

```env
DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST:5432/DBNAME
REDIS_URL=redis://localhost:6379/0
JWT_SECRET_KEY=replace_with_a_secure_random_secret
PAYMENT_WEBHOOK_SECRET=replace_with_webhook_secret
EVAL_HOOKS_ENABLED=false
```

Use TLS-enabled URLs when required by managed database and Redis providers.

Generate a secure JWT secret:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Never commit `.env`, credentials, access tokens, or production secrets.

The `.env.example` file contains placeholders and should never contain actual production credentials.

---

## Database Migrations

Tomato Live uses Alembic for database schema management.

For a new database:

```powershell
python -m alembic upgrade head
```

To inspect the current revision:

```powershell
python -m alembic current
```

For production deployments, apply migrations as a controlled one-off release step using the same database configuration as the application.

Do not run migrations concurrently from multiple application replicas.

---

## Running the Application

The API and dispatch worker are separate processes during local development.

### Terminal 1 — Start FastAPI

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### Terminal 2 — Start Dispatch Worker

```powershell
python -m app.modules.dispatch.worker
```

Both processes require compatible PostgreSQL and Redis configuration.

The worker is essential for asynchronous dispatch processing. Without it, dispatch jobs may remain pending without generating rider offers.

### Local endpoints

| Endpoint | URL |
|---|---|
| API root | http://localhost:8000/ |
| Swagger UI | http://localhost:8000/docs |
| OpenAPI JSON | http://localhost:8000/openapi.json |
| Database health | http://localhost:8000/health/db |

---

## Testing

Run the test suite:

```powershell
pytest -q tests/
```

For PostgreSQL integration tests, configure a dedicated disposable test database:

```powershell
$env:TOMATO_TEST_DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@HOST:5432/tomato_test"
pytest -q tests/integration/
```

Never point integration tests at production databases.

### Latest recorded automated test result

| Result | Count |
|---|---:|
| Passed | 567 |
| Skipped | 7 |
| Failed | 0 |

**Verification context:** These are the latest recorded local test results, not a claim that every production integration has been verified. Unit tests using mocked Redis do not establish the behavior of the managed production Redis service.

---

## Demo and Evaluator Access

There are no shared demo credentials committed to this repository.

For a local smoke test:

1. Start PostgreSQL and Redis.
2. Run database migrations.
3. Start the API.
4. Register a customer using `POST /api/auth/register`.
5. Authenticate using `POST /api/auth/login`.
6. Use the returned JWT for authorized API requests.

Registration assigns the CUSTOMER role. It does not allow a caller to grant themselves restaurant or rider privileges.

### Evaluator actor seeding

The optional endpoint:

`POST /api/eval/actors`

is available only when `EVAL_HOOKS_ENABLED=true` in the intended evaluator deployment.

Example request:

```json
{
  "riders": 1,
  "restaurants": 1,
  "customers": 1,
  "near": {
    "lat": 12.9716,
    "lng": 77.5946
  },
  "rider_capacity": 2
}
```

The endpoint creates persistent test actors and returns their identifiers and authentication tokens.

Treat returned tokens as credentials. Do not publish them.

Actor seeding does not currently provide automatic cleanup. Keep evaluator hooks disabled outside the intended evaluation environment.

---

## Feature and Verification Status

| Feature | Implementation | Verification |
|---|---|---|
| Authentication | JWT and Argon2id | Automated tests |
| Role authorization | Customer, restaurant, rider | Automated tests |
| Order creation | Idempotency and ownership checks | Automated tests |
| Order lifecycle | State transitions and history | Automated tests |
| Transactional outbox | PostgreSQL dispatch jobs | Automated tests |
| Rider discovery | Redis GEO | Unit tests with fakes |
| Rider availability | PostgreSQL eligibility checks | Automated tests |
| Sequential offers | Expiry and retry logic | Automated tests |
| Rider acceptance | Transactional assignment and capacity handling | Automated tests |
| Live tracking | Redis and SSE | Automated tests |
| Payment webhook | HMAC verification and event idempotency | Automated tests |
| Customer support | Deterministic fallback and optional AI | Automated tests |
| Evaluator endpoint | Configurable actor seeding | API availability checked |

### Production verification

The following were verified during the latest recorded deployment checks:

- Production API returned HTTP 200.
- Database health endpoint returned HTTP 200.
- OpenAPI specification was accessible.
- Swagger documentation was accessible.
- Production database migrations reached Alembic head.
- A rider location update returned HTTP 200.

**Production dispatch limitation:** The latest recorded investigation observed a READY_FOR_PICKUP order whose dispatch job exhausted retries without producing an offer. Stale or missing Redis location was considered a plausible explanation but was not confirmed. End-to-end production rider discovery, offer creation, and acceptance must therefore be treated as unverified.

---

## Known Limitations

- ETA currently uses an approximate straight-line estimate and fixed speed assumption.
- Road routing, traffic conditions, and customer destination coordinates are not implemented.
- Rider online status is inferred from location freshness.
- Redis GEO stale-member pruning is not yet implemented as a periodic maintenance process.
- Dispatch jobs reaching terminal states do not currently have a dedicated operator requeue endpoint.
- Managed PostgreSQL concurrency and Redis behavior require production-specific verification.
- Render Free may spin down when inactive, pausing the API and dispatch worker.
- Cold starts can delay API requests and background dispatch processing.

These limitations are documented rather than hidden.

---

## Documentation

| Document | Description |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Overall architecture, data model and design decisions |
| [Dispatch Worker Design](docs/architecture/dispatch-worker.md) | Background dispatch processing |
| [Live Tracking Design](docs/architecture/live-tracking.md) | Redis GEO and SSE tracking |
| [Evaluator Compatibility](docs/architecture/evaluator-compatibility.md) | Evaluator-facing contracts |
| `docs/security/` | Security documentation |
| `docs/threat-model/` | Threat modeling documentation |

---

## AI Usage Disclosure

AI tools were used as development assistance during the project.

| Tool | Usage |
|---|---|
| ChatGPT | Technical discussion, architecture reasoning, debugging assistance and documentation |
| OpenAI Codex | Code review assistance, implementation support, test-related work and production investigation |

AI assistance does not replace source-code review, testing, or engineering responsibility. Implementation decisions and final verification remain subject to human review.

The optional AI provider integration in the customer support module is separate from the AI tools used during development.

---

## Security Considerations

- Passwords are hashed using Argon2id.
- JWT authentication protects authorized operations.
- Role and resource ownership checks are enforced.
- Payment webhooks use HMAC-SHA256 verification.
- Webhook event idempotency helps prevent duplicate processing.
- Database transactions protect critical order and rider assignment operations.
- Production secrets are supplied through environment variables.
- Evaluator hooks are configurable and should remain disabled outside the intended evaluation environment.

Never commit real credentials, tokens, `.env` files, or private database connection strings.

---

## Project Status

Tomato Live is a deployed, API-first backend with automated test coverage and documented architecture.

The next engineering priorities are:

1. Complete production rider-dispatch validation.
2. Improve production observability and worker diagnostics.
3. Improve ETA accuracy through road-routing integration.
4. Strengthen operational recovery for exhausted dispatch jobs.
5. Improve continuous availability and background worker reliability.

**Built with Python, FastAPI, PostgreSQL and Redis.**
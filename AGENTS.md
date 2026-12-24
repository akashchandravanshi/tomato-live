# AGENTS.md — Tomato Live

## 1. Project Identity

**Project:** Tomato Live
**Purpose:** Order Dispatch and Live Tracking Backend
**Competition:** AccioJob India AI Open — Backend Engineer Track

Tomato Live is a food-delivery backend designed to dispatch orders to nearby available riders, prevent conflicting assignments, and provide customers with live delivery tracking and updated ETAs.

### Main scenario

The system is designed for approximately 50,000 orders per day in one city.

When an order is ready:
- Find a suitable nearby available rider.
- Assign the rider within seconds.
- Prevent duplicate order assignments.
- Prevent riders from exceeding their delivery capacity.
- Provide live location updates and ETA information to customers.

---

## 2. Competition Requirements

The implementation must address these modules:

| Module | Requirement | Weight |
|---|---|---:|
| M1 | Authentication, roles and validation | 10 |
| M2 | Order state machine and idempotency | 15 |
| M3 | Rider location storage | 10 |
| M4 | Concurrent rider dispatch | 20 |
| M5 | Live tracking and ETA | 15 |
| M6 | Payment webhook security | 10 |
| M7 | AI customer support | 10 |
| Engineering | Tests, deployment and documentation | 10 |

Potential bonus features:
- Dispatch batching.
- Surge-aware rider assignment.

### Required API endpoints

- POST `/api/orders`
- POST `/api/orders/{id}/status`
- POST `/api/riders/{id}/location`
- POST `/api/riders/{id}/offers/{offerId}/accept`
- GET `/api/orders/{id}`
- GET `/api/orders/{id}/track`
- GET `/api/riders/{id}/offers`
- POST `/api/payments/webhook`
- POST `/api/support/ask`
- POST `/api/eval/actors`

API documentation must be available at `/docs`.

Live tracking should use SSE or WebSockets.

Authentication should use JWT and role-based access control.

Payment webhooks must use HMAC-SHA256 verification.

Evaluation test hooks must be controlled through an environment flag.

---

## 3. Technology Stack

### Selected stack

- Language: Python 3.13
- Backend: FastAPI
- ORM: SQLAlchemy
- Database: PostgreSQL
- PostgreSQL driver: Psycopg
- Fast coordination and location services: Redis
- Validation: Pydantic
- Authentication: JWT
- API testing: Pytest and HTTPX
- Containerisation: Docker
- Version control: Git and GitHub

### Current environment

- Operating system: Windows
- IDE: Visual Studio Code
- Project directory: `D:\PROJECTS\Tomato-Live`
- Virtual environment: `.venv`
- Python version: 3.13.17
- FastAPI is installed and running.
- Redis Python client is installed.
- SQLAlchemy is installed.
- Psycopg currently has a Windows DLL loading issue caused by an Application Control policy.

Do not weaken Windows security to work around the Psycopg issue. Investigate a compatible solution, including WSL2 if appropriate.

PostgreSQL and Redis server installations/configurations are not yet confirmed.

---

## 4. Architecture Principles

Build a modular backend.

Keep responsibilities separated:

1. API layer — receives and validates requests.
2. Authentication layer — verifies identity and permissions.
3. Order module — manages order creation and state transitions.
4. Rider module — manages rider availability, capacity and location.
5. Dispatch module — finds and assigns suitable riders.
6. Tracking module — provides location updates and ETA.
7. Payment module — verifies payment webhooks.
8. Support module — handles AI-assisted customer support.
9. Database layer — manages persistent data and transactions.

Use PostgreSQL as the authoritative source of truth.

Use Redis for suitable high-speed operations such as location lookup, caching and coordination.

Keep dispatch logic separate from HTTP request handling. A worker-based architecture may be used where appropriate.

Do not introduce unnecessary microservices. A modular monolith is acceptable.

---

## 5. Critical Engineering Requirements

### Concurrency and dispatch

This is one of the highest-priority parts of the project.

The system must prevent:
- One order being assigned to multiple riders.
- One rider exceeding their delivery capacity.
- Two concurrent requests successfully claiming the same assignment.
- Stale offers being accepted.
- A timed-out or expired offer being accepted incorrectly.

Use appropriate database transactions, constraints, locking or atomic operations.

Do not rely solely on checking availability in application code before assignment. Concurrent requests must be handled safely.

### Idempotency

Repeated requests with the same idempotency key must not create duplicate operations.

### Order state machine

Define valid order transitions explicitly.

Reject invalid transitions rather than allowing arbitrary status updates.

### Security

- Validate all input.
- Enforce role permissions.
- Protect payment webhook endpoints using HMAC-SHA256.
- Never commit credentials or secrets.
- Use environment variables for sensitive configuration.
- Avoid exposing internal errors or sensitive information.

### Tracking

- Handle frequent rider location updates efficiently.
- Provide customer-facing tracking.
- Design ETA calculations so they can be improved independently.

---

## 6. Coding Rules for Codex

You are the coding agent for Tomato Live.

Follow these instructions:

1. Inspect the existing code before modifying it.
2. Understand the existing architecture before introducing new files.
3. Do not overwrite working code without explaining why.
4. Keep modules small and responsibilities clear.
5. Use type hints and meaningful names.
6. Validate request and response schemas.
7. Handle errors explicitly.
8. Write tests for important business logic.
9. Prefer maintainable solutions over unnecessary complexity.
10. Never claim a feature is complete without verifying it.
11. Run relevant tests after modifications.
12. Report files created, changed and deleted.
13. Explain important architectural decisions.
14. Identify assumptions and unresolved issues.
15. Do not install additional dependencies without explaining their purpose.

### Permission and execution rules

- Inspect files before making changes.
- Ask before destructive operations.
- Do not delete project data or overwrite unrelated files.
- Do not expose secrets.
- Do not weaken operating-system security settings.
- Do not commit or push to GitHub without explicit approval.

---

## 7. Learning and Collaboration Workflow

The developer is an engineering student who wants to understand backend engineering, not merely generate code.

Use this workflow for substantial features:

1. Explain the concept.
2. Explain the problem being solved.
3. Present the design and algorithm.
4. Implement the feature.
5. Explain important code sections.
6. Run tests.
7. Review failures and debug.
8. Explain trade-offs and limitations.

Avoid dumping huge amounts of unexplained code.

For small mechanical changes, implementation can be direct, but explain what changed.

The developer may ask ChatGPT to review architecture, explain concepts, challenge design decisions and review Codex-generated code.

Do not assume that ChatGPT and Codex share conversation history. Treat this file and the current repository as the primary project context.

---

## 8. Current Project Status

Completed:
- Python 3.13 environment installed.
- VS Code configured.
- Python and Docker extensions installed.
- Virtual environment created and activated.
- Backend dependencies installed.
- FastAPI application created in `app/main.py`.
- Local Uvicorn server successfully started.
- `/` endpoint tested.
- `/docs` endpoint tested.

Current initial application:

- FastAPI instance created.
- Project title and description configured.
- Basic health/root endpoint implemented.

Not yet completed:
- Database configuration.
- Redis server configuration.
- Authentication and RBAC.
- Database models and migrations.
- Order lifecycle.
- Rider management.
- Dispatch engine.
- Live tracking.
- Payment webhook verification.
- AI support.
- Automated tests.
- Deployment.

---

## 9. Immediate Next Steps

Before implementing business logic:

1. Inspect the existing workspace.
2. Confirm the contents of `app/main.py`.
3. Establish the backend directory structure.
4. Set up configuration management.
5. Resolve PostgreSQL connectivity.
6. Configure Redis.
7. Establish database models and migrations.

Do not implement all modules at once.

Build and test each module incrementally.

---

## 10. Definition of Done

A feature is not complete merely because code has been written.

A feature is complete when:
- Its expected behaviour is implemented.
- Relevant input validation exists.
- Failure cases are handled.
- Tests pass.
- Security and concurrency implications are considered.
- The developer can explain how it works.

**Overall objective:** Deliver a reliable, secure, demonstrable backend that satisfies the AccioJob evaluation requirements while giving the developer a genuine understanding of the engineering behind it.


---

## 11. Security Engineering Requirements

Tomato Live must demonstrate practical cybersecurity engineering alongside its AccioJob requirements. These requirements supplement the competition modules and must not replace or weaken them.

### Authentication security

- Store passwords only as hashes produced by a secure, purpose-built password hashing algorithm and library, with suitable parameters.
- Validate JWT signatures and allowed algorithms, issuer and audience where configured, and all required claims.
- Enforce token expiration and reject expired or otherwise invalid tokens.
- Enforce role-based access control (RBAC) on protected operations.

### Authorization security

- Enforce both function-level permissions and object-level permissions for every protected operation.
- Verify that the authenticated principal is allowed to access or change the specific order, rider, offer, or other object identified by a request.
- Prevent broken object-level authorization (BOLA), insecure direct object references (IDOR), and privilege escalation. Never treat possession of an object ID as authorization.

### API abuse protection

- Apply rate limits to sensitive and abuse-prone endpoints, with limits appropriate to the operation and actor.
- Validate request payloads, types, bounds, and allowed values at the API boundary.
- Set and enforce request-size limits so oversized bodies are rejected safely.

### Concurrency security

- Make rider assignment and offer acceptance atomic, with transaction safety and database-enforced safeguards appropriate to the design.
- Protect capacity and assignment invariants under concurrent requests; do not rely on an application-level availability check alone.
- Include race-condition tests that exercise concurrent assignment and acceptance attempts.

### Payment security

- Verify payment webhook signatures using HMAC-SHA256 with constant-time comparison.
- Validate the signed event timestamp against a documented tolerance.
- Prevent replay of previously accepted events, using a durable idempotency or replay-protection strategy.
- Never log secrets, full payment credentials, or sensitive payment payload data.

### Database security

- Use parameterized queries or safe ORM query construction; never interpolate untrusted values into SQL.
- Use a least-privilege database account for the application and separate elevated access used for migrations or administration where appropriate.
- Return safe, non-sensitive errors to clients. Keep internal diagnostics out of API responses and do not expose credentials, SQL details, stack traces, or sensitive records.

### Security observability

- Emit structured audit logs for sensitive operations, including authentication and authorization failures, role or access changes, order and rider assignment changes, and payment webhook decisions.
- Record enough actor, action, target, outcome, and correlation context to support investigation, subject to data minimization.
- Never log passwords, access tokens, signing secrets, or sensitive payment data. Sanitize untrusted log fields to prevent log injection.

---

## 12. Security Testing and Threat-Model Documentation

Maintain dedicated security test coverage and threat-model documentation as part of the project engineering work. Add these artifacts incrementally with the relevant features and keep them aligned with the implementation.

### Automated security tests

Use the existing Pytest and HTTPX stack to verify at least:

- Unauthorized requests are rejected and protected objects cannot be accessed across users or roles (BOLA/IDOR).
- Lower-privilege actors cannot perform privileged operations or escalate their access.
- Replayed, stale, incorrectly signed, or timestamp-invalid payment webhooks are rejected; valid deliveries remain safely idempotent.
- Malformed and oversized requests are rejected without leaking internal details or causing unsafe behavior.
- Concurrent rider assignment and offer acceptance preserve order uniqueness, rider capacity, and offer-expiration invariants.
- Rate limits and relevant authentication, authorization, and validation failure paths behave as configured.

Tests must check both rejection behavior and that rejected attempts do not cause unauthorized state changes. Concurrency tests should use independent requests or transactions so they exercise real race conditions rather than sequential calls.

### Threat-model documentation

Create and maintain dedicated security documentation that records:

- System boundaries, assets, actor roles, trust boundaries, and sensitive data flows.
- The threat-modeling method and assumptions used.
- Threats and abuse cases for authentication, object and function authorization, order dispatch concurrency, tracking, payment webhooks, database access, and support/evaluation endpoints.
- Mitigations, relevant tests, residual risks, and ownership or follow-up items for each significant threat.

Update the threat model when architecture, endpoints, data flows, or security controls change. Treat the threat model and security test results as part of review and the Definition of Done for security-sensitive features.

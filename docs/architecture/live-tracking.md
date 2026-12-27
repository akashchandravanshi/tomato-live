# Live tracking and ETA

## Redis configuration

Tracking reads `REDIS_URL` through the existing application settings. The
variable is already listed in `.env.example`; provide a Redis Protocol URL in
the environment or local `.env` file. A managed Redis URL should use TLS when
the provider requires it, for example:

```text
REDIS_URL=rediss://default:REPLACE_WITH_PROVIDER_TOKEN@redis.example.test:6379
```

Do not commit a real provider URL or token. The Redis client is created lazily
and uses connection and socket timeouts. Location writes update the shared
`tomato-live:riders:geo` GEO index and the separate
`tomato-live:riders:last-seen` sorted set in one Redis transaction. Tracking
returns locations no older than five minutes; dispatch applies a stricter
60-second freshness cutoff. Redis errors return a service-unavailable
response; the API does not claim a location was stored when Redis is
unavailable.

## Endpoints

### Rider location update

```http
POST /api/riders/42/location
Authorization: Bearer <rider-access-token>
Content-Type: application/json

{"latitude": 12.9716, "longitude": 77.5946}
```

Only an authenticated RIDER can call this endpoint. The URL rider ID must map
to the authenticated user's `riders.user_id`. Coordinates are checked against
latitude and longitude bounds; the server adds a UTC timestamp.

### Customer tracking snapshot

```http
GET /api/orders/314/track
Authorization: Bearer <customer-access-token>
```

Only the customer who owns the order can read it. A response includes order
status and either the latest assigned-rider location or
`location_available: false` with a null location and ETA.

### Server-Sent Events

```http
GET /api/orders/314/track/stream
Authorization: Bearer <customer-access-token>
Accept: text/event-stream
```

The stream emits an initial tracking event, then polls Redis asynchronously
every two seconds for location changes. It emits keep-alive comments when the
location is unchanged. Redis failure after streaming starts emits a generic
`error` event and closes the stream. A customer must own the order; the rider
ID used for Redis lookup comes only from that order's assigned rider.

## ETA limits

The ETA is a rough straight-line estimate from the latest rider coordinates to
the restaurant coordinates, using a fixed assumed speed of 25 km/h. It is
rounded up to whole minutes. Road routing, traffic, and customer destination
coordinates are not available in the current models, so this is an ETA to the
restaurant, not a delivery-destination prediction.

## Verification limits

Unit tests use a fake Redis client. They verify request validation, ownership,
response behavior, ETA math, and Redis error handling; they do not verify a
real Redis or managed Upstash deployment.

# Architecture

## Diagram

```mermaid
flowchart LR
  C[Customer] -->|REST| API
  R[Restaurant] -->|REST| API
  D[Rider] -->|pings, offers, accept| API
  P[Payment provider] -->|signed webhook| API
  API --> PG[(PostgreSQL)]
  API -->|GEO, last seen, queue, pub/sub| RD[(Redis)]
  RD -->|dispatch queue| W[Dispatch worker]
  W --> PG
  RD -->|order events| S[SSE gateway]
  S --> C
```

One deployable. The worker and SSE gateway run as background tasks in the API process.

## Data model

```mermaid
erDiagram
  tl_users ||--o| tl_riders : is
  tl_users ||--o{ tl_orders : places
  tl_orders ||--o{ tl_offers : has
  tl_orders ||--o{ tl_payment_events : paid_by
  tl_riders {string id int capacity int active_count}
  tl_orders {string id string status float total string rider_id string idem_key bool paid}
  tl_offers {string id string order_id string rider_id string status datetime expires_at}
  tl_payment_events {string id string order_id}
```

Constraints: unique `(customer_id, idem_key)`, one pending offer per order, `0 <= active_count <= capacity`, unique payment event id.

## Order flow

PLACED, then ACCEPTED (needs payment), READY, PICKED_UP, DELIVERED. CANCELLED depends on role.
On READY the order id is queued in Redis. The worker offers it to a nearby online rider with free capacity for 30 seconds.

## Trade-offs

| Choice | Why | Cost |
|---|---|---|
| PostgreSQL row locks for assignment | One source of truth, simple to reason about | Write throughput limited by one database |
| Locations only in Redis | Cheap high-frequency writes | No location history |
| Redis list as queue plus a database sweep | Lost jobs are recovered | Up to about a second of extra delay |
| Worker inside the API process | One free service | API and dispatch share CPU |
| `create_all` on startup | Quick setup | No schema migrations |
| Haversine ETA | No map service needed | Ignores roads and traffic |

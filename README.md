# Tomato Live

Order dispatch and live tracking backend: FastAPI, PostgreSQL, Redis. API docs at `/docs`.

## Run

```
docker compose up --build
```

Or set `DATABASE_URL` and `REDIS_URL` in `.env`, then `pip install -e .` and `uvicorn app.main:app`.
Tables are created on startup. The dispatch worker runs inside the API process (`RUN_WORKER=true`), outside HTTP requests, and can also run alone with `python -m app.worker`.

## Live

https://tomato-live-odcn.onrender.com/docs (free hosting: the first request after idle can take a minute)

## Test logins

Password for all: `TomatoDemo123`. Use `POST /api/auth/login`, then paste the token into Authorize in `/docs`.

| Role | Email |
|---|---|
| customer | customer@demo.tomato |
| restaurant | restaurant@demo.tomato |
| rider | rider@demo.tomato |
| admin | admin@demo.tomato |

## Environment

See `.env.example`.

## Feature status

| Feature | Status |
|---|---|
| Auth, orders, state machine, idempotency, payments | Done, covered by tests |
| Dispatch, offer expiry, capacity | Done, covered by tests and a local 300-order, 100-rider run |
| SSE tracking and ETA | Done, tested locally; ETA is a straight-line estimate |
| AI support | Template path tested; LLM tool-call path needs `OPENAI_API_KEY` and is untested |
| Batching, surge radius, rate limiting | Implemented, no dedicated tests |

## AI usage log

| Tool | Used for |
|---|---|
| Kiro | Initial task plan and project scaffold (later replaced) |
| Claude | Design, application code, tests, simulator, documentation, deployment configuration and setup help |

## API

| Route | Who |
|---|---|
| POST /api/auth/register, /api/auth/login | anyone |
| POST /api/orders (Idempotency-Key header) | customer |
| GET /api/orders, /api/orders/:id | owner, admin |
| POST /api/orders/:id/status `{"status"}` | by role |
| GET /api/orders/:id/track (SSE; Bearer header or `?token=`) | owner, admin |
| POST /api/riders/:id/location `{"lat","lng"}` | rider |
| GET /api/riders/:id/offers, POST .../offers/:offerId/accept | rider |
| POST /api/payments/webhook | signed provider |
| POST /api/support/ask | customer |
| GET /api/support/delays | admin |
| POST /api/eval/actors | when ENABLE_EVAL=true |

Order body: `{"restaurant_id", "items":[{"name","price","qty"}], "delivery":{"lat","lng"}}`.

## Design

- **No double assignment:** accept locks the order row and the offer row, checks expiry against database time, and takes capacity with `UPDATE ... WHERE active_count < capacity`. A partial unique index allows one pending offer per order, and a check constraint bounds rider load.
- **Late accept:** returns 409 `OFFER_EXPIRED`. The sweeper expires the offer and offers the order to another rider. A rider is retried on the same order after about two minutes.
- **Location writes:** each ping updates only Redis (GEO set, last-seen sorted set, live ETA). Riders silent for 60 s are excluded and removed. To scale further, shard the keys by city zone and add API instances.
- **Lost jobs:** the sweeper re-reads unassigned READY orders from PostgreSQL every second.
- **Bonus:** batching (same restaurant, drop-offs within 2 km), surge-aware radius, rate limiting.
- **AI support:** status comes only from a tool that reads the caller's own order. Delay reasons are rule based. Without `OPENAI_API_KEY` a template answer is used.

## Assumptions

There is no menu service, so item prices come from the request. Missing delivery coordinates default to a point near the restaurant.

## Test

Set `TEST_DATABASE_URL` and `TEST_REDIS_URL`, then `pytest`.
Load test: `python scripts/simulate.py --url http://localhost:8000 --orders 300 --seconds 120`

import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

DB = os.getenv("TEST_DATABASE_URL")
REDIS = os.getenv("TEST_REDIS_URL")
URL = "http://127.0.0.1:8765"
SECRET = "whsec_aiopen_r2_test"
pytestmark = pytest.mark.skipif(not (DB and REDIS), reason="Set TEST_DATABASE_URL and TEST_REDIS_URL")


@pytest.fixture(scope="module")
def api():
    env = os.environ | {
        "DATABASE_URL": DB, "REDIS_URL": REDIS, "ENABLE_EVAL": "true", "OFFER_TTL_SECONDS": "3",
        "PAYMENT_WEBHOOK_SECRET": SECRET, "OPENAI_API_KEY": "",
    }
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", "8765", "--log-level", "warning"], env=env)
    with httpx.Client(base_url=URL, timeout=30) as client:
        for _ in range(100):
            try:
                if client.get("/health").status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.3)
        yield client
    server.terminate()
    server.wait(10)


def auth(actor):
    return {"Authorization": f"Bearer {actor['token']}"}


def actors(api, riders=1, capacity=2):
    near = {"lat": 10 + uuid.uuid4().int % 40, "lng": 10 + uuid.uuid4().int % 100}
    body = {"riders": riders, "restaurants": 1, "customers": 1, "near": near, "rider_capacity": capacity}
    return api.post("/api/eval/actors", json=body).json()


def create(api, a, key=None, price=100):
    body = {"restaurant_id": a["restaurants"][0]["id"], "items": [{"name": "x", "price": price}]}
    return api.post("/api/orders", json=body, headers=auth(a["customers"][0]) | {"Idempotency-Key": key or uuid.uuid4().hex})


def pay(api, order, event=None, amount=None, secret=SECRET, age=0):
    raw = json.dumps({"id": event or uuid.uuid4().hex, "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": amount or order["total"]}})
    t = int(time.time()) - age
    sig = hmac.new(secret.encode(), f"{t}.{raw}".encode(), hashlib.sha256).hexdigest()
    return api.post("/api/payments/webhook", content=raw, headers={"X-Signature": f"t={t},v1={sig}"})


def move(api, a, order_id, status, actor):
    return api.post(f"/api/orders/{order_id}/status", json={"status": status}, headers=auth(actor))


def ready(api, a):
    order = create(api, a).json()
    pay(api, order)
    for status in ("ACCEPTED", "READY"):
        assert move(api, a, order["id"], status, a["restaurants"][0]).status_code == 200
    return order


def wait_offers(api, rider, count=1, seconds=10):
    end = time.time() + seconds
    while True:
        found = api.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider)).json()["offers"]
        if len(found) >= count or time.time() > end:
            return found
        time.sleep(0.2)


def accept(api, rider, offer):
    return api.post(f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept", headers=auth(rider))


def test_idempotency_under_concurrency(api):
    a = actors(api)
    key = uuid.uuid4().hex
    with ThreadPoolExecutor(10) as pool:
        results = list(pool.map(lambda _: create(api, a, key), range(10)))
    assert sorted(r.status_code for r in results) == [200] * 9 + [201]
    assert len({r.json()["id"] for r in results}) == 1
    assert create(api, a, key, price=5).status_code == 409


def test_payment_and_transitions(api):
    a = actors(api)
    order = create(api, a).json()
    restaurant = a["restaurants"][0]
    assert move(api, a, order["id"], "ACCEPTED", restaurant).json()["error"]["code"] == "PAYMENT_REQUIRED"
    assert pay(api, order, secret="forged").status_code == 401
    assert pay(api, order, age=1000).status_code == 401
    assert pay(api, order, amount=1).status_code == 422
    assert pay(api, order, event="e-" + order["id"]).json()["status"] == "processed"
    assert pay(api, order, event="e-" + order["id"]).json()["status"] == "duplicate"
    assert move(api, a, order["id"], "READY", restaurant).status_code == 409
    assert move(api, a, order["id"], "ACCEPTED", a["customers"][0]).status_code == 403
    assert move(api, a, order["id"], "ACCEPTED", restaurant).status_code == 200
    assert move(api, a, order["id"], "CANCELLED", a["customers"][0]).status_code == 200
    assert move(api, a, order["id"], "READY", restaurant).status_code == 409


def test_parallel_accept_gives_one_assignment(api):
    a = actors(api)
    rider = a["riders"][0]
    ready(api, a)
    offer = wait_offers(api, rider)[0]
    with ThreadPoolExecutor(10) as pool:
        codes = [r.status_code for r in pool.map(lambda _: accept(api, rider, offer), range(10))]
    assert set(codes) == {200}
    second = ready(api, a)
    accept(api, rider, wait_offers(api, rider)[0])
    ready(api, a)
    assert wait_offers(api, rider, seconds=3) == []
    assert move(api, a, second["id"], "PICKED_UP", rider).status_code == 200
    assert move(api, a, second["id"], "DELIVERED", rider).status_code == 200
    assert len(wait_offers(api, rider)) == 1


def test_late_accept_moves_to_next_rider(api):
    a = actors(api, riders=2)
    order = ready(api, a)
    first, offers = None, []
    end = time.time() + 10
    while not first and time.time() < end:
        for rider in a["riders"]:
            offers = api.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider)).json()["offers"]
            if offers:
                first, offer = rider, offers[0]
                break
    time.sleep(3.5)
    assert accept(api, first, offer).json()["error"]["code"] == "OFFER_EXPIRED"
    other = next(r for r in a["riders"] if r["id"] != first["id"])
    assert wait_offers(api, other)[0]["order_id"] == order["id"]


def test_tracking_and_support(api):
    a = actors(api)
    rider, customer = a["riders"][0], a["customers"][0]
    order = ready(api, a)
    accept(api, rider, wait_offers(api, rider)[0])
    events = []
    with api.stream("GET", f"/api/orders/{order['id']}/track", headers=auth(customer)) as stream:
        for line in stream.iter_lines():
            if line.startswith("event:"):
                events.append(line.split()[1])
                if events == ["snapshot"]:
                    api.post(f"/api/riders/{rider['id']}/location", json={"lat": 20, "lng": 20}, headers=auth(rider))
                if "location" in events:
                    break
    assert events == ["snapshot", "location"]
    answer = api.post("/api/support/ask", json={"question": "where is my order?"}, headers=auth(customer)).json()
    assert answer["status"] == "READY" and "ready" in answer["answer"]
    stranger = actors(api)["customers"][0]
    assert api.get(f"/api/orders/{order['id']}", headers=auth(stranger)).status_code == 404


def test_error_shape_and_docs(api):
    for response in (api.get("/nope"), api.get("/api/orders/x"), api.post("/api/auth/login", json={})):
        assert set(response.json()["error"]) == {"code", "message", "details"}
    assert api.get("/docs").status_code == 200

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import random
import time
import uuid

import httpx

SECRET = os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")


def auth(actor):
    return {"Authorization": f"Bearer {actor['token']}"}


async def main(args):
    near = {"lat": 20.2961, "lng": 85.8245}
    async with httpx.AsyncClient(base_url=args.url, timeout=90, limits=httpx.Limits(max_connections=60)) as api:
        r = await api.post("/api/eval/actors", json={"riders": args.riders, "restaurants": 20, "customers": 50, "near": near, "rider_capacity": 2})
        r.raise_for_status()
        actors = r.json()
        positions = {x["id"]: (near["lat"] + random.uniform(-.008, .008), near["lng"] + random.uniform(-.008, .008)) for x in actors["riders"]}
        orders, held, done = {}, {x["id"]: set() for x in actors["riders"]}, set()
        violations = []
        gate = asyncio.Semaphore(25)

        async def place(i):
            await asyncio.sleep(i * args.seconds / args.orders)
            async with gate:
                customer = random.choice(actors["customers"])
                restaurant = random.choice(actors["restaurants"])
                body = {"restaurant_id": restaurant["id"], "items": [{"name": "meal", "price": 150, "qty": 1}]}
                r = await api.post("/api/orders", json=body, headers=auth(customer) | {"Idempotency-Key": uuid.uuid4().hex})
                r.raise_for_status()
                order = r.json()
                raw = json.dumps({"id": uuid.uuid4().hex, "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": order["total"]}})
                t = int(time.time())
                sig = hmac.new(SECRET.encode(), f"{t}.{raw}".encode(), hashlib.sha256).hexdigest()
                (await api.post("/api/payments/webhook", content=raw, headers={"X-Signature": f"t={t},v1={sig}"})).raise_for_status()
                for status in ("ACCEPTED", "READY"):
                    (await api.post(f"/api/orders/{order['id']}/status", json={"status": status}, headers=auth(restaurant))).raise_for_status()
                orders[order["id"]] = None

        async def ride(rider):
            rid = rider["id"]
            next_ping = 0.0
            while len(done) < args.orders and time.time() < deadline:
                try:
                    if time.time() >= next_ping:
                        lat, lng = positions[rid]
                        positions[rid] = (lat + random.uniform(-.0003, .0003), lng + random.uniform(-.0003, .0003))
                        await api.post(f"/api/riders/{rid}/location", json={"lat": positions[rid][0], "lng": positions[rid][1]}, headers=auth(rider))
                        next_ping = time.time() + 5
                        for order_id in list(held[rid]):
                            for status in ("PICKED_UP", "DELIVERED"):
                                r = await api.post(f"/api/orders/{order_id}/status", json={"status": status}, headers=auth(rider))
                            if r.status_code == 200:
                                held[rid].discard(order_id)
                                done.add(order_id)
                    offers = (await api.get(f"/api/riders/{rid}/offers", headers=auth(rider))).json()["offers"]
                    for offer in offers:
                        r = await api.post(f"/api/riders/{rid}/offers/{offer['offer_id']}/accept", headers=auth(rider))
                        if r.status_code == 200:
                            oid = offer["order_id"]
                            if orders.get(oid) not in (None, rid):
                                violations.append(f"double assignment {oid}")
                            orders[oid] = rid
                            held[rid].add(oid)
                            if len(held[rid]) > 2:
                                violations.append(f"over capacity {rid}")
                except httpx.HTTPError as e:
                    print("request failed:", type(e).__name__)
                await asyncio.sleep(2)

        start = time.time()
        deadline = start + args.seconds + 180
        await asyncio.gather(*(place(i) for i in range(args.orders)), *(ride(x) for x in actors["riders"]))
        print(f"orders={args.orders} delivered={len(done)} violations={len(violations)} seconds={time.time() - start:.0f}")
        raise SystemExit(0 if not violations and len(done) == args.orders else 1)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--riders", type=int, default=100)
    p.add_argument("--orders", type=int, default=200)
    p.add_argument("--seconds", type=int, default=60)
    asyncio.run(main(p.parse_args()))

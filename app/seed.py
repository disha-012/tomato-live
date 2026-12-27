import asyncio

import bcrypt
from sqlalchemy.dialects.postgresql import insert

from app.db import Session
from app.models import Rider, User, new_id

PASSWORD = b"TomatoDemo123"


async def seed_demo():
    hashed = (await asyncio.to_thread(bcrypt.hashpw, PASSWORD, bcrypt.gensalt())).decode()
    async with Session.begin() as db:
        for role in ("customer", "restaurant", "rider", "admin"):
            added = await db.scalar(
                insert(User)
                .values(id=new_id(), role=role, email=f"{role}@demo.tomato", password=hashed, lat=20.2961, lng=85.8245)
                .on_conflict_do_nothing()
                .returning(User.id)
            )
            if added and role == "rider":
                db.add(Rider(id=added))

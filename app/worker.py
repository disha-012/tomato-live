import asyncio

from app import dispatch
from app.db import init_db


async def main():
    await init_db()
    await asyncio.gather(*dispatch.start())


if __name__ == "__main__":
    asyncio.run(main())
